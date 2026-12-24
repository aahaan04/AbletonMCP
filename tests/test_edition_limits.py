"""
Live Intro's limits (16 audio/MIDI tracks, 2 return tracks): Live refuses with
a bare "Couldn't create track", and the create tools explain why.
Verified against Live 12 Intro 12.4.16.

Run from the repo root:
    uv run pytest -v
"""

import pytest

import MCP_Server.server as server
from tests.test_clip_notes import (  # noqa: F401
    FakeConnection, call, fake_conn, _silence_telemetry, _script_capabilities_available,
)

REFUSED = Exception("Couldn't create track.")


@pytest.mark.parametrize("tool,kind", [
    (server.create_midi_track, "MIDI"),
    (server.create_audio_track, "audio"),
])
def test_track_limit_is_explained(fake_conn, tool, kind):
    fake_conn(raise_exc=REFUSED)
    out = call(tool, None)
    assert out.startswith(f"Error creating {kind} track: Couldn't create track.")
    assert "Live Intro allows at most 16 audio and MIDI tracks" in out


def test_return_limit_is_explained(fake_conn):
    fake_conn(raise_exc=REFUSED)
    out = call(server.create_return_track, None)
    assert out.startswith("Error creating return track: Couldn't create track.")
    assert "Intro allows only 2 return tracks" in out
    assert 'track_type="return"' in out


def test_other_errors_get_no_hint(fake_conn):
    fake_conn(raise_exc=Exception("Socket closed"))
    assert call(server.create_return_track, None) == "Error creating return track: Socket closed"
    assert call(server.create_midi_track, None) == "Error creating MIDI track: Socket closed"
