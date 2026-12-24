"""Which Live is running (version, edition) and what its limits are known to be.

Live's API reports neither the edition nor (in Remote Script 1.11.2) the
version, so both are read from the running Live process:
* Windows: the executable, e.g. "C:\\ProgramData\\Ableton\\Live 12 Intro\\Program\\
  Ableton Live 12 Intro.exe", whose file version is the Live version (12.4.16);
  the window title ("<Set> - Ableton Live 12 Intro") is the fallback.
* macOS: the app bundle in the process list ("Ableton Live 12 Intro.app") and
  its Info.plist (untested here: development is on Windows).

Limits are never guessed. Each one is reported with where it came from:
* "verified": a selftest probe, or a check recorded in this repo (KNOWN_LIMITS,
  with the Live version and date it was verified on);
* "observed": Live refused a track at runtime and the server recorded how
  many there were at that moment;
* "unverified": nothing known.
Probes and runtime refusals are stored in ~/.ableton-mcp/edition_limits.json
(ABLETON_MCP_STATE_DIR overrides the folder), keyed by "<edition> <major>".
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

EDITIONS = ("Intro", "Lite", "Standard", "Suite", "Trial", "Beta")
_NAME = re.compile(r"Ableton Live (?P<major>\d+)(?: (?P<edition>[A-Za-z]+))?", re.I)

# Checked in this repo against a real Live, with the version and date.
KNOWN_LIMITS: dict[str, dict[str, dict[str, Any]]] = {
    "Intro 12": {
        "tracks": {"limit": 16, "source": "verified on Live 12 Intro 12.4.16 (2026-12-24): "
                                          "Live refused the 17th audio/MIDI track"},
        "returns": {"limit": 2, "source": "verified on Live 12 Intro 12.4.16 (2026-12-24): "
                                           "Live refused the 3rd return track"},
    },
}
LIMIT_KINDS = ("tracks", "returns", "scenes", "devices")


def parse_live_name(text: str) -> dict[str, Any]:
    """{"major": 12, "edition": "Intro"} from an exe/app/window name such as
    "Ableton Live 12 Intro.exe" or "Set* - Ableton Live 12 Suite". Edition is
    None when the name has none (e.g. a full version installed as plain
    "Ableton Live 12")."""
    m = _NAME.search(text or "")
    if not m:
        return {"major": None, "edition": None}
    edition = m.group("edition")
    if edition:
        edition = next((e for e in EDITIONS if e.lower() == edition.lower()), edition.capitalize())
    return {"major": int(m.group("major")), "edition": edition}


def edition_key(info: dict[str, Any]) -> Optional[str]:
    if not info.get("edition") or not info.get("major"):
        return None
    return f"{info['edition']} {info['major']}"


# ── Process detection ──────────────────────────────────────────────────────────

def _file_version_windows(path: str) -> Optional[str]:
    import ctypes
    from ctypes import wintypes

    version = ctypes.WinDLL("version")
    size = version.GetFileVersionInfoSizeW(path, None)
    if not size:
        return None
    buf = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(path, 0, size, buf):
        return None
    version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR,
                                       ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]

    def query(block):
        ptr, length = ctypes.c_void_p(), wintypes.UINT()
        if not version.VerQueryValueW(buf, block, ctypes.byref(ptr), ctypes.byref(length)) or not length.value:
            return None, 0
        return ptr, length.value

    # Live's fixed version block says 1.0.0; the FileVersion string is the
    # real one ("12.4.16"), so read the string table.
    ptr, length = query("\\VarFileInfo\\Translation")
    pairs = []
    if ptr:
        words = ctypes.cast(ptr, ctypes.POINTER(wintypes.WORD * (length // 2))).contents
        pairs = [(words[i], words[i + 1]) for i in range(0, len(words) - 1, 2)]
    for lang, cp in pairs + [(0x0409, 0x04B0), (0x0409, 0x04E4)]:
        ptr, length = query(f"\\StringFileInfo\\{lang:04x}{cp:04x}\\FileVersion")
        if ptr:
            text = ctypes.wstring_at(ptr, length).strip("\x00 ")
            m = re.match(r"\d+(?:\.\d+)*", text)
            if m:
                return m.group(0)
    return None


def _detect_windows() -> dict[str, Any]:
    from .save_set import SaveError, _exe, find_live_window

    try:
        _, pid, title = find_live_window()
    except SaveError as e:
        return {"error": str(e)}
    exe = _exe(pid)
    info = parse_live_name(os.path.basename(exe)) if exe else {"major": None, "edition": None}
    source = f"Live process ({os.path.basename(exe)})" if exe else "Live window title"
    if not info.get("major"):
        info = parse_live_name(title)
        source = "Live window title"
    out = dict(info, exe=exe or None, window_title=title, source=source)
    try:
        out["version"] = _file_version_windows(exe) if exe else None
    except Exception:
        out["version"] = None
    return out


def _detect_macos() -> dict[str, Any]:
    """Untested: development is on Windows."""
    import plistlib

    try:
        ps = subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True, timeout=3).stdout
    except Exception as e:
        return {"error": f"could not list processes: {e}"}
    apps = sorted({m.group(0) for m in re.finditer(r"/.*?/Ableton Live [^/]*\.app", ps)})
    if not apps:
        return {"error": "Ableton Live is not running"}
    app = apps[0]
    out = dict(parse_live_name(os.path.basename(app)), exe=app, source=f"Live process ({os.path.basename(app)})")
    try:
        with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
            plist = plistlib.load(f)
        version = str(plist.get("CFBundleShortVersionString") or "")
        out["version"] = re.match(r"[\d.]*", version).group(0) or None
    except Exception:
        out["version"] = None
    return out


def detect_live() -> dict[str, Any]:
    """Version and edition of the running Live, from its process. Returns
    {"major", "edition", "version", "source", ...} or {"error": ...}."""
    try:
        if sys.platform == "win32":
            return _detect_windows()
        if sys.platform == "darwin":
            return _detect_macos()
        return {"error": f"edition detection is not supported on {sys.platform}"}
    except Exception as e:
        return {"error": f"could not detect Live: {e}"}


# ── Recorded limits (probes and runtime refusals) ──────────────────────────────

def _state_file() -> Path:
    base = os.environ.get("ABLETON_MCP_STATE_DIR", "") or (Path.home() / ".ableton-mcp")
    return Path(base) / "edition_limits.json"


def load_recorded() -> dict[str, Any]:
    try:
        with open(_state_file(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def record_limit(key: str, kind: str, limit: Optional[int], how: str, version: Optional[str],
                 note: str = "") -> None:
    """Store what a probe or a refusal showed. limit=None records that no
    limit was hit up to the count in note (a probe on an unlimited edition)."""
    if kind not in LIMIT_KINDS:
        raise ValueError(f"unknown limit kind {kind!r}")
    data = load_recorded()
    data.setdefault(key, {})[kind] = {
        "limit": limit, "how": how, "live_version": version,
        "date": time.strftime("%Y-%m-%d"), "note": note,
    }
    path = _state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def record_refusal(kind: str, count: int, live: Optional[dict[str, Any]] = None) -> None:
    """Live refused to add one more track of `kind` while `count` existed."""
    live = live if live is not None else detect_live()
    key = edition_key(live)
    if key is None:
        return
    prev = load_recorded().get(key, {}).get(kind)
    if prev and prev.get("how") == "probe":
        return  # a deliberate probe outranks a runtime observation
    record_limit(key, kind, count, "refusal", live.get("version"),
                 f"Live refused a new {kind[:-1]} with {count} in the Set")


def limits_report(live: dict[str, Any], counts: dict[str, Optional[int]]) -> dict[str, Any]:
    """Per kind: limit, used, free, status (verified / observed / unverified)
    and where the figure came from."""
    key = edition_key(live)
    recorded = load_recorded().get(key, {}) if key else {}
    known = KNOWN_LIMITS.get(key, {}) if key else {}
    out = {}
    for kind in LIMIT_KINDS:
        used = counts.get(kind)
        entry: dict[str, Any] = {"used": used} if used is not None else {}
        rec, fact = recorded.get(kind), known.get(kind)
        if rec and rec.get("how") == "probe":
            entry.update(limit=rec["limit"], status="verified",
                         source=f"selftest probe on {rec.get('live_version') or 'Live'} ({rec['date']})"
                                + (f": {rec['note']}" if rec.get("note") else ""))
        elif fact:
            entry.update(limit=fact["limit"], status="verified", source=fact["source"])
        elif rec:
            entry.update(limit=rec["limit"], status="observed",
                         source=f"Live refused one more on {rec['date']} "
                                f"({rec.get('live_version') or 'version unknown'})")
        else:
            entry.update(limit=None, status="unverified",
                         source="no probe or refusal recorded for this edition"
                         if key else "edition unknown")
        if entry.get("limit") is not None and used is not None:
            entry["free"] = max(0, entry["limit"] - used)
        out[kind] = entry
    return out
