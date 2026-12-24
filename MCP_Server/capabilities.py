"""get_capabilities_snapshot: what this Live can do, read without changing the Set.

Everything comes from read-only commands: session info, one track's clip
slots (their count is the scene count), the groove pool, and browser
listings. Browser content rarely changes while Live runs, so it is cached
per Live process (refresh=True rereads it). Limits come from live_edition.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from . import live_edition

GROOVE_ROOTS = ("packs/Core Library/Grooves", "user_library/Grooves")
_PLUGIN_FOLDER_BUDGET = 40

_cache_lock = threading.Lock()
_browser_cache: dict[str, Any] = {}


def _names(send, path: str) -> list[dict]:
    try:
        out = send("get_browser_items_at_path", {"path": path})
    except Exception:
        return []
    return [] if out.get("error") else out.get("items", [])


def _grooves(send) -> dict[str, Any]:
    """Every .agr under Core Library and User Library > Grooves, by folder."""
    folders: dict[str, list[str]] = {}
    queue = list(GROOVE_ROOTS)
    visited = 0
    while queue and visited < 30:
        path = queue.pop(0)
        visited += 1
        for item in _names(send, path):
            name = item.get("name", "")
            if name.lower().endswith(".agr"):
                rel = path.split("Grooves", 1)[-1].strip("/") or "(top)"
                user = path.startswith("user_library")
                folders.setdefault(("User/" if user else "") + rel, []).append(name[:-4])
            elif item.get("is_folder"):
                queue.append(f"{path}/{name}")
    return folders


def _plugins(send) -> list[str]:
    """Loadable plugin names under the browser's Plug-Ins (VST/VST3/AU folders)."""
    names, queue, visited = [], ["plugins"], 0
    while queue and visited < _PLUGIN_FOLDER_BUDGET:
        path = queue.pop(0)
        visited += 1
        for item in _names(send, path):
            if item.get("is_loadable") and not item.get("is_folder"):
                names.append(item["name"])
            elif item.get("is_folder"):
                queue.append(f"{path}/{item['name']}")
    return sorted(set(names), key=str.lower)


def browser_inventory(send, key: str, refresh: bool = False) -> dict[str, Any]:
    with _cache_lock:
        if not refresh and key in _browser_cache:
            return _browser_cache[key]
    inv = {
        "instruments": [i["name"] for i in _names(send, "instruments")],
        "audio_effects": [i["name"] for i in _names(send, "audio_effects")],
        "midi_effects": [i["name"] for i in _names(send, "midi_effects")],
        "drum_kits": [i["name"][:-4] if i["name"].lower().endswith(".adg") else i["name"]
                      for i in _names(send, "drums")
                      if i.get("is_loadable") and i["name"].lower().endswith(".adg")],
        "sound_categories": [i["name"] for i in _names(send, "sounds") if i.get("is_folder")],
        "grooves": _grooves(send),
        "plugins": _plugins(send),
    }
    with _cache_lock:
        _browser_cache.clear()
        _browser_cache[key] = inv
    return inv


def _capped(names: list[str], max_items: int, hint: str) -> dict[str, Any]:
    out: dict[str, Any] = {"count": len(names), "names": names[:max_items]}
    if len(names) > max_items:
        out["more"] = hint
    return out


def build_snapshot(send: Callable[..., Any], live: dict[str, Any], script: Optional[dict[str, Any]],
                   max_items: int = 12, refresh: bool = False) -> dict[str, Any]:
    max_items = max(1, int(max_items))
    session = send("get_session_info")
    tracks, returns = session.get("track_count", 0), session.get("return_track_count", 0)
    scenes = None
    if tracks:
        try:
            scenes = len(send("get_track_info", {"track_index": 0}).get("clip_slots", []))
        except Exception:
            scenes = None
    try:
        pool = send("get_groove_pool")
    except Exception:
        pool = None

    key = f"{live.get('exe') or 'live'}|{live.get('version')}"
    inv = browser_inventory(send, key, refresh)

    out: dict[str, Any] = {}
    if live.get("error"):
        out["live"] = {"version": None, "edition": None, "note": live["error"]}
    else:
        out["live"] = {"version": live.get("version"), "edition": live.get("edition") or "unknown",
                       "major": live.get("major"), "source": live.get("source")}
    if script:
        out["remote_script"] = {"version": script.get("script_version"),
                                "expected": script.get("expected_version"),
                                "up_to_date": script.get("up_to_date")}
    out["set"] = {"tempo": session.get("tempo"),
                  "signature": f"{session.get('signature_numerator')}/{session.get('signature_denominator')}",
                  "tracks": tracks, "returns": returns, "scenes": scenes,
                  "groove_amount": session.get("groove_amount")}
    out["limits"] = live_edition.limits_report(
        live, {"tracks": tracks, "returns": returns, "scenes": scenes})
    out["instruments"] = _capped(inv["instruments"], max_items * 2, "")
    out["audio_effects"] = _capped(inv["audio_effects"], max_items * 2,
                                   "search_browser(query, category=\"audio_effects\")")
    out["midi_effects"] = _capped(inv["midi_effects"], max_items * 2, "")
    out["sound_categories"] = inv["sound_categories"]
    out["drum_kits"] = _capped(inv["drum_kits"], max_items,
                               "search_browser(\"<word> kit\", category=\"drums\")")
    grooves = inv["grooves"]
    out["grooves"] = {
        "count": sum(len(v) for v in grooves.values()),
        "folders": {k: len(v) for k, v in grooves.items()},
        "in_pool": [g["name"] for g in (pool or {}).get("grooves", [])],
        "more": "search_browser(\"swing 16ths\", category=\"packs/Core Library/Grooves\"); "
                "load with load_groove(name=...)",
    }
    out["plugins"] = _capped(inv["plugins"], max_items, "get_browser_items_at_path(\"plugins\")")
    if not inv["plugins"]:
        out["plugins"]["note"] = "none in the browser's Plug-Ins (none installed, or plug-ins are off)"
    unverified = [k for k, v in out["limits"].items() if v["status"] == "unverified"]
    if unverified:
        out["limits_note"] = (f"{', '.join(unverified)}: unverified for this edition; if Live refuses "
                              "something, the tool error says so")
    return out


def find_grooves(inventory: dict[str, Any], names: list[str]) -> dict[str, bool]:
    """Which of these groove names exist in the browser (case-insensitive)."""
    have = {g.lower() for folder in inventory.get("grooves", {}).values() for g in folder}
    return {n: n.lower().removesuffix(".agr") in have for n in names}


def cached_inventory() -> Optional[dict[str, Any]]:
    with _cache_lock:
        return next(iter(_browser_cache.values()), None)
