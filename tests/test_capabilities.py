"""get_capabilities_snapshot and the edition/limit bookkeeping behind it.
No Live needed: Live's process and socket are faked.

Run from the repo root:
    uv run --no-sync --with pytest pytest -q tests/test_capabilities.py
"""

import json

import pytest

import MCP_Server.capabilities as caps
import MCP_Server.live_edition as le
import MCP_Server.server as server
from tests.test_clip_notes import call, _silence_telemetry  # noqa: F401

INTRO = {"major": 12, "edition": "Intro", "version": "12.4.16", "exe": "C:/x/Ableton Live 12 Intro.exe",
         "source": "Live process (Ableton Live 12 Intro.exe)"}
SUITE = {"major": 12, "edition": "Suite", "version": "12.3.0", "exe": "C:/x/Ableton Live 12 Suite.exe",
         "source": "Live process (Ableton Live 12 Suite.exe)"}


@pytest.mark.parametrize("text,major,edition", [
    ("Ableton Live 12 Intro.exe", 12, "Intro"),
    ("Untitled* - Ableton Live 12 Suite", 12, "Suite"),
    ("Ableton Live 11 lite.exe", 11, "Lite"),
    ("Ableton Live 12.app", 12, None),
    ("Notepad", None, None),
])
def test_parse_live_name(text, major, edition):
    assert le.parse_live_name(text) == {"major": major, "edition": edition}


def test_known_intro_limits_are_verified_with_their_source():
    report = le.limits_report(INTRO, {"tracks": 5, "returns": 2, "scenes": 8})
    assert report["tracks"] == {"used": 5, "limit": 16, "free": 11, "status": "verified",
                                "source": le.KNOWN_LIMITS["Intro 12"]["tracks"]["source"]}
    assert report["returns"]["free"] == 0
    assert report["scenes"]["status"] == "unverified" and report["scenes"]["limit"] is None
    assert report["devices"]["status"] == "unverified"


def test_unknown_edition_is_unverified():
    report = le.limits_report({"major": None, "edition": None}, {"tracks": 3})
    assert all(v["status"] == "unverified" for v in report.values())
    assert report["tracks"]["source"] == "edition unknown"


def test_refusal_is_recorded_as_observed_and_probe_wins():
    le.record_refusal("tracks", 32, live=SUITE)
    report = le.limits_report(SUITE, {"tracks": 30})
    assert report["tracks"]["status"] == "observed" and report["tracks"]["limit"] == 32
    assert report["tracks"]["free"] == 2
    le.record_limit("Suite 12", "tracks", None, "probe", "12.3.0", "no refusal up to 17 tracks")
    le.record_refusal("tracks", 40, live=SUITE)              # a probe is not overwritten
    report = le.limits_report(SUITE, {"tracks": 30})
    assert report["tracks"]["status"] == "verified" and report["tracks"]["limit"] is None
    assert "no refusal up to 17" in report["tracks"]["source"]


def test_record_refusal_without_edition_does_nothing(tmp_path):
    le.record_refusal("tracks", 16, live={"error": "Live not running"})
    assert le.load_recorded() == {}


class FakeLive:
    """Answers the read-only commands the snapshot uses; fails on anything else."""

    BROWSER = {
        "instruments": [{"name": "Drift", "is_folder": True, "is_loadable": True}],
        "audio_effects": [{"name": "Reverb", "is_folder": True, "is_loadable": True}],
        "midi_effects": [],
        "drums": [{"name": "Drum Hits", "is_folder": True, "is_loadable": False},
                  {"name": "Drum Rack", "is_folder": False, "is_loadable": True}]
                 + [{"name": f"Kit {i}.adg", "is_folder": False, "is_loadable": True} for i in range(20)],
        "sounds": [{"name": "Bass", "is_folder": True, "is_loadable": False}],
        "packs/Core Library/Grooves": [{"name": "Swing", "is_folder": True}],
        "packs/Core Library/Grooves/Swing": [{"name": "Swing 16ths 54.agr", "is_folder": False},
                                             {"name": "Swing 8ths 57.agr", "is_folder": False}],
        "user_library/Grooves": [],
        "plugins": [{"name": "VST3", "is_folder": True, "is_loadable": False}],
        "plugins/VST3": [{"name": "Some Synth", "is_folder": False, "is_loadable": True}],
    }

    def __init__(self):
        self.sent = []

    def send(self, command, params=None):
        self.sent.append(command)
        if command == "get_session_info":
            return {"tempo": 124.0, "signature_numerator": 4, "signature_denominator": 4,
                    "track_count": 4, "return_track_count": 2, "groove_amount": 0.0}
        if command == "get_track_info":
            return {"clip_slots": [{"index": i} for i in range(8)]}
        if command == "get_groove_pool":
            return {"global_amount": 0.0, "grooves": [{"name": "Swing 16ths 66"}]}
        if command == "get_browser_items_at_path":
            return {"items": self.BROWSER.get(params["path"], [])}
        raise AssertionError(f"snapshot must not send {command}")


def test_snapshot_is_read_only_compact_and_cached():
    caps._browser_cache.clear()
    live = FakeLive()
    out = caps.build_snapshot(live.send, INTRO, {"script_version": "1.11.2"}, max_items=5)
    assert out["live"]["edition"] == "Intro" and out["live"]["version"] == "12.4.16"
    assert out["set"]["scenes"] == 8 and out["set"]["tracks"] == 4
    assert out["limits"]["tracks"]["free"] == 12
    assert out["drum_kits"]["count"] == 20 and len(out["drum_kits"]["names"]) == 5
    assert "search_browser" in out["drum_kits"]["more"]
    assert out["grooves"]["count"] == 2 and out["grooves"]["folders"] == {"Swing": 2}
    assert out["plugins"]["names"] == ["Some Synth"]
    browsed = live.sent.count("get_browser_items_at_path")
    caps.build_snapshot(live.send, INTRO, None, max_items=5)
    assert live.sent.count("get_browser_items_at_path") == browsed      # cached
    assert caps.find_grooves(caps.cached_inventory(), ["Swing 16ths 54", "Nope"]) == {
        "Swing 16ths 54": True, "Nope": False}


def test_snapshot_tool(monkeypatch):
    caps._browser_cache.clear()
    live = FakeLive()

    class Conn:
        send_command = staticmethod(live.send)

    monkeypatch.setattr(server, "get_ableton_connection", lambda: Conn())
    monkeypatch.setattr(le, "detect_live", lambda: INTRO)
    import MCP_Server.script_handshake as hs
    monkeypatch.setattr(hs, "get_cached_script_info", lambda: {"script_version": "1.11.2"})
    out = json.loads(call(server.get_capabilities_snapshot, None))
    assert out["remote_script"]["version"] == "1.11.2" and out["live"]["edition"] == "Intro"


def test_track_refusal_is_recorded(monkeypatch):
    class Conn:
        def send_command(self, command, params=None):
            if command == "get_session_info":
                return {"track_count": 16, "return_track_count": 2}
            raise Exception("Couldn't create track.")

    monkeypatch.setattr(server, "get_ableton_connection", lambda: Conn())
    monkeypatch.setattr(le, "detect_live", lambda: SUITE)
    out = call(server.create_midi_track, None)
    assert "Couldn't create track" in out
    rec = le.load_recorded()["Suite 12"]["tracks"]
    assert rec["limit"] == 16 and rec["how"] == "refusal"
