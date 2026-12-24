"""Genre profiles: schema validation, loading, theory helpers and the
profile tools. No Live needed.

Run from the repo root:
    uv run --no-sync --with pytest pytest -q tests/test_genre_profile.py
"""

import copy
import json
from pathlib import Path

import pytest

import MCP_Server.genre_profile as gp
import MCP_Server.server as server
from tests.test_clip_notes import call, _silence_telemetry  # noqa: F401

FIXTURES = Path(__file__).parent / "fixtures" / "genres"


@pytest.fixture(autouse=True)
def _fixture_profiles(monkeypatch):
    monkeypatch.setenv("ABLETON_MCP_GENRES_DIR", str(FIXTURES))


def fixture():
    return gp.read_yaml(FIXTURES / "twostep_fixture.yaml")


def errors_of(data):
    return gp.validate(data, "twostep_fixture")[0]


# ── Every shipped profile and the fixture validate ────────────────────────────

@pytest.mark.parametrize("path", sorted(gp.REPO_GENRES.glob("*.yaml")) + [FIXTURES / "twostep_fixture.yaml"],
                         ids=lambda p: p.stem)
def test_profiles_validate(path):
    errors, warnings = gp.validate(gp.read_yaml(path), path.stem)
    assert errors == []


def test_unquoted_comma_in_flow_mapping_is_an_error(tmp_path):
    """In {...}, an unquoted comma ends the value: the rest of the text becomes
    a key with no value, and the profile would silently lose text."""
    import yaml
    data = fixture()
    style = yaml.safe_load("{name: s, rhythm: 'x...x...x...x...', pitches: Root, then the fifth}")
    data["bass"]["styles"] = [style]
    errs = errors_of(data)
    assert any("then the fifth" in e and "quote strings that contain commas" in e for e in errs)


def test_house_profile_content():
    p, path, warnings = gp.load_profile("house")
    assert path.parent == gp.REPO_GENRES and warnings == []
    assert p["tempo"]["min"] <= p["tempo"]["default"] <= p["tempo"]["max"]
    types = {s["type"] for s in p["arrangement"]["sections"]}
    assert set(p["drums"]["patterns"]) <= types
    assert all(2 <= len(v) <= 4 for v in p["drums"]["patterns"].values())
    assert p["mix"]["loudest_section"] == "drop"


# ── Validation catches mistakes ───────────────────────────────────────────────

@pytest.mark.parametrize("mutate,expected", [
    (lambda d: d.update(schema_version=2), "schema_version"),
    (lambda d: d.update(id="other"), "must equal the file name"),
    (lambda d: d["tempo"].update(default=200), "min <= default <= max"),
    (lambda d: d["swing"].update(straight_parts=["kick", "closed_hat"]), "both swung and straight"),
    (lambda d: d["swing"].pop("global_amount"), "need global_amount"),
    (lambda d: d["swing"].update(swung_parts=["cowbellz"]), "unknown role 'cowbellz'"),
    (lambda d: d["drums"]["patterns"]["main"][0].update(kick="x...x...x"), "whole number of bars"),
    (lambda d: d["drums"]["patterns"]["main"][0].update(kick="x..?" * 4), "unknown character"),
    (lambda d: d["drums"]["patterns"].update(chorus=d["drums"]["patterns"]["main"]), "section type 'chorus'"),
    (lambda d: d["harmony"].update(modes=["locrian7"]), "unknown mode"),
    (lambda d: d["harmony"].update(chord_vocabulary=["m7", "hyper"]), "unknown quality 'hyper'"),
    (lambda d: d["harmony"]["progressions"][0].update(degrees=["i7", "Q"]), "not a roman-numeral degree"),
    (lambda d: d["harmony"]["progressions"][0].update(degrees=["i7", "ivmaj13"]), "unknown chord suffix"),
    (lambda d: d["mix"].update(loudest_section="chorus"), "section type 'chorus'"),
    (lambda d: d["rules"][0].update(check="kick_is_cool"), "unknown check"),
    (lambda d: d["rules"][0].pop("expect"), "expect must be true or false"),
    (lambda d: d["palette"]["bass"].update(category="nowhere"), "use one of"),
    (lambda d: d["bass"]["styles"][0].update(rhythm="x.x"), "whole bars of 16"),
    (lambda d: d.pop("avoid"), "missing 'avoid'"),
])
def test_validation_errors(mutate, expected):
    data = copy.deepcopy(fixture())
    mutate(data)
    errors = errors_of(data)
    assert any(expected in e for e in errors), errors


def test_validation_warnings():
    data = copy.deepcopy(fixture())
    data["arrangement"]["sections"][0]["bars"] = 6
    data["drums"]["patterns"]["intro"] = data["drums"]["patterns"]["intro"][:1]
    data["extra"] = 1
    errors, warnings = gp.validate(data, "twostep_fixture")
    assert errors == []
    assert any("not a multiple of 4" in w for w in warnings)
    assert any("only one variation" in w for w in warnings)
    assert any("unknown key 'extra'" in w for w in warnings)


def test_numeric_chord_qualities_are_names(tmp_path, monkeypatch):
    text = (FIXTURES / "twostep_fixture.yaml").read_text(encoding="utf-8")
    text = text.replace("chord_vocabulary: [m7, m9, maj7]", "chord_vocabulary: [m7, m9, maj7, 7, 9]")
    path = tmp_path / "twostep_fixture.yaml"
    path.write_text(text, encoding="utf-8")
    data = gp.read_yaml(path)
    assert data["harmony"]["chord_vocabulary"][-2:] == ["7", "9"]
    assert errors_of(data) == []


# ── Loading and lookup ────────────────────────────────────────────────────────

def test_find_by_id_name_alias_and_path(tmp_path):
    assert gp.find_profile("twostep_fixture").name == "twostep_fixture.yaml"
    assert gp.find_profile("Two-step test fixture").name == "twostep_fixture.yaml"
    assert gp.find_profile("deep house").stem == "house"
    assert gp.find_profile(str(FIXTURES / "twostep_fixture.yaml")).stem == "twostep_fixture"
    with pytest.raises(gp.ProfileError, match="available: "):
        gp.find_profile("polka")


def test_invalid_profile_does_not_load(tmp_path, monkeypatch):
    bad = tmp_path / "bad.yaml"
    bad.write_text("schema_version: 1\nid: bad\nname: Bad\n", encoding="utf-8")
    monkeypatch.setenv("ABLETON_MCP_GENRES_DIR", str(tmp_path))
    with pytest.raises(gp.ProfileError, match="not a valid profile"):
        gp.load_profile("bad")
    entry = next(p for p in gp.list_profiles() if p["id"] == "bad")
    assert entry["valid"] is False and entry["errors"] > 3


# ── Theory helpers ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("degree,key,symbol,pitches", [
    ("i7", "F minor", "Fm7", [53, 56, 60, 63]),
    ("iv7", "F minor", "Bbm7", [58, 61, 65, 68]),
    ("VImaj7", "F minor", "Dbmaj7", [49, 53, 56, 60]),
    ("IV7", "A dorian", "D7", [50, 54, 57, 60]),
    ("bVII", "C major", "Bb", [58, 62, 65]),
    ("i9", "A minor", "Am9", [57, 60, 64, 67, 71]),
    ("Isus4", "G major", "Gsus4", [55, 60, 62]),
])
def test_realize_degree(degree, key, symbol, pitches):
    tonic, mode = gp.parse_key(key)
    chord = gp.realize_degree(degree, tonic, mode)
    assert (chord["symbol"], chord["pitches"]) == (symbol, pitches)


@pytest.mark.parametrize("pitches,expected", [
    ([53, 56, 60, 63], (5, "m7")),          # F Ab C Eb: Fm7, not Ab6
    ([56, 60, 63, 67], (8, "maj7")),        # Ab C Eb G: exact Abmaj7 beats rootless Fm9
    ([60, 64, 67], (0, "maj")),
    ([57, 60, 64, 67, 71], (9, "m9")),
    ([60, 61, 62], None),                   # cluster
    ([60, 67], None),                       # two notes
])
def test_identify_chord(pitches, expected):
    assert gp.identify_chord(pitches) == expected


def test_identify_rootless_voicing():
    # C Eb G Bb D without the root is still an m9 only if asked to prefer it:
    # Eb G Bb D is an exact Ebmaj7.
    assert gp.identify_chord([63, 67, 70, 74]) == (3, "maj7")


@pytest.mark.parametrize("name,role", [
    ("Kick", "kick"), ("Bass Drum", "kick"), ("Bassdrum", "kick"), ("Bass", "bass"), ("Sub Bass", "bass"),
    ("Closed Hi Hat", "closed_hat"), ("Open Hi Hat", "open_hat"), ("Hihat Open 808", "open_hat"),
    ("Hats", "closed_hat"), ("Hand Clap", "clap"), ("Rim Shot", "rim"), ("Organ Stabs", "chords"),
    ("2-MIDI", None), ("Drums", None), ("ableton_cli Kick", "kick"),
])
def test_role_for_name(name, role):
    assert gp.role_for_name(name, gp.merged_roles()) == role


def test_profile_roles_extend_defaults():
    roles = gp.merged_roles({"roles": {"stab": {"keywords": ["stab"]}, "kick": {"pad_notes": [35]}}})
    assert gp.role_for_name("Big Stab", roles) == "stab"
    assert roles["kick"]["pad_notes"] == [35] and "kick" in roles["kick"]["keywords"]


# ── Summary and tools ─────────────────────────────────────────────────────────

def test_summary_spells_out_progressions_in_key():
    p, _, _ = gp.load_profile("twostep_fixture")
    s = gp.summary(p, "G minor", {"Swing 16ths 57": True})
    assert s["swing"]["grooves_in_browser"] == {"Swing 16ths 57": True}
    first = s["harmony"]["in_key"]["progressions"][0]["chords"]
    assert [c["symbol"] for c in first] == ["Gm7", "Cm7"]
    assert s["harmony"]["in_key"]["scale_notes"] == ["G", "A", "Bb", "C", "D", "Eb", "F"]
    assert s["arrangement"]["sections"][1]["bars"] == "9-24"
    assert s["arrangement"]["total_bars"] == 56
    dorian = gp.summary(p, "G dorian")["harmony"]["in_key"]
    assert len(dorian["progressions"]) == 1 and "other modes" in dorian["note"]


def test_profile_tools():
    listed = json.loads(call(server.list_genre_profiles, None))
    ids = {p["id"] for p in listed["profiles"]}
    assert {"house", "twostep_fixture"} <= ids
    loaded = json.loads(call(server.load_genre_profile, None, name="house", key="A minor"))
    assert loaded["tempo"]["default"] == 124 and loaded["harmony"]["in_key"]["key"] == "A minor"
    assert "search_browser" in " ".join(loaded["build_notes"])
    assert call(server.load_genre_profile, None, name="polka").startswith("Error loading genre profile")
    assert call(server.load_genre_profile, None, name="house", key="H minor").startswith("Error")
    valid = json.loads(call(server.validate_genre_profile, None, name="house"))
    assert valid["valid"] is True and valid["errors"] == []
