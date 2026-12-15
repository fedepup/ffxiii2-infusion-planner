"""User preferences: which monsters are worth the trouble, and how long to search.

The command line reads preferences.toml at the project root (or the file given with --prefs); flags override it, and
the file overrides the built-in defaults of Options. Every key is optional:

    objective = "effort"        # or "infusions"
    max_level = 60              # 0 = no limit
    min_tame_rate = 10          # %, 0 = no limit
    avoid_time_gated = true
    allow = ["Fencer"]          # exempt from the three filters above
    exclude = ["Nekton"]        # never used
    carriers = ["Chocobo", "Goblin"]   # easy empty monsters, offered as workbenches
    home_areas = ["Archylte Steppe ??? AF"]   # monsters elsewhere cost travel_cost more effort
    travel_cost = 5
    allow_unique = false
    allow_dlc = false
    valfodr_dlc = false
    alternatives = 3
    time_limit = 30
    max_infusions = 24
"""
from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, Dict, Optional

from .planner import Options, PlanningError

DEFAULT_PREFS = Path(__file__).resolve().parent.parent / "preferences.toml"

# preference key -> (Options field, expected type(s), converter)
_KEYS = {
    "objective": ("objective", str, str),
    "max_level": ("max_donor_level", int, lambda v: v or None),
    "min_tame_rate": ("min_tame_rate", (int, float), lambda v: float(v) or None),
    "avoid_time_gated": ("avoid_time_gated", bool, bool),
    "allow": ("allow", list, lambda v: [str(x) for x in v]),
    "exclude": ("exclude", list, lambda v: [str(x) for x in v]),
    "carriers": ("carriers", list, lambda v: [str(x) for x in v]),
    "home_areas": ("home_areas", list, lambda v: [str(x) for x in v]),
    "travel_cost": ("travel_cost", (int, float), float),
    "allow_unique": ("allow_unique", bool, bool),
    "allow_dlc": ("allow_dlc", bool, bool),
    "valfodr_dlc": ("has_valfodr_dlc", bool, bool),
    "alternatives": ("alternatives", int, int),
    "slack": ("slack", int, int),
    "effort_slack": ("effort_slack", (int, float), float),
    "time_limit": ("time_limit", (int, float), float),
    "max_infusions": ("max_infusions", int, int),
    "focus": ("focus", bool, bool),
}


def load_prefs(path: Optional[Path | str] = None) -> Dict[str, Any]:
    """Options keyword arguments from a preferences file. No path: preferences.toml at the project root, if any (a
    missing default file means no preferences; a missing explicit one is an error)."""
    p = Path(path) if path else DEFAULT_PREFS
    if not p.exists():
        if path:
            raise FileNotFoundError(f"preferences file not found: {p}")
        return {}
    return parse_toml(p.read_text(encoding="utf-8"), str(p))


def parse_toml(text: str, source: str = "preferences") -> Dict[str, Any]:
    """Options keyword arguments from the text of a preferences file."""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise PlanningError(f"{source}: {e}") from None
    return parse_prefs(raw, source)


def parse_prefs(raw: Dict[str, Any], source: str = "preferences") -> Dict[str, Any]:
    """Options keyword arguments from preference keys and values (a parsed file, or the web app's form)."""
    out: Dict[str, Any] = {}
    for key, value in raw.items():
        if key not in _KEYS:
            raise PlanningError(f"{source}: unknown preference {key!r} (known: {', '.join(_KEYS)})")
        field, types, conv = _KEYS[key]
        if not isinstance(value, types) or (types is int and isinstance(value, bool)):
            raise PlanningError(f"{source}: {key} = {value!r} has the wrong type")
        out[field] = conv(value)
    return out


def prefs_of(opts: Options) -> Dict[str, Any]:
    """The preference keys and values that give `opts` (None limits written as 0, as in the file)."""
    out: Dict[str, Any] = {}
    for key, (field, _types, _conv) in _KEYS.items():
        v = getattr(opts, field)
        if key in ("max_level", "min_tame_rate") and v is None:
            v = 0
        out[key] = list(v) if isinstance(v, (list, tuple)) else v
    return out


def make_options(prefs: Dict[str, Any], **overrides) -> Options:
    """Options from preferences, then overrides (None = not given). `allow`, `exclude` and `carriers` overrides add
    to the preferences' lists instead of replacing them."""
    kw = dict(prefs)
    for k, v in overrides.items():
        if v is None:
            continue
        if k in ("allow", "exclude", "carriers"):
            kw[k] = list(kw.get(k, [])) + list(v)
        else:
            kw[k] = v
    return Options(**kw)
