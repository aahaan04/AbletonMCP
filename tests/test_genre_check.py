"""check_against_profile's checker (MCP_Server/genre_check.py) on synthetic
Sets, plus the tool wired to a fake Live. No Live needed.

Run from the repo root:
    uv run --no-sync --with pytest pytest -q tests/test_genre_check.py
"""

import json
from pathlib import Path

import pytest

import MCP_Server.genre_check as gc
import MCP_Server.genre_profile as gp
import MCP_Server.server as server
from tests.test_clip_notes import call, _silence_telemetry  # noqa: F401

FIXTURES = Path(__file__).parent / "fixtures" / "genres"
FOUR = "x...x...x...x..."
TWO_STEP = "x.........x....."


@pytest.fixture(autouse=True)
def _fixture_profiles(monkeypatch):
    monkeypatch.setenv("ABLETON_MCP_GENRES_DIR", str(FIXTURES))


@pytest.fixture
def prof():
    return gp.load_profile("twostep_fixture")[0]


def steps(pattern, pitch=36, bars=1, vel=100):
    return [(pitch, b * 4 + i * 0.25, 0.25, vel) for b in range(bars) for i, ch in enumerate(pattern) if ch != "."]


POOL = [{"name": "Swing 16ths 66", "timing": 100.0, "random": 0.0, "velocity": 0.0, "quantize": 0.0},
        {"name": "Swing 16ths 57", "timing": 100.0, "random": 0.0, "velocity": 0.0, "quantize": 0.0},
        {"name": "AbletonMCP No Groove", "timing": 0.0, "random": 0.0, "velocity": 0.0, "quantize": 0.0}]


def track(index, name, session=(), arrangement=(), pads=None, mute=False):
    return {"index": index, "name": name, "mute": mute, "pads": pads,
            "session_clips": [dict({"slot": i, "length": 4.0, "groove": None}, **c) for i, c in enumerate(session)],
            "arrangement_clips": [dict({"looping": True, "loop_start": 0.0}, **c) for c in arrangement]}


def view(tracks, tempo=132.0, amount=0.7, locators=(), levels=None):
    return {"tempo": tempo, "beats_per_bar": 4.0, "groove_amount": amount, "grooves": POOL,
            "locators": [{"name": n, "time": t} for n, t in locators], "tracks": tracks,
            "levels": levels, "levels_age_sec": 10.0 if levels else None}


def by_check(result):
    return {c["check"]: c for c in result["checks"]}


def good_session_set():
    return [track(0, "Kick", [{"name": "Main kick", "notes": steps(TWO_STEP), "groove": "AbletonMCP No Groove"}]),
            track(1, "Snare", [{"name": "Main snare", "notes": steps("....x.......x...", 38)}]),
            track(2, "Hats", [{"name": "Main hats", "notes": steps("..x...x...x...x.", 42),
                               "groove": "Swing 16ths 57"}])]


# ── Tempo ─────────────────────────────────────────────────────────────────────

def test_tempo(prof):
    assert by_check(gc.check(view([], tempo=132), prof))["tempo"]["status"] == "pass"
    bad = by_check(gc.check(view([], tempo=100), prof))["tempo"]
    assert bad["status"] == "fail" and "130-136" in bad["detail"] and "set_tempo(132)" in bad["detail"]


# ── Swing ─────────────────────────────────────────────────────────────────────

def test_good_session_set_passes(prof):
    out = by_check(gc.check(view(good_session_set()), prof))
    for name in ("tempo", "swing", "rule:not_four_on_floor", "rule:kick_template", "rule:backbeat"):
        assert out[name]["status"] == "pass", out[name]


def test_straight_hats_and_zero_amount_fail(prof):
    tracks = good_session_set()
    tracks[2]["session_clips"][0]["groove"] = None
    sw = by_check(gc.check(view(tracks, amount=0.0), prof))["swing"]
    assert sw["status"] == "fail"
    assert "plays straight" in sw["detail"] and 'load_groove(name="Swing 16ths 57")' in sw["detail"]
    assert "global groove amount is 0%" in sw["detail"] and "set_groove_amount(0.7)" in sw["detail"]


def test_swung_kick_fails_with_fix(prof):
    tracks = good_session_set()
    tracks[0]["session_clips"][0]["groove"] = "Swing 16ths 66"
    sw = by_check(gc.check(view(tracks), prof))["swing"]
    assert sw["status"] == "fail" and "clear_clip_groove(track_index=0, clip_index=0)" in sw["detail"]
    # With the global amount at 0 it is only a warning: nothing swings yet.
    tracks[2]["session_clips"][0]["groove"] = None
    sw = by_check(gc.check(view(tracks, amount=0.0), prof))["swing"]
    assert "silent while the global amount is 0%" in sw["detail"]


def test_amount_outside_range_warns(prof):
    sw = by_check(gc.check(view(good_session_set(), amount=1.3), prof))["swing"]
    assert sw["status"] == "warn" and "set_groove_amount(0.7)" in sw["detail"]


def test_mixed_clip_warns_to_split(prof):
    pads = {36: "Kick", 42: "Closed Hi Hat"}
    notes = steps(TWO_STEP) + steps("..x...x...x...x.", 42)
    tracks = [track(0, "Drums", [{"name": "Main beat", "notes": notes, "groove": "Swing 16ths 57"}], pads=pads)]
    sw = by_check(gc.check(view(tracks), prof))["swing"]
    assert sw["status"] == "warn" and "split them" in sw["detail"]


def test_no_role_tracks_skip(prof):
    tracks = [track(0, "1-MIDI", [{"name": "x", "notes": steps(FOUR)}])]
    assert by_check(gc.check(view(tracks), prof))["swing"]["status"] == "skip"


# ── Drum rules ────────────────────────────────────────────────────────────────

def test_four_on_floor_session_clip_fails(prof):
    tracks = good_session_set()
    tracks[0]["session_clips"][0]["notes"] = steps(FOUR, bars=2)
    tracks[0]["session_clips"][0]["length"] = 8.0
    out = by_check(gc.check(view(tracks), prof))
    rule = out["rule:not_four_on_floor"]
    assert rule["status"] == "fail"
    assert rule["detail"].startswith("scene 1 (clips 'Main kick', 'Main snare', 'Main hats'), as main "
                                     "bars 1-2: kick is four-on-the-floor")
    assert out["rule:kick_template"]["status"] == "warn"


def test_drum_rack_pads_give_roles(prof):
    pads = {36: "Bass Drum", 38: "Snare Drum", 42: "Closed Hi Hat"}
    notes = steps(FOUR) + steps("....x.......x...", 38)
    tracks = [track(0, "Drums", [{"name": "Main", "notes": notes}], pads=pads)]
    out = by_check(gc.check(view(tracks), prof))
    assert out["rule:not_four_on_floor"]["status"] == "fail"
    assert out["rule:backbeat"]["status"] == "pass"


def test_muted_track_is_ignored(prof):
    tracks = good_session_set() + [track(3, "Kick 2", [{"name": "Main", "notes": steps(FOUR)}], mute=True)]
    assert by_check(gc.check(view(tracks), prof))["rule:not_four_on_floor"]["status"] == "pass"


def arranged(kick_main=FOUR):
    """Intro bars 1-8 (hats), Main bars 9-24 (kick looped from a 1-bar clip), Break 25-32."""
    kick = {"name": "kick", "start": 32.0, "end": 96.0, "loop_end": 4.0, "notes": steps(kick_main)}
    hats = {"name": "hats", "start": 0.0, "end": 128.0, "loop_end": 4.0, "notes": steps("..x...x...x...x.", 42)}
    snare = {"name": "snare", "start": 32.0, "end": 96.0, "loop_end": 4.0, "notes": steps("....x.......x...", 38)}
    return [track(0, "Kick", arrangement=[kick]), track(1, "Hats", arrangement=[hats]),
            track(2, "Snare", arrangement=[snare])]


def test_arrangement_sections_from_locators(prof):
    locs = [("Intro", 0.0), ("Main", 32.0), ("Break", 96.0)]
    out = gc.check(view(arranged(), locators=locs), prof)
    assert out["read_from"] == "arrangement"
    rule = by_check(out)["rule:not_four_on_floor"]
    assert rule["status"] == "fail"
    assert rule["detail"].startswith("Main (main) bars 9-24: kick is four-on-the-floor")
    good = by_check(gc.check(view(arranged(TWO_STEP), locators=locs), prof))
    assert good["rule:not_four_on_floor"]["status"] == "pass"
    assert good["rule:kick_template"]["status"] == "pass"


def test_unfold_looped_and_unlooped():
    looped = {"start": 8.0, "end": 16.0, "looping": True, "loop_start": 0.0, "loop_end": 4.0,
              "notes": [(36, 0.0, 0.25, 100), (36, 5.0, 0.25, 100)]}
    assert [n[1] for n in gc._unfold(looped)] == [8.0, 12.0]
    plain = dict(looped, looping=False)
    assert [n[1] for n in gc._unfold(plain)] == [8.0, 13.0]


def test_section_type_matching(prof):
    assert gc.section_type_for("Main 2", prof) == "main"
    assert gc.section_type_for("MAIN", prof) == "main"
    assert gc.section_type_for("Breakdown", prof) == "break"
    assert gc.section_type_for("Outro!", prof) == "outro"
    assert gc.section_type_for("Verse", prof) is None


def test_house_template_passes_house_rules():
    house = gp.load_profile("house")[0]
    drop = house["drums"]["patterns"]["drop"][0]
    pads = {36: "Bass Drum", 39: "Hand Clap", 42: "Closed Hi Hat", 46: "Open Hi Hat"}
    notes = (steps(drop["kick"]) + steps(drop["clap"], 39) + steps(drop["closed_hat"], 42)
             + steps(drop["open_hat"], 46))
    tracks = [track(0, "Drums", [{"name": "Drop beat", "notes": notes}], pads=pads)]
    out = by_check(gc.check(view(tracks, tempo=124, amount=0.4), house))
    for name in ("rule:four_on_floor", "rule:backbeat", "rule:offbeat_hat"):
        assert out[name]["status"] == "pass", out[name]
    assert out["rule:break_without_kick"]["status"] == "skip"
    # The same beat as a two-step kick breaks house's main rule.
    notes = [n for n in notes if n[0] != 36] + steps(TWO_STEP)
    tracks = [track(0, "Drums", [{"name": "Drop beat", "notes": notes}], pads=pads)]
    assert by_check(gc.check(view(tracks, tempo=124), house))["rule:four_on_floor"]["status"] == "fail"


# ── Harmony ───────────────────────────────────────────────────────────────────

def chord(pitches, at, dur=4.0):
    return [(p, at, dur, 90) for p in pitches]


def test_chords_in_key_and_vocabulary(prof):
    notes = chord([53, 56, 60, 63], 0.0) + chord([58, 61, 65, 68], 4.0)      # Fm7, Bbm7
    tracks = good_session_set() + [track(3, "Chords", [{"name": "Main chords", "notes": notes, "length": 8.0}])]
    out = by_check(gc.check(view(tracks), prof))
    assert out["key"]["status"] == "pass" and "F minor" in out["key"]["detail"]
    assert out["chord_vocabulary"]["status"] == "pass"


def test_out_of_vocabulary_and_key(prof):
    notes = chord([53, 56, 60, 63], 0.0) + chord([48, 52, 55], 4.0)          # Fm7, then C major
    tracks = [track(0, "Keys", [{"name": "Main", "notes": notes, "length": 8.0}])]
    out = by_check(gc.check(view(tracks), prof, key="F minor"))
    voc = out["chord_vocabulary"]
    assert voc["status"] == "fail" and "C (maj)" in voc["detail"] and "bar 2" in voc["detail"]
    assert out["key"]["status"] in ("warn", "fail") and "E" in out["key"]["detail"]


def test_no_chords_skip(prof):
    assert by_check(gc.check(view(good_session_set()), prof))["chords"]["status"] == "skip"


# ── Sections and loudness ─────────────────────────────────────────────────────

def test_sections_report(prof):
    locs = [("Intro", 0.0), ("Main", 32.0), ("Break", 96.0)]
    sec = by_check(gc.check(view(arranged(TWO_STEP), locators=locs), prof))["sections"]
    assert sec["status"] == "warn" and "missing section type(s): outro" in sec["detail"]
    locs = [("Intro", 0.0), ("Main", 32.0), ("Brk", 96.0)]
    sec = by_check(gc.check(view(arranged(TWO_STEP), locators=locs), prof))["sections"]
    assert "'Brk'" in sec["detail"]
    session = by_check(gc.check(view(good_session_set()), prof))["sections"]
    assert session["status"] == "warn" and "set a locator per section" in session["detail"]


def test_loudness(prof):
    assert by_check(gc.check(view([]), prof))["loudest_section"]["status"] == "skip"
    assert "measure_levels(start_bar=1, bars=56, by_section=true)" in \
        by_check(gc.check(view([]), prof))["loudest_section"]["detail"]
    levels = {"master": {"peak": 0.8, "mean": 0.4},
              "sections": {"Intro": {"master": {"mean": 0.2}}, "Main": {"master": {"mean": 0.5}},
                           "Break": {"master": {"mean": 0.3}}}}
    out = by_check(gc.check(view([], levels=levels), prof))
    assert out["loudest_section"]["status"] == "pass" and out["master_peak"]["status"] == "pass"
    levels["sections"]["Break"]["master"]["mean"] = 0.7
    levels["master"]["peak"] = 1.0
    out = by_check(gc.check(view([], levels=levels), prof))
    assert out["loudest_section"]["status"] == "warn" and "Break" in out["loudest_section"]["detail"]
    assert out["master_peak"]["status"] == "warn"


# ── build_view and the tool ───────────────────────────────────────────────────

SNAPSHOT = {
    "session": {"tempo": 100.0, "signature_numerator": 4, "signature_denominator": 4, "groove_amount": 0.0},
    "tracks": [
        {"index": 0, "name": "Kick", "mute": False, "devices": [],
         "clip_slots": [{"index": 0, "clip": {"name": "Main kick", "length": 4.0, "is_midi_clip": True,
                                              "notes": [{"pitch": 36, "start_time": b, "duration": 0.25,
                                                         "velocity": 100, "mute": False} for b in range(4)]}}],
         "arrangement_clips": []},
        {"index": 1, "name": "Hats", "mute": False, "devices": [],
         "clip_slots": [{"index": 0, "clip": {"name": "Main hats", "length": 4.0, "is_midi_clip": True,
                                              "notes": [{"pitch": 42, "start_time": b + 0.5, "duration": 0.25,
                                                         "velocity": 90, "mute": False} for b in range(4)]}}],
         "arrangement_clips": []},
    ],
    "cue_points": [],
}


class FakeLive:
    def send_command(self, command, params=None):
        if command == "get_script_info":
            return {"script_version": "1.11.2", "capabilities": ["get_session_snapshot"]}
        if command == "get_session_snapshot":
            assert params == {"include_notes": True, "include_params": False}
            return SNAPSHOT
        if command == "get_track_info":
            return {"clip_slots": [{"index": 0, "clip": {"groove": "Swing 16ths 66"}}]}
        if command == "get_groove_pool":
            return {"global_amount": 0.0, "grooves": POOL}
        raise AssertionError(f"checker must not send {command}")


def test_tool_flags_the_wrong_set(monkeypatch):
    monkeypatch.setattr(server, "get_ableton_connection", lambda: FakeLive())
    monkeypatch.setattr(server, "_last_levels", {})
    out = json.loads(call(server.check_against_profile, None, profile="twostep_fixture"))
    checks = by_check(out)
    assert checks["tempo"]["status"] == "fail"
    assert checks["swing"]["status"] == "fail"
    assert checks["rule:not_four_on_floor"]["status"] == "fail"
    assert out["read_from"] == "session" and out["summary"].startswith("3 fail")
    assert call(server.check_against_profile, None, profile="polka").startswith("Error checking against profile")
