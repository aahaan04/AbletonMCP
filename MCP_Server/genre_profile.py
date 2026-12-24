"""Genre profiles: load, validate and summarise genres/<id>.yaml.

A profile describes a genre's general conventions (tempo, swing, drum step
templates, harmony, bass, arrangement, mix, sound palette, do/avoid rules)
in a form Claude can build from and genre_check can check against. The
schema is documented in genres/README.md; validate() is its executable form.

Also holds the small music-theory helpers both sides need: scales, chord
qualities, roman-numeral degrees, and track/pad-name -> role matching.
Nothing here talks to Live.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Iterable, Optional

from .note_tools import NOTE_NAMES, parse_steps

SCHEMA_VERSION = 1
REPO_GENRES = Path(__file__).resolve().parent.parent / "genres"

# ── Music theory ───────────────────────────────────────────────────────────────

SCALES = {
    "major": (0, 2, 4, 5, 7, 9, 11),
    "minor": (0, 2, 3, 5, 7, 8, 10),
    "dorian": (0, 2, 3, 5, 7, 9, 10),
    "phrygian": (0, 1, 3, 5, 7, 8, 10),
    "lydian": (0, 2, 4, 6, 7, 9, 11),
    "mixolydian": (0, 2, 4, 5, 7, 9, 10),
    "harmonic_minor": (0, 2, 3, 5, 7, 8, 11),
}

# Intervals from the root. Display suffix: "" for maj, "m" for min, else the name.
QUALITIES = {
    "maj": (0, 4, 7), "min": (0, 3, 7), "dim": (0, 3, 6), "aug": (0, 4, 8),
    "sus2": (0, 2, 7), "sus4": (0, 5, 7), "6": (0, 4, 7, 9), "m6": (0, 3, 7, 9),
    "7": (0, 4, 7, 10), "maj7": (0, 4, 7, 11), "m7": (0, 3, 7, 10), "m7b5": (0, 3, 6, 10),
    "dim7": (0, 3, 6, 9), "7sus4": (0, 5, 7, 10), "add9": (0, 4, 7, 14), "madd9": (0, 3, 7, 14),
    "9": (0, 4, 7, 10, 14), "maj9": (0, 4, 7, 11, 14), "m9": (0, 3, 7, 10, 14),
    "m11": (0, 3, 7, 10, 14, 17),
}
_SUFFIX_LOWER = {"": "min", "7": "m7", "9": "m9", "11": "m11", "6": "m6", "add9": "madd9",
                 "dim": "dim", "o": "dim", "dim7": "dim7", "o7": "dim7", "m7b5": "m7b5", "ø": "m7b5"}
_SUFFIX_UPPER = {"": "maj", "7": "7", "maj7": "maj7", "9": "9", "maj9": "maj9", "6": "6",
                 "add9": "add9", "+": "aug", "aug": "aug"}
_SUFFIX_ANY = {"sus2": "sus2", "sus4": "sus4", "7sus4": "7sus4"}
_NUMERALS = ("VII", "VI", "IV", "V", "III", "II", "I")
_NUMERAL_INDEX = {"I": 0, "II": 1, "III": 2, "IV": 3, "V": 4, "VI": 5, "VII": 6}
_DEGREE = re.compile(r"^(?P<acc>[b#]?)(?P<num>VII|VI|IV|V|III|II|I|vii|vi|iv|v|iii|ii|i)(?P<suf>.*)$")
_FLAT_NAMES = {"DB": 1, "EB": 3, "GB": 6, "AB": 8, "BB": 10, "CB": 11, "FB": 4}


NOTE_FLATS = ("C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B")
# Semitones from a mode's tonic down to its parent major scale's tonic.
_PARENT_OFFSET = {"major": 0, "minor": 3, "harmonic_minor": 3, "dorian": -2, "phrygian": -4,
                  "lydian": -5, "mixolydian": -7}


def uses_flats(tonic: int, mode: str) -> bool:
    """Spell with flats in keys whose parent major is F, Bb, Eb, Ab, Db or Gb."""
    return (tonic + _PARENT_OFFSET.get(mode, 0)) % 12 in (5, 10, 3, 8, 1, 6)


def pc_name(pc: int, flats: bool = False) -> str:
    return (NOTE_FLATS if flats else NOTE_NAMES)[pc % 12]


def chord_symbol(root_pc: int, quality: str, flats: bool = False) -> str:
    suffix = {"maj": "", "min": "m"}.get(quality, quality)
    return pc_name(root_pc, flats) + suffix


def parse_degree(text: str) -> dict[str, Any]:
    """'i7' -> {degree: 0, shift: 0, quality: 'm7'}; 'bVIImaj7' -> degree 6,
    shift -1. Case gives minor/major; the suffix names the extension.
    Degrees count in the profile's mode; b/# shift that degree a semitone."""
    m = _DEGREE.match(str(text).strip())
    if not m:
        raise ValueError(f"not a roman-numeral degree: {text!r}")
    num, suf = m.group("num"), m.group("suf")
    lower = num == num.lower()
    quality = _SUFFIX_ANY.get(suf) or (_SUFFIX_LOWER if lower else _SUFFIX_UPPER).get(suf)
    if quality is None:
        raise ValueError(f"unknown chord suffix {suf!r} in {text!r} "
                         f"({'lower-case' if lower else 'upper-case'} numerals take: "
                         f"{', '.join(repr(s) for s in (_SUFFIX_LOWER if lower else _SUFFIX_UPPER))}, "
                         "or sus2/sus4/7sus4)")
    return {"degree": _NUMERAL_INDEX[num.upper()], "shift": {"b": -1, "#": 1}.get(m.group("acc"), 0),
            "quality": quality}


def parse_key(text: str) -> tuple[int, str]:
    """'F minor' / 'F# dorian' / 'Bb major' -> (tonic pitch class, mode)."""
    m = re.fullmatch(r"\s*([A-Ga-g])([#b]?)\s+([a-z_ ]+?)\s*", str(text))
    if not m:
        raise ValueError(f"key must look like 'F minor' or 'A dorian', got {text!r}")
    name = m.group(1).upper() + m.group(2).upper()
    pc = _FLAT_NAMES.get(name, NOTE_NAMES.index(name) if name in NOTE_NAMES else None)
    mode = m.group(3).strip().replace(" ", "_").lower()
    mode = {"aeolian": "minor", "ionian": "major"}.get(mode, mode)
    if pc is None or mode not in SCALES:
        raise ValueError(f"unknown key {text!r} (modes: {', '.join(SCALES)})")
    return pc, mode


def scale_pcs(tonic: int, mode: str) -> set[int]:
    return {(tonic + i) % 12 for i in SCALES[mode]}


def realize_degree(degree: str, tonic: int, mode: str, low: int = 48, high: int = 76) -> dict[str, Any]:
    """A degree as a chord in a key: symbol and a close voicing in [low, high]."""
    d = parse_degree(degree)
    root = (tonic + SCALES[mode][d["degree"]] + d["shift"]) % 12
    base = low + ((root - low) % 12)
    pitches = [base + i for i in QUALITIES[d["quality"]]]
    while pitches[-1] > high and pitches[0] - 12 >= 0:
        pitches = [p - 12 for p in pitches]
    flats = uses_flats(tonic, mode) or d["shift"] < 0
    return {"degree": degree, "symbol": chord_symbol(root, d["quality"], flats),
            "quality": d["quality"], "pitches": pitches}


def identify_chord(pitches: Iterable[int], prefer: Iterable[str] = ()) -> Optional[tuple[int, str]]:
    """(root pc, quality) for MIDI pitches, or None. Exact matches win, then
    a root on the lowest note (F Ab C Eb is Fm7, not Ab6). A triad must
    contain its root; four or more notes may be a rootless voicing of a
    larger chord (e.g. m9 without the root). Then qualities in `prefer`."""
    pitches = list(pitches)
    pcs = {p % 12 for p in pitches}
    if len(pcs) < 3:
        return None
    bass = min(pitches) % 12
    prefer = list(prefer)
    order = prefer + [q for q in QUALITIES if q not in prefer]
    best = None
    for rank, quality in enumerate(order):
        if quality not in QUALITIES:
            continue
        for root in range(12):
            tpl = {(root + i) % 12 for i in QUALITIES[quality]}
            if not pcs <= tpl:
                continue
            exact = pcs == tpl
            if root not in pcs and (len(pcs) < 4 or exact):
                continue
            score = (0 if exact else 1 if root in pcs else 2, root != bass, rank, len(tpl))
            if best is None or score < best[0]:
                best = (score, root, quality)
    return None if best is None else (best[1], best[2])


# ── Roles (track and pad names) ────────────────────────────────────────────────

DRUM_ROLES = ("kick", "snare", "clap", "rim", "closed_hat", "open_hat", "percussion", "shaker",
              "ride", "crash", "tom")
DEFAULT_ROLES: dict[str, dict[str, Any]] = {
    "kick": {"keywords": ["kick", "bass drum", "bassdrum", "bd", "kik"], "pad_notes": [36]},
    "snare": {"keywords": ["snare", "sd"], "pad_notes": [38]},
    "clap": {"keywords": ["clap", "handclap", "cp"], "pad_notes": [39]},
    "rim": {"keywords": ["rim", "rimshot", "rim shot", "stick"], "pad_notes": [37]},
    "closed_hat": {"keywords": ["closed hat", "closed hi hat", "hihat closed", "hi hat closed",
                                "closed hihat", "chh", "hh", "hat", "hats", "hihat", "hi hat", "hi-hat"],
                   "pad_notes": [42, 44]},
    "open_hat": {"keywords": ["open hat", "open hi hat", "hihat open", "hi hat open", "open hihat",
                              "ohh", "oh"], "pad_notes": [46]},
    "percussion": {"keywords": ["perc", "percussion", "conga", "bongo", "cowbell", "tamb", "clave",
                                "timbale", "agogo", "block"], "pad_notes": []},
    "shaker": {"keywords": ["shaker", "shake", "maraca", "cabasa"], "pad_notes": []},
    "ride": {"keywords": ["ride"], "pad_notes": [51]},
    "crash": {"keywords": ["crash", "cymbal"], "pad_notes": [49]},
    "tom": {"keywords": ["tom"], "pad_notes": [43, 45, 47]},
    "bass": {"keywords": ["bass", "sub", "reese", "808 bass"], "pad_notes": []},
    "chords": {"keywords": ["chord", "chords", "keys", "organ", "piano", "rhodes", "epiano",
                            "stab", "stabs", "pad", "pads"], "pad_notes": []},
    "lead": {"keywords": ["lead", "melody", "hook", "arp", "pluck", "synth"], "pad_notes": []},
    "vocal": {"keywords": ["vocal", "vox", "voice", "chop"], "pad_notes": []},
    "fx": {"keywords": ["fx", "riser", "sweep", "impact", "noise", "uplifter", "downlifter"], "pad_notes": []},
}
HARMONIC_ROLES = ("chords",)


def merged_roles(profile: Optional[dict[str, Any]] = None) -> dict[str, dict[str, Any]]:
    extra = (profile or {}).get("roles") or {}
    # A profile's own new roles come first, so they win ties ("Stab" -> stab, not chords).
    roles = {k: {"keywords": [], "pad_notes": []} for k in extra if k not in DEFAULT_ROLES}
    roles.update({k: {"keywords": list(v["keywords"]), "pad_notes": list(v["pad_notes"])}
                  for k, v in DEFAULT_ROLES.items()})
    for role, spec in extra.items():
        entry = roles.setdefault(role, {"keywords": [], "pad_notes": []})
        entry["keywords"] = list(spec.get("keywords") or []) + entry["keywords"]
        if spec.get("pad_notes"):
            entry["pad_notes"] = list(spec["pad_notes"])
    return roles


def _keyword_hit(keyword: str, name: str) -> bool:
    if len(keyword) <= 3:
        return re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", name) is not None
    return keyword in name


def role_for_name(name: str, roles: dict[str, dict[str, Any]]) -> Optional[str]:
    """The role whose longest matching keyword is longest ('Bass Drum' is a
    kick, not bass; 'Open Hi Hat' an open hat, not a closed one)."""
    lowered = re.sub(r"[_\-]+", " ", str(name).lower())
    best = None
    for role, spec in roles.items():
        for kw in spec["keywords"]:
            if _keyword_hit(kw.lower(), lowered) and (best is None or len(kw) > best[0]):
                best = (len(kw), role)
    return best[1] if best else None


# ── Loading ────────────────────────────────────────────────────────────────────

class ProfileError(Exception):
    pass


def profile_dirs() -> list[Path]:
    dirs = [Path(p) for p in os.environ.get("ABLETON_MCP_GENRES_DIR", "").split(os.pathsep) if p]
    state = os.environ.get("ABLETON_MCP_STATE_DIR", "") or (Path.home() / ".ableton-mcp")
    return dirs + [REPO_GENRES, Path(state) / "genres"]


def _profile_files() -> list[Path]:
    seen, out = set(), []
    for d in profile_dirs():
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            if p.suffix.lower() in (".yaml", ".yml") and p.stem.lower() not in seen:
                seen.add(p.stem.lower())
                out.append(p)
    return out


def find_profile(name: str) -> Path:
    """A profile by id, alias, or path to a .yaml file."""
    text = str(name).strip()
    path = Path(text)
    if path.suffix.lower() in (".yaml", ".yml"):
        if path.is_file():
            return path
        raise ProfileError(f"no profile file {text!r}")
    wanted = re.sub(r"[\s_-]+", " ", text.lower())
    files = _profile_files()
    for p in files:
        if re.sub(r"[\s_-]+", " ", p.stem.lower()) == wanted:
            return p
    for p in files:
        try:
            data = read_yaml(p)
        except ProfileError:
            continue
        names = [data.get("name", "")] + list(data.get("aliases") or [])
        if any(re.sub(r"[\s_-]+", " ", str(n).lower()) == wanted for n in names):
            return p
    known = ", ".join(p.stem for p in files) or "none"
    raise ProfileError(f"no genre profile {text!r}; available: {known}")


def read_yaml(path: Path) -> dict[str, Any]:
    import yaml

    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        raise ProfileError(f"{path.name}: cannot read YAML ({e})")
    if not isinstance(data, dict):
        raise ProfileError(f"{path.name}: top level must be a mapping")
    # YAML reads unquoted 7 and 9 as numbers; chord qualities are names.
    hm = data.get("harmony")
    if isinstance(hm, dict) and isinstance(hm.get("chord_vocabulary"), list):
        hm["chord_vocabulary"] = [str(q) if isinstance(q, int) and not isinstance(q, bool) else q
                                  for q in hm["chord_vocabulary"]]
    return data


def load_profile(name: str) -> tuple[dict[str, Any], Path, list[str]]:
    """(profile, path, warnings). Raises ProfileError listing every schema error."""
    path = find_profile(name)
    data = read_yaml(path)
    errors, warnings = validate(data, path.stem)
    if errors:
        raise ProfileError(f"{path.name} is not a valid profile:\n- " + "\n- ".join(errors))
    return data, path, warnings


def list_profiles() -> list[dict[str, Any]]:
    out = []
    for p in _profile_files():
        entry: dict[str, Any] = {"id": p.stem, "file": str(p)}
        try:
            data = read_yaml(p)
            errors, _ = validate(data, p.stem)
            t = data.get("tempo") or {}
            entry.update(name=data.get("name"), summary=data.get("summary"),
                         tempo=f"{t.get('min')}-{t.get('max')} (default {t.get('default')})",
                         valid=not errors)
            if errors:
                entry["errors"] = len(errors)
        except ProfileError as e:
            entry.update(valid=False, error=str(e))
        out.append(entry)
    return out


# ── Validation ─────────────────────────────────────────────────────────────────

CHECK_TYPES = {
    "kick_four_on_floor": "kick on every beat of every bar in these sections (expect true/false)",
    "backbeat": "snare or clap on beats 2 and 4 of every bar (expect true/false)",
    "offbeat_open_hat": "open hat on the off-beat 8ths ('and' of each beat) (expect true/false)",
    "kick_matches_template": "kick hits match one of drums.patterns' kick rows for the section type",
}
PALETTE_CATEGORIES = ("all", "instruments", "sounds", "drums", "audio_effects", "midi_effects",
                      "user_library", "packs")
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class _V:
    def __init__(self):
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def err(self, where, msg):
        self.errors.append(f"{where}: {msg}")

    def warn(self, where, msg):
        self.warnings.append(f"{where}: {msg}")

    def mapping(self, data, key, where, required=True):
        v = data.get(key) if isinstance(data, dict) else None
        if v is None:
            if required:
                self.err(where, f"missing '{key}'")
            return None
        if not isinstance(v, dict):
            self.err(f"{where}.{key}", "must be a mapping")
            return None
        return v

    def seq(self, data, key, where, required=True, of=str, min_len=0):
        v = data.get(key) if isinstance(data, dict) else None
        if v is None:
            if required:
                self.err(where, f"missing '{key}'")
            return []
        if not isinstance(v, list) or not all(isinstance(x, of) for x in v):
            self.err(f"{where}.{key}", f"must be a list of {of.__name__ if isinstance(of, type) else 'items'}")
            return []
        if len(v) < min_len:
            self.err(f"{where}.{key}", f"needs at least {min_len} entries")
        return v

    def text(self, data, key, where, required=True):
        v = data.get(key) if isinstance(data, dict) else None
        if v is None:
            if required:
                self.err(where, f"missing '{key}'")
            return None
        if not isinstance(v, str) or not v.strip():
            self.err(f"{where}.{key}", "must be a non-empty string")
            return None
        return v

    def number(self, data, key, where, lo, hi, required=True, integer=False):
        v = data.get(key) if isinstance(data, dict) else None
        if v is None:
            if required:
                self.err(where, f"missing '{key}'")
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)) or (integer and not isinstance(v, int)):
            self.err(f"{where}.{key}", f"must be {'an integer' if integer else 'a number'}")
            return None
        if not lo <= v <= hi:
            self.err(f"{where}.{key}", f"{v} outside {lo}..{hi}")
            return None
        return v

    def range3(self, data, key, where, lo, hi, integer=False):
        r = self.mapping(data, key, where)
        if r is None:
            return None
        w = f"{where}.{key}"
        a, b, d = (self.number(r, k, w, lo, hi, integer=integer) for k in ("min", "max", "default"))
        if None not in (a, b, d) and not a <= d <= b:
            self.err(w, f"need min <= default <= max, got {a}, {d}, {b}")
        return r


def _empty_values(node: Any, where: str, v: "_V") -> None:
    """A key with no value is nearly always a YAML slip: inside a {...} mapping an
    unquoted comma ends the value, and the rest of the text becomes a new key."""
    if isinstance(node, dict):
        for k, val in node.items():
            w = f"{where}.{k}"
            if val is None:
                v.err(w, "has no value (inside {...}, an unquoted comma splits text: quote strings that contain commas)")
            else:
                _empty_values(val, w, v)
    elif isinstance(node, list):
        for i, item in enumerate(node):
            _empty_values(item, f"{where}[{i}]", v)


def validate(data: Any, file_stem: Optional[str] = None) -> tuple[list[str], list[str]]:
    """(errors, warnings) for a parsed profile. Errors make it unusable."""
    v = _V()
    if not isinstance(data, dict):
        return ["top level must be a mapping"], []
    _empty_values(data, "profile", v)
    known_top = {"schema_version", "id", "name", "summary", "aliases", "basis", "time_signature", "tempo",
                 "swing", "roles", "drums", "harmony", "bass", "arrangement", "mix", "palette", "rules",
                 "do", "avoid", "notes"}
    for k in data:
        if k not in known_top:
            v.warn("profile", f"unknown key '{k}' (ignored)")
    if data.get("schema_version") != SCHEMA_VERSION:
        v.err("schema_version", f"must be {SCHEMA_VERSION}")
    pid = v.text(data, "id", "profile")
    if pid and not _ID.match(pid):
        v.err("id", "use lower-case letters, digits, _ and -")
    if pid and file_stem and pid != file_stem:
        v.err("id", f"'{pid}' must equal the file name '{file_stem}'")
    v.text(data, "name", "profile")
    v.text(data, "summary", "profile", required=False)
    v.seq(data, "aliases", "profile", required=False)
    ts = data.get("time_signature", "4/4")
    if ts != "4/4":
        v.warn("time_signature", "the checker assumes 4/4 bars of 16 steps")
    v.range3(data, "tempo", "profile", 40, 250)

    roles = merged_roles(data if isinstance(data.get("roles"), dict) else None)
    if data.get("roles") is not None:
        rm = v.mapping(data, "roles", "profile", required=False) or {}
        for role, spec in rm.items():
            if not isinstance(spec, dict):
                v.err(f"roles.{role}", "must be a mapping with keywords and/or pad_notes")
                continue
            v.seq(spec, "keywords", f"roles.{role}", required=False)
            for n in v.seq(spec, "pad_notes", f"roles.{role}", required=False, of=int):
                if not 0 <= n <= 127:
                    v.err(f"roles.{role}.pad_notes", f"{n} outside 0..127")

    def check_roles(names, where):
        for r in names:
            if r not in roles:
                v.err(where, f"unknown role '{r}' (known: {', '.join(roles)}; add it under roles)")

    # arrangement first: other sections refer to its section types
    types: set[str] = set()
    arr = v.mapping(data, "arrangement", "profile")
    if arr is not None:
        secs = arr.get("sections")
        if not isinstance(secs, list) or not secs:
            v.err("arrangement.sections", "must be a non-empty list")
            secs = []
        for i, s in enumerate(secs):
            w = f"arrangement.sections[{i}]"
            if not isinstance(s, dict):
                v.err(w, "must be a mapping")
                continue
            v.text(s, "name", w)
            t = v.text(s, "type", w)
            if t:
                types.add(t)
            bars = v.number(s, "bars", w, 1, 512, integer=True)
            if bars and bars % 4:
                v.warn(w, f"{bars} bars is not a multiple of 4")
            for key in ("elements", "enters", "leaves"):
                check_roles(v.seq(s, key, w, required=(key == "elements")), f"{w}.{key}")
            v.text(s, "notes", w, required=False)

    def check_types(names, where):
        for t in names:
            if t not in types:
                v.err(where, f"section type '{t}' is not used in arrangement.sections "
                             f"({', '.join(sorted(types)) or 'none'})")

    sw = v.mapping(data, "swing", "profile")
    if sw is not None:
        v.text(sw, "feel", "swing")
        v.seq(sw, "grooves", "swing")
        if sw.get("global_amount") is not None:
            v.range3(sw, "global_amount", "swing", 0.0, 1.3)
        swung = v.seq(sw, "swung_parts", "swing")
        straight = v.seq(sw, "straight_parts", "swing")
        check_roles(swung, "swing.swung_parts")
        check_roles(straight, "swing.straight_parts")
        both = set(swung) & set(straight)
        if both:
            v.err("swing", f"{', '.join(sorted(both))} both swung and straight")
        if swung and not sw.get("grooves"):
            v.err("swing.grooves", "swung_parts need at least one groove")
        if swung and sw.get("global_amount") is None:
            v.err("swing", "swung_parts need global_amount (a new Set starts at 0, so nothing swings)")

    dr = v.mapping(data, "drums", "profile")
    if dr is not None:
        spb = v.number(dr, "steps_per_bar", "drums", 4, 48, required=False, integer=True) or 16
        vel = v.mapping(dr, "velocity", "drums")
        if vel is not None:
            for k in ("accent", "normal", "ghost"):
                v.number(vel, k, "drums.velocity", 1, 127, integer=True)
        v.seq(dr, "guidance", "drums", required=False)
        pats = v.mapping(dr, "patterns", "drums")
        for stype, variants in (pats or {}).items():
            w = f"drums.patterns.{stype}"
            check_types([stype], w)
            if not isinstance(variants, list) or not 1 <= len(variants) <= 6:
                v.err(w, "must be a list of 1 to 6 variations (2 to 4 recommended)")
                continue
            if len(variants) < 2:
                v.warn(w, "only one variation; 2 to 4 are recommended")
            for j, var in enumerate(variants):
                wj = f"{w}[{j}]"
                if not isinstance(var, dict):
                    v.err(wj, "must be a mapping of role -> step string")
                    continue
                v.text(var, "name", wj)
                rows = {k: s for k, s in var.items() if k not in ("name", "notes")}
                if not rows:
                    v.err(wj, "has no rows")
                for role, steps in rows.items():
                    if role not in roles:
                        v.err(wj, f"unknown role '{role}'")
                    elif role not in DRUM_ROLES and role not in (data.get("roles") or {}):
                        v.warn(wj, f"'{role}' is not a drum role")
                    try:
                        _, n = parse_steps(steps, 100, 127, 60)
                    except ValueError as e:
                        v.err(f"{wj}.{role}", str(e))
                        continue
                    if n == 0 or n % spb:
                        v.err(f"{wj}.{role}", f"{n} steps; must be a whole number of bars of {spb}")

    hm = v.mapping(data, "harmony", "profile")
    vocab: list[str] = []
    if hm is not None:
        modes = v.seq(hm, "modes", "harmony", min_len=1)
        for m in modes:
            if m not in SCALES:
                v.err("harmony.modes", f"unknown mode '{m}' ({', '.join(SCALES)})")
        for k in v.seq(hm, "keys", "harmony", required=False):
            try:
                _, mode = parse_key(k)
                if modes and mode not in modes:
                    v.warn("harmony.keys", f"'{k}' uses a mode not in harmony.modes")
            except ValueError as e:
                v.err("harmony.keys", str(e))
        vocab = v.seq(hm, "chord_vocabulary", "harmony", min_len=1)
        for q in vocab:
            if q not in QUALITIES:
                v.err("harmony.chord_vocabulary", f"unknown quality '{q}' ({', '.join(QUALITIES)})")
        v.text(hm, "voicing", "harmony")
        reg = v.mapping(hm, "register", "harmony", required=False)
        if reg is not None:
            lo = v.number(reg, "low", "harmony.register", 0, 127, integer=True)
            hi = v.number(reg, "high", "harmony.register", 0, 127, integer=True)
            if lo is not None and hi is not None and hi - lo < 12:
                v.err("harmony.register", "needs at least an octave")
        progs = hm.get("progressions")
        if not isinstance(progs, list) or not progs:
            v.err("harmony.progressions", "must be a non-empty list")
            progs = []
        for i, p in enumerate(progs):
            w = f"harmony.progressions[{i}]"
            if not isinstance(p, dict):
                v.err(w, "must be a mapping")
                continue
            degs = v.seq(p, "degrees", w, min_len=1)
            for d in degs:
                try:
                    q = parse_degree(d)["quality"]
                    if vocab and q not in vocab:
                        v.warn(w, f"'{d}' is a {q} chord, not in chord_vocabulary")
                except ValueError as e:
                    v.err(w, str(e))
            bpc = p.get("bars_per_chord", 1)
            if isinstance(bpc, list):
                if len(bpc) != len(degs) or not all(isinstance(x, (int, float)) and x > 0 for x in bpc):
                    v.err(w, "bars_per_chord list must give a positive length per degree")
            elif not isinstance(bpc, (int, float)) or isinstance(bpc, bool) or bpc <= 0:
                v.err(w, "bars_per_chord must be a positive number or a list")
            if p.get("mode") is not None and p.get("mode") not in SCALES:
                v.err(w, f"unknown mode '{p.get('mode')}'")
            check_types(v.seq(p, "sections", w, required=False), f"{w}.sections")
            v.text(p, "notes", w, required=False)

    bs = v.mapping(data, "bass", "profile")
    if bs is not None:
        reg = v.mapping(bs, "register", "bass")
        if reg is not None:
            v.number(reg, "low", "bass.register", 0, 127, integer=True)
            v.number(reg, "high", "bass.register", 0, 127, integer=True)
        styles = bs.get("styles")
        if not isinstance(styles, list) or not styles:
            v.err("bass.styles", "must be a non-empty list")
            styles = []
        for i, s in enumerate(styles):
            w = f"bass.styles[{i}]"
            if not isinstance(s, dict):
                v.err(w, "must be a mapping")
                continue
            v.text(s, "name", w)
            v.text(s, "pitches", w)
            try:
                _, n = parse_steps(s.get("rhythm", ""), 100, 127, 60)
                if n == 0 or n % 16:
                    v.err(f"{w}.rhythm", f"{n} steps; must be whole bars of 16")
            except ValueError as e:
                v.err(f"{w}.rhythm", str(e))
            check_types(v.seq(s, "sections", w, required=False), f"{w}.sections")

    mx = v.mapping(data, "mix", "profile")
    if mx is not None:
        loud = v.text(mx, "loudest_section", "mix")
        if loud:
            check_types([loud], "mix.loudest_section")
        lv = v.mapping(mx, "relative_levels_db", "mix")
        for role, db in (lv or {}).items():
            check_roles([role], "mix.relative_levels_db")
            v.number(lv, role, "mix.relative_levels_db", -60, 6)
        v.number(mx, "master_peak_max", "mix", 0.1, 1.0, required=False)
        v.seq(mx, "notes", "mix", required=False)

    pal = v.mapping(data, "palette", "profile")
    for role, spec in (pal or {}).items():
        w = f"palette.{role}"
        if role != "drum_kit":
            check_roles([role], w)
        if not isinstance(spec, dict):
            v.err(w, "must be a mapping with search (and category, fallback)")
            continue
        v.seq(spec, "search", w, min_len=1)
        cat = spec.get("category", "all")
        if not isinstance(cat, str) or (cat not in PALETTE_CATEGORIES and "/" not in cat):
            v.err(f"{w}.category", f"use one of {', '.join(PALETTE_CATEGORIES)} or a browser path")
        v.text(spec, "fallback", w)

    rules = data.get("rules")
    if not isinstance(rules, list):
        v.err("rules", "must be a list (may be empty)")
        rules = []
    ids = set()
    for i, r in enumerate(rules):
        w = f"rules[{i}]"
        if not isinstance(r, dict):
            v.err(w, "must be a mapping")
            continue
        rid = v.text(r, "id", w)
        if rid in ids:
            v.err(w, f"duplicate id '{rid}'")
        ids.add(rid)
        check = v.text(r, "check", w)
        if check and check not in CHECK_TYPES:
            v.err(w, f"unknown check '{check}' ({', '.join(CHECK_TYPES)})")
        check_types(v.seq(r, "sections", w, min_len=1), f"{w}.sections")
        if check != "kick_matches_template" and not isinstance(r.get("expect"), bool):
            v.err(w, "expect must be true or false")
        if r.get("severity", "fail") not in ("fail", "warn"):
            v.err(w, "severity must be fail or warn")
        v.text(r, "message", w)
        if check == "kick_matches_template" and dr is not None:
            for t in r.get("sections") or []:
                if not any("kick" in var for var in ((dr.get("patterns") or {}).get(t) or [])
                           if isinstance(var, dict)):
                    v.err(w, f"no kick template in drums.patterns.{t}")
    v.seq(data, "do", "profile", min_len=1)
    v.seq(data, "avoid", "profile", min_len=1)
    return v.errors, v.warnings


# ── Build-ready summary ────────────────────────────────────────────────────────

def section_plan(profile: dict[str, Any]) -> list[dict[str, Any]]:
    bar, out = 1, []
    for s in profile["arrangement"]["sections"]:
        out.append({"name": s["name"], "type": s["type"], "bars": f"{bar}-{bar + s['bars'] - 1}",
                    "elements": s["elements"]}
                   | ({"enters": s["enters"]} if s.get("enters") else {})
                   | ({"leaves": s["leaves"]} if s.get("leaves") else {})
                   | ({"notes": s["notes"]} if s.get("notes") else {}))
        bar += s["bars"]
    return out


def summary(profile: dict[str, Any], key: Optional[str] = None,
            groove_check: Optional[dict[str, bool]] = None) -> dict[str, Any]:
    """Everything a build needs, compact. With key ('F minor'), progressions
    are also spelled out as chord symbols and MIDI pitches."""
    p = profile
    out: dict[str, Any] = {"id": p["id"], "name": p["name"]}
    if p.get("summary"):
        out["summary"] = p["summary"]
    out["tempo"] = p["tempo"]
    sw = dict(p["swing"])
    if groove_check is not None:
        sw["grooves_in_browser"] = groove_check
    out["swing"] = sw
    out["drums"] = {k: p["drums"][k] for k in ("steps_per_bar", "velocity", "guidance", "patterns")
                    if k in p["drums"]}
    out["drums"].setdefault("steps_per_bar", 16)
    hm = dict(p["harmony"])
    if key:
        tonic, mode = parse_key(key)
        reg = hm.get("register") or {"low": 48, "high": 76}
        realized, skipped = [], 0
        for prog in hm["progressions"]:
            if prog.get("mode") not in (None, mode):
                skipped += 1        # written for another mode; its degrees would mean other chords
                continue
            realized.append({"degrees": prog["degrees"], "bars_per_chord": prog.get("bars_per_chord", 1),
                             "chords": [{k: c[k] for k in ("symbol", "pitches")}
                                        for c in (realize_degree(d, tonic, mode, reg["low"], reg["high"])
                                                  for d in prog["degrees"])]})
        flats = uses_flats(tonic, mode)
        hm["in_key"] = {"key": key,
                        "scale_notes": [pc_name(tonic + i, flats) for i in SCALES[mode]],
                        "progressions": realized}
        if skipped:
            hm["in_key"]["note"] = f"{skipped} progression(s) are for other modes and were not spelled out"
        if mode not in hm.get("modes", []):
            hm["in_key"]["warning"] = f"{mode} is not one of this genre's modes ({', '.join(hm['modes'])})"
    out["harmony"] = hm
    out["bass"] = p["bass"]
    out["arrangement"] = {"sections": section_plan(p),
                          "total_bars": sum(s["bars"] for s in p["arrangement"]["sections"])}
    out["mix"] = p["mix"]
    out["palette"] = p["palette"]
    out["rules"] = [{k: r[k] for k in ("id", "check", "sections", "expect", "message") if k in r}
                    for r in p.get("rules") or []]
    out["do"], out["avoid"] = p["do"], p["avoid"]
    if p.get("roles"):
        out["roles"] = p["roles"]
    out["build_notes"] = [
        "Palette: try each search term with search_browser(term, category) in order; use the fallback if none loads.",
        "Drum rows are write_drum_pattern step strings (x hit, X accent, o ghost, . rest), 16 steps per bar.",
        "Put swung parts (swing.swung_parts) on their own tracks/clips: a groove applies to a whole clip.",
        "Swing: load_groove(name) the first groove found, assign_groove to swung parts, clear_clip_groove on "
        "straight parts, set_groove_amount(swing.global_amount.default).",
        "Name tracks by role (Kick, Hats, Bass, Chords) and set locators named like arrangement sections, so "
        "check_against_profile can read them. Run check_against_profile when done.",
    ]
    return out
