"""check_against_profile: compare a Live Set with a genre profile.

Pure: works on a "view" dict (build_view assembles it from Live reads), so
it is unit-tested without Live. Every check returns pass / warn / fail /
skip with a short, actionable detail, e.g. "Main (main) bars 17-32: kick is
four-on-the-floor; the main groove is broken-kick".

How the Set is read:
* Roles: a track's role comes from its name (Kick, Hats, Bass, Chords...);
  on a track with a Drum Rack each note's role comes from its pad's name
  (fallback: the role's usual pad notes). Muted tracks and notes are skipped.
* Sections: locators, matched to the profile's section names/types by name.
  Arrangement notes are placed in time (looped clips unfolded). Without
  locators or Arrangement clips, each Session scene row is one section
  (its clips play together, shorter ones looped); a row whose clip names
  name no section counts as the loudest section type (the main groove).
* Grooves: Session clips' grooves (Live does not expose an Arrangement
  clip's groove; Arrangement copies keep their source clip's groove).
"""

from __future__ import annotations

import math
import re
from typing import Any, Optional

from .genre_profile import (HARMONIC_ROLES, NOTE_NAMES, chord_symbol, identify_chord, merged_roles,
                            parse_key, role_for_name, scale_pcs)
from .note_tools import parse_steps

STEP = 0.25            # 16th notes, in beats
GRID_TOL = 0.07        # a note this close to a 16th counts as on it
DRUM_DEVICE = "DrumGroupDevice"


# ── View: what the checker needs from Live ─────────────────────────────────────

def _rows(notes):
    out = []
    for n in notes or []:
        if isinstance(n, dict):
            if n.get("mute"):
                continue
            out.append((int(n["pitch"]), float(n["start_time"]), float(n.get("duration", 0.25)),
                        float(n.get("velocity", 100))))
        else:
            if len(n) > 4 and n[4]:
                continue
            out.append((int(n[0]), float(n[1]), float(n[2]), float(n[3])))
    return out


def build_view(snapshot: dict[str, Any], track_infos: dict[int, dict[str, Any]],
               pads: dict[int, list[dict[str, Any]]], pool: dict[str, Any],
               levels: Optional[dict[str, Any]] = None, levels_age: Optional[float] = None) -> dict[str, Any]:
    """snapshot: get_session_snapshot(include_notes=True); track_infos:
    get_track_info per track (for clip grooves); pads: get_drum_pads per
    track with a Drum Rack; pool: get_groove_pool; levels: the last
    measure_levels result."""
    s = snapshot["session"]
    bpb = 4.0 * s.get("signature_numerator", 4) / s.get("signature_denominator", 4)
    tracks = []
    for t in snapshot["tracks"]:
        info = track_infos.get(t["index"], {})
        grooves = {sl["index"]: (sl.get("clip") or {}).get("groove") for sl in info.get("clip_slots", [])}
        session = []
        for sl in t.get("clip_slots", []):
            c = sl.get("clip")
            if not c or not c.get("is_midi_clip", True):
                continue
            session.append({"slot": sl["index"], "name": c.get("name", ""), "length": float(c.get("length", 0)),
                            "groove": grooves.get(sl["index"]), "notes": _rows(c.get("notes"))})
        arrangement = []
        for c in t.get("arrangement_clips", []):
            if not c.get("is_midi_clip", True):
                continue
            arrangement.append({"name": c.get("name", ""), "start": float(c["start_time"]),
                                "end": float(c["end_time"]), "looping": bool(c.get("looping", True)),
                                "loop_start": float(c.get("loop_start") or 0.0),
                                "loop_end": float(c.get("loop_end") or c.get("length") or 0.0),
                                "notes": _rows(c.get("notes"))})
        tracks.append({"index": t["index"], "name": t["name"], "mute": bool(t.get("mute")),
                       "pads": {p["note"]: p["name"] for p in pads.get(t["index"], [])} or None,
                       "session_clips": session, "arrangement_clips": arrangement})
    return {"tempo": float(s.get("tempo", 120.0)), "beats_per_bar": bpb,
            "groove_amount": float(s.get("groove_amount") or 0.0),
            "grooves": pool.get("grooves", []),
            "locators": sorted(({"name": c["name"], "time": float(c["time"])}
                                for c in snapshot.get("cue_points", [])), key=lambda c: c["time"]),
            "tracks": tracks, "levels": levels, "levels_age_sec": levels_age}


def read_view(send, levels: Optional[dict[str, Any]] = None, levels_age: Optional[float] = None) -> dict[str, Any]:
    """The reads build_view needs, through any send(command, params) function.
    Read-only: snapshot with notes, track info and drum pads per track, pool."""
    snap = send("get_session_snapshot", {"include_notes": True, "include_params": False})
    infos, pads = {}, {}
    for t in snap["tracks"]:
        if any(sl.get("clip") for sl in t.get("clip_slots", [])):
            infos[t["index"]] = send("get_track_info", {"track_index": t["index"]})
        if any(d.get("class_name") == DRUM_DEVICE for d in t.get("devices", [])):
            try:
                pads[t["index"]] = send("get_drum_pads", {"track_index": t["index"]})["pads"]
            except Exception:
                pass
    try:
        pool = send("get_groove_pool")
    except Exception:
        pool = {"grooves": []}
    return build_view(snap, infos, pads, pool, levels, levels_age)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _norm(text: str) -> str:
    return re.sub(r"[^a-z]+", " ", str(text).lower()).strip()


def section_type_for(name: str, profile: dict[str, Any]) -> Optional[str]:
    """Profile section type for a locator or clip name ('Drop 2' -> drop)."""
    n = _norm(name)
    if not n:
        return None
    secs = profile["arrangement"]["sections"]
    for s in secs:
        if _norm(s["name"]) == n:
            return s["type"]
    for s in secs:
        if _norm(s["type"]) == n:
            return s["type"]
    words = set(n.split())
    for s in secs:
        if set(_norm(s["type"]).split()) <= words or set(_norm(s["name"]).split()) <= words:
            return s["type"]
    for s in secs:
        if _norm(s["type"]) in n or n in _norm(s["type"]):
            return s["type"]
    synonyms = {"breakdown": "break", "buildup": "build", "build up": "build", "riser": "build"}
    for word, target in synonyms.items():
        if word in n and any(s["type"] == target for s in secs):
            return target
    return None


def _ranges(bars: list[int]) -> str:
    bars = sorted(set(bars))
    out, start = [], None
    for i, b in enumerate(bars):
        if start is None:
            start = b
        if i + 1 == len(bars) or bars[i + 1] != b + 1:
            out.append(f"{start}" if start == b else f"{start}-{b}")
            start = None
    return ", ".join(out)


def _note_roles(track: dict[str, Any], roles: dict[str, Any]) -> Any:
    """A function pitch -> role (or None) for this track."""
    track_role = role_for_name(track["name"], roles)
    pads = track.get("pads")
    if pads:
        by_note = {}
        for note, name in pads.items():
            by_note[int(note)] = role_for_name(name, roles)
        for role, spec in roles.items():
            for n in spec.get("pad_notes", []):
                if by_note.get(n) is None and n in by_note:
                    by_note[n] = role
        return lambda p: by_note.get(p)
    if track_role is None:
        return lambda p: None
    return lambda p: track_role


def _unfold(clip: dict[str, Any]) -> list[tuple]:
    """Arrangement notes in song time (beats), looped clips repeated."""
    start, end = clip["start"], clip["end"]
    ls, le = clip["loop_start"], clip["loop_end"]
    span = le - ls
    out = []
    reps = int(math.ceil((end - start) / span)) if clip["looping"] and span > 0 else 1
    for k in range(max(1, reps)):
        for p, t, d, v in clip["notes"]:
            if clip["looping"] and span > 0 and not ls - 1e-6 <= t < le - 1e-6:
                continue
            at = start + (t - ls) + k * span
            if start - 1e-6 <= at < end - 1e-6:
                out.append((p, at, d, v))
    return out


class _Section:
    def __init__(self, name, stype, start, end, bpb, source):
        self.name, self.type, self.start, self.end, self.bpb = name, stype, start, end, bpb
        self.source = source          # "arrangement" or "session clip '...' (track N slot M)"

    @property
    def first_bar(self):
        return int(round(self.start / self.bpb)) + 1

    @property
    def bars(self):
        return max(0, int(round((self.end - self.start) / self.bpb)))

    def label(self):
        if self.source == "arrangement":
            return f"{self.name} ({self.type})"
        return f"{self.source}, as {self.type}"


def _sections_and_events(view, profile, roles):
    """[(section, {bar: {role: set(steps)}}, chords, pitched_notes)]."""
    bpb = view["beats_per_bar"]
    live = [t for t in view["tracks"] if not t["mute"]]
    arr_end = max((c["end"] for t in live for c in t["arrangement_clips"]), default=0.0)
    out = []
    locs = view["locators"]
    if locs and arr_end > 0:
        for i, loc in enumerate(locs):
            end = locs[i + 1]["time"] if i + 1 < len(locs) else max(arr_end, loc["time"])
            if end <= loc["time"]:
                continue
            out.append(_Section(loc["name"], section_type_for(loc["name"], profile), loc["time"], end,
                                bpb, "arrangement"))
        events = []
        for t in live:
            role_of = _note_roles(t, roles)
            for c in t["arrangement_clips"]:
                for p, at, d, v in _unfold(c):
                    events.append((t, role_of(p), p, at, d, v))
        result = []
        for sec in out:
            result.append((sec, [e for e in events if sec.start - 1e-6 <= e[3] < sec.end - 1e-6]))
        return result, "arrangement"
    # Session: one section per scene row (clips in a row play together);
    # shorter clips loop to the longest clip's length.
    loud = profile["mix"]["loudest_section"]
    rows: dict[int, list] = {}
    for t in live:
        for c in t["session_clips"]:
            if c["notes"] and c["length"] > 0:
                rows.setdefault(c["slot"], []).append((t, c))
    result = []
    for slot in sorted(rows):
        clips = rows[slot]
        length = max(c["length"] for _, c in clips)
        names = [c["name"] for _, c in clips]
        stype = next((st for st in (section_type_for(n, profile) for n in names) if st), None) or loud
        quoted = ", ".join(f"'{n}'" for n in names)
        sec = _Section(f"scene {slot + 1}", stype, 0.0, length, bpb,
                       f"scene {slot + 1} (clip{'s' if len(names) > 1 else ''} {quoted})")
        events = []
        for t, c in clips:
            role_of = _note_roles(t, roles)
            reps = int(math.ceil(length / c["length"]))
            for k in range(reps):
                for p, s, d, v in c["notes"]:
                    at = s + k * c["length"]
                    if s < c["length"] and at < length:
                        events.append((t, role_of(p), p, at, d, v))
        result.append((sec, events))
    return result, "session"


def _bar_steps(sec, events):
    """{bar number: {role: set of 16th steps}} for the section's bars."""
    bars: dict[int, dict[str, set]] = {}
    for b in range(sec.bars):
        bars[sec.first_bar + b] = {}
    for _, role, _, at, _, _ in events:
        if role is None:
            continue
        pos = at / STEP
        step = int(round(pos))
        if abs(pos - step) * STEP > GRID_TOL:
            continue
        bar = int(at // sec.bpb) + 1
        within = step % int(round(sec.bpb / STEP))
        bars.setdefault(bar, {}).setdefault(role, set()).add(within)
    return bars


def _result(check, status, detail):
    return {"check": check, "status": status, "detail": detail}


# ── Checks ─────────────────────────────────────────────────────────────────────

def check_tempo(view, profile):
    t, lo, hi, d = view["tempo"], profile["tempo"]["min"], profile["tempo"]["max"], profile["tempo"]["default"]
    if lo <= t <= hi:
        return _result("tempo", "pass", f"{t:g} BPM is within {lo}-{hi}")
    return _result("tempo", "fail", f"{t:g} BPM is outside {profile['name']}'s {lo}-{hi}; set_tempo({d})")


def check_swing(view, profile, roles):
    sw = profile["swing"]
    swung, straight = set(sw.get("swung_parts") or []), set(sw.get("straight_parts") or [])
    pool = {g["name"]: g for g in view["grooves"]}
    amount = view["groove_amount"]
    rng = sw.get("global_amount")
    first_groove = (sw.get("grooves") or [None])[0]
    fails, warns, oks = [], [], []
    saw_swung = False

    def swinging(name):
        g = pool.get(name)
        return bool(g) and (g.get("timing", 0) > 0 or g.get("random", 0) > 0 or g.get("velocity", 0) > 0)

    for t in view["tracks"]:
        if t["mute"]:
            continue
        role_of = _note_roles(t, roles)
        for c in t["session_clips"]:
            present = {role_of(p) for p, *_ in c["notes"]} - {None}
            want_swing, want_straight = present & swung, present & straight
            if not (want_swing or want_straight):
                continue
            where = f"'{t['name']}' clip '{c['name']}' (track {t['index']} slot {c['slot']})"
            has = swinging(c["groove"])
            saw_swung |= bool(want_swing)
            if want_swing and want_straight and has:
                warns.append(f"{where} mixes swung ({', '.join(sorted(want_swing))}) and straight "
                             f"({', '.join(sorted(want_straight))}) parts under one groove; split them into "
                             "separate clips or tracks")
                continue
            if want_swing:
                if not has:
                    fails.append(f"{where} ({', '.join(sorted(want_swing))}) plays straight: "
                                 f"load_groove(name=\"{first_groove}\") and assign_groove to it")
                elif amount > 0:
                    oks.append(f"{', '.join(sorted(want_swing))} swung ('{c['groove']}')")
            elif has:
                msg = (f"{where} ({', '.join(sorted(want_straight))}) has groove '{c['groove']}'; "
                       f"clear_clip_groove(track_index={t['index']}, clip_index={c['slot']})")
                if amount > 0:
                    fails.append(msg)
                else:
                    warns.append(msg + " (silent while the global amount is 0%)")
            else:
                oks.append(f"{', '.join(sorted(want_straight))} straight")
    if saw_swung and amount <= 0:
        fails.append("global groove amount is 0% (a new Set's default), so nothing swings: "
                     f"set_groove_amount({rng['default'] if rng else 0.5})")
    elif saw_swung and rng and not rng["min"] <= amount <= rng["max"]:
        warns.append(f"global groove amount {amount:.2f} is outside {rng['min']}-{rng['max']}; "
                     f"set_groove_amount({rng['default']})")
    if not (fails or warns or oks):
        return _result("swing", "skip", "no Session clips with swung or straight parts found "
                                        "(name tracks by role, e.g. Kick, Hats)")
    if fails:
        items = fails + warns
        return _result("swing", "fail", "; ".join(items[:4]) + (f" (+{len(items) - 4} more)" if len(items) > 4 else ""))
    if warns:
        return _result("swing", "warn", "; ".join(warns[:4]))
    return _result("swing", "pass", "; ".join(sorted(set(oks))))


_RULE_TARGET = {
    "kick_four_on_floor": (("kick",), {0, 4, 8, 12}, "kick is four-on-the-floor", "kick is not on every beat"),
    "backbeat": (("snare", "clap"), {4, 12}, "snare/clap on 2 and 4", "no snare/clap on both 2 and 4"),
    "offbeat_open_hat": (("open_hat",), {2, 6, 10, 14}, "open hat on the off-beats",
                         "no open hat on every off-beat"),
}


def _template_bars(profile, stype):
    out = []
    for var in (profile["drums"]["patterns"].get(stype) or []):
        steps = var.get("kick")
        if not steps:
            continue
        hits, n = parse_steps(steps, 100, 127, 60)
        for b in range(n // 16):
            out.append({i - b * 16 for i, _ in hits if b * 16 <= i < (b + 1) * 16})
    return out


def check_rules(view, profile, roles, sections):
    results = []
    for rule in profile.get("rules") or []:
        name = f"rule:{rule['id']}"
        targets = [(sec, ev) for sec, ev in sections if sec.type in rule["sections"]]
        if not targets:
            results.append(_result(name, "skip", f"no {'/'.join(rule['sections'])} section found"))
            continue
        bad, checked = [], 0
        for sec, events in targets:
            bars = _bar_steps(sec, events)
            if rule["check"] == "kick_matches_template":
                tpls = _template_bars(profile, sec.type)
                miss = [b for b, r in bars.items() if r.get("kick")
                        and not any(len(r["kick"] & t) / max(1, len(r["kick"] | t)) >= 0.75 for t in tpls)]
                checked += sum(1 for r in bars.values() if r.get("kick"))
                if miss:
                    bad.append(f"{sec.label()} bars {_ranges(miss)}: kick matches none of the "
                               f"{sec.type} templates")
                continue
            roles_needed, steps, yes, no = _RULE_TARGET[rule["check"]]
            hit = {b: steps <= set().union(*(r.get(x, set()) for x in roles_needed)) for b, r in bars.items()}
            checked += len(hit)
            wrong = [b for b, ok in hit.items() if ok != rule["expect"]]
            if wrong:
                bad.append(f"{sec.label()} bars {_ranges(wrong)}: {yes if not rule['expect'] else no}")
        if bad:
            results.append(_result(name, rule.get("severity", "fail"),
                                   "; ".join(bad[:3]) + f"; {rule['message']}"))
        elif checked:
            results.append(_result(name, "pass", f"{checked} bar(s) in {', '.join(sorted({s.type for s, _ in targets}))}"))
        else:
            results.append(_result(name, "skip", "no bars to check"))
    return results


def _infer_key(pitches, profile):
    hm = profile["harmony"]
    listed = []
    for k in hm.get("keys") or []:
        try:
            listed.append(parse_key(k))
        except ValueError:
            pass
    candidates = listed + [(t, m) for m in hm["modes"] for t in range(12) if (t, m) not in listed]
    best = None
    for rank, (tonic, mode) in enumerate(candidates):
        pcs = scale_pcs(tonic, mode)
        fit = sum(1 for p in pitches if p % 12 in pcs) / max(1, len(pitches))
        score = (fit, (tonic, mode) in listed, -rank)
        if best is None or score > best[0]:
            best = (score, tonic, mode)
    return best[1], best[2], best[0][0]


def check_harmony(view, profile, roles, sections, key=None):
    vocab = list(profile["harmony"]["chord_vocabulary"])
    chords, pitched = [], []
    for sec, events in sections:
        groups: dict[tuple, list] = {}
        for t, role, p, at, d, v in events:
            if role in HARMONIC_ROLES or role == "bass":
                pitched.append(p)
            if role in HARMONIC_ROLES:
                groups.setdefault((t["index"], round(at * 8) / 8), []).append(p)
        for (ti, at), ps in sorted(groups.items(), key=lambda kv: kv[0][1]):
            if len({p % 12 for p in ps}) >= 3:
                where = (f"bar {int(at // sec.bpb) + 1}" if sec.source == "arrangement"
                         else f"{sec.source} bar {int(at // sec.bpb) + 1}")
                chords.append((where, ps))
    if not chords:
        return [_result("chords", "skip", "no chords found (name the chord track Chords, Keys, Pad, Organ "
                                          "or Stabs)")]
    if key:
        tonic, mode = parse_key(key)
        fit = sum(1 for p in pitched if p % 12 in scale_pcs(tonic, mode)) / max(1, len(pitched))
        how = "given"
    else:
        tonic, mode, fit = _infer_key(pitched, profile)
        how = "inferred"
    key_name = f"{NOTE_NAMES[tonic]} {mode}"
    out = []
    outside = sorted({NOTE_NAMES[p % 12] for p in pitched if p % 12 not in scale_pcs(tonic, mode)})
    if mode not in profile["harmony"]["modes"]:
        out.append(_result("key", "warn", f"{key_name} ({how}) is not one of {', '.join(profile['harmony']['modes'])}"))
    elif fit >= 0.95:
        out.append(_result("key", "pass", f"chords and bass fit {key_name} ({how}, {fit:.0%} of notes)"))
    else:
        out.append(_result("key", "warn" if fit >= 0.8 else "fail",
                           f"{fit:.0%} of chord/bass notes fit {key_name} ({how}); outside: {', '.join(outside)}"))
    misses = []
    for where, ps in chords:
        found = identify_chord(ps, vocab)
        if found is None:
            misses.append(f"{where}: unrecognised chord {'-'.join(NOTE_NAMES[p % 12] for p in sorted(ps))}")
        elif found[1] not in vocab:
            misses.append(f"{where}: {chord_symbol(*found)} ({found[1]})")
    if not misses:
        out.append(_result("chord_vocabulary", "pass", f"{len(chords)} chord(s), all in the vocabulary"))
    else:
        share = len(misses) / len(chords)
        out.append(_result("chord_vocabulary", "fail" if share > 0.25 else "warn",
                           f"{len(misses)} of {len(chords)} chords outside {', '.join(vocab)}: "
                           + "; ".join(misses[:4])))
    return out


def check_sections(view, profile, sections, mode):
    plan = profile["arrangement"]["sections"]
    if mode != "arrangement":
        return _result("sections", "warn", "no locators with Arrangement clips; build the arrangement and "
                                           "set a locator per section (" + ", ".join(s["name"] for s in plan) + ")")
    typical: dict[str, list[int]] = {}
    for s in plan:
        typical.setdefault(s["type"], []).append(s["bars"])
    found = [sec for sec, _ in sections]
    issues = []
    unknown = [s.name for s in found if s.type is None]
    if unknown:
        issues.append(f"locator(s) {', '.join(repr(u) for u in unknown)} match no section of the profile")
    missing = [t for t in typical if t not in {s.type for s in found}]
    if missing:
        issues.append(f"missing section type(s): {', '.join(missing)}")
    for s in found:
        if s.type in typical:
            want = sum(typical[s.type]) / len(typical[s.type])
            if s.bars < 0.5 * want or s.bars > 1.5 * want:
                issues.append(f"{s.name} is {s.bars} bars (bars {s.first_bar}-{s.first_bar + s.bars - 1}); "
                              f"{profile['name']} {s.type} sections are about {want:g}")
    if issues:
        return _result("sections", "warn", "; ".join(issues))
    return _result("sections", "pass", ", ".join(f"{s.name} {s.bars}" for s in found) + " bars")


def check_loudness(view, profile):
    lv = view.get("levels")
    total = sum(s["bars"] for s in profile["arrangement"]["sections"])
    hint = f"run measure_levels(start_bar=1, bars={total}, by_section=true)"
    if not lv:
        return [_result("loudest_section", "skip", f"not measured; {hint}")]
    out = []
    peak_max = profile["mix"].get("master_peak_max", 0.999)
    mp = (lv.get("master") or {}).get("peak")
    if mp is not None:
        out.append(_result("master_peak", "pass" if mp < peak_max else "warn",
                           f"master peak {mp:.2f} (target < {peak_max})"))
    secs = lv.get("sections") or {}
    means = {n: (b.get("master") or {}).get("mean") for n, b in secs.items()}
    means = {n: m for n, m in means.items() if m is not None}
    if not means:
        out.append(_result("loudest_section", "skip", f"levels were not measured per section; {hint}"))
        return out
    want = profile["mix"]["loudest_section"]
    loudest = max(means, key=means.get)
    ltype = section_type_for(loudest, profile)
    top_of_type = max((m for n, m in means.items() if section_type_for(n, profile) == want), default=None)
    age = view.get("levels_age_sec")
    when = f" (measured {age / 60:.0f} min ago)" if age is not None and age > 120 else ""
    if ltype == want or (top_of_type is not None and top_of_type >= means[loudest] - 0.01):
        out.append(_result("loudest_section", "pass", f"{loudest} is loudest (master mean {means[loudest]:.2f}){when}"))
    elif top_of_type is None:
        out.append(_result("loudest_section", "warn", f"no {want} section among the measured sections{when}"))
    else:
        out.append(_result("loudest_section", "warn",
                           f"{loudest} (mean {means[loudest]:.2f}) is louder than the {want} "
                           f"({top_of_type:.2f}); {profile['name']} expects the {want} loudest{when}"))
    return out


def check(view: dict[str, Any], profile: dict[str, Any], key: Optional[str] = None) -> dict[str, Any]:
    roles = merged_roles(profile)
    sections, mode = _sections_and_events(view, profile, roles)
    checks = [check_tempo(view, profile), check_swing(view, profile, roles)]
    checks += check_rules(view, profile, roles, sections)
    checks += check_harmony(view, profile, roles, sections, key)
    checks.append(check_sections(view, profile, sections, mode))
    checks += check_loudness(view, profile)
    counts = {s: sum(1 for c in checks if c["status"] == s) for s in ("fail", "warn", "pass", "skip")}
    out = {"profile": profile["id"], "read_from": mode,
           "summary": ", ".join(f"{n} {s}" for s, n in counts.items() if n),
           "checks": checks}
    if mode == "session":
        out["note"] = ("no locators with Arrangement clips, so each Session scene row was checked as "
                       "one section; a row whose clip names name no section counts as the "
                       f"{profile['mix']['loudest_section']}")
    return out
