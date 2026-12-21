"""JSON front end for the web app (web/).

The browser runs this module in Pyodide (web/worker.js): `Engine().plan_json(request)` takes and returns JSON text.
`game_data()` gathers everything the page shows without running the planner (monsters, abilities, passive lists at
each level, default preferences); tools/build_web.py writes it to web/data/game.json.

Slots travel as [ability id, lock] pairs (lock 0 = none, 1 = yellow, 2 = red), in the game's order.
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .db import DEFAULT_DB, Database, LookupFailed
from .model import Instance, Slot
from .planner import Options, Plan, Planner, PlanningError, Result
from .prefs import DEFAULT_PREFS, load_prefs, make_options, parse_prefs, parse_toml, prefs_of
from .trace import events_text, instance_text

API_VERSION = 1


def slots_json(slots: Sequence[Slot]) -> List[List[int]]:
    return [[s.ability, int(s.lock)] for s in slots]


def _error_text(e: Exception) -> str:
    return str(e.args[0]) if isinstance(e, KeyError) and e.args else str(e)


# ----------------------------------------------------------------------------------------------------------------
# Static game data
# ----------------------------------------------------------------------------------------------------------------
def game_data(db: Database, planner: Optional[Planner] = None, db_path: Path | str = DEFAULT_DB,
              prefs_path: Optional[Path | str] = DEFAULT_PREFS, images: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Everything the web page shows without the planner. `images` maps monster names to picture URLs."""
    planner = planner or Planner(db)
    images = images or {}
    con = sqlite3.connect(Path(db_path))
    con.row_factory = sqlite3.Row
    extra = {r["monster_id"]: r for r in con.execute(
        "SELECT m.*, r.name AS role_name, g.name AS growth FROM monsters m JOIN roles r ON r.role_id = m.role_id "
        "LEFT JOIN growth_types g ON g.growth_id = m.growth_id")}
    skills = defaultdict(list)
    for r in con.execute("SELECT ms.monster_id, ms.learn_level, s.name FROM monster_skills ms "
                         "JOIN skills s ON s.skill_id = ms.skill_id ORDER BY ms.monster_id, ms.learn_level, ms.learn_order"):
        skills[r["monster_id"]].append([r["learn_level"], r["name"]])
    habitats = defaultdict(list)
    for r in con.execute("SELECT mh.monster_id, z.name, mh.weather FROM monster_habitats mh "
                         "JOIN habitat_zones z ON z.zone_id = mh.zone_id ORDER BY mh.monster_id, z.zone_id"):
        habitats[r["monster_id"]].append(r["name"] + (f" ({r['weather']})" if r["weather"] else ""))
    feral = {r["monster_id"]: {"name": r["name"], "description": r["description"], "effect": r["effect"]}
             for r in con.execute("SELECT * FROM monster_feral_links")}
    ab_notes = {r["id"]: r["notes"] for r in con.execute("SELECT id, notes FROM abilities")}
    areas = [r[0] for r in con.execute("SELECT DISTINCT area || ' ' || era || ' AF' FROM locations ORDER BY 1")]
    con.close()

    types: Dict[str, int] = {}
    abilities = []
    for a in sorted(db.abilities.values(), key=lambda a: a.id):
        abilities.append({
            "id": a.id, "name": a.name, "effect": a.effect, "rank": a.rank, "yrank": a.yellow_rank,
            "type": types.setdefault(a.type_group, len(types)), "cmp": db.compare_rank[a.id],
            "infusable": a.infusable, "notes": ab_notes.get(a.id),
        })

    no_travel = Options(home_areas=())
    monsters = []
    for m in sorted(db.monsters.values(), key=lambda m: m.id):
        x = extra[m.id]
        monsters.append({
            "id": m.id, "name": m.name, "ref": x["guide_ref"], "role": m.role, "role_name": x["role_name"],
            "growth": x["growth"], "max_level": m.max_level, "speed": x["speed"],
            "tame": m.tame_rate_pct, "tame_note": x["tame_rate_note"],
            "hp": [x["base_hp_min"], x["base_hp_max"]], "str": [x["base_strength_min"], x["base_strength_max"]],
            "mag": [x["base_magic_min"], x["base_magic_max"]],
            "dlc": m.is_dlc, "unique": m.is_unique, "unique_basis": m.unique_basis,
            "acquisition": x["acquisition_method"], "copies": m.max_copies, "copies_dlc": m.max_copies_with_dlc,
            "copy_note": x["copy_limit_note"], "hold": m.hold_limit(False), "hold_dlc": m.hold_limit(True),
            "rare": m.is_rare, "rift": m.is_rift_beast, "gated": m.is_time_gated, "loss_risk": m.loss_risk,
            "notes": x["notes"], "locations": m.locations.split("; ") if m.locations else [],
            "habitats": habitats.get(m.id, []), "feral": feral.get(m.id), "skills": skills.get(m.id, []),
            # catching effort without travel (the page adds travel and levelling from the preferences)
            "catch": round(Planner.effort(m, no_travel), 2),
            "catch_dlc": round(Planner.effort(m, replace(no_travel, has_valfodr_dlc=True)), 2),
            "passives": [[lv, aid, red] for lv, _order, aid, red in db.passives.get(m.id, [])],
            "windows": [[lv, slots_json(st)] for lv, st in planner.monster_windows(m.id)],
            "image": images.get(m.name),
        })

    defaults = prefs_of(make_options(load_prefs(prefs_path) if prefs_path and Path(prefs_path).exists() else {}))
    return {
        "api": API_VERSION,
        "types": list(types),
        "abilities": abilities,
        "monsters": monsters,
        "areas": areas,
        "default_prefs": defaults,
        "builtin_prefs": prefs_of(Options()),
    }


# ----------------------------------------------------------------------------------------------------------------
# Planner requests
# ----------------------------------------------------------------------------------------------------------------
def _inst_json(db: Database, inst: Instance) -> Dict[str, Any]:
    m = db.monster(inst.monster)
    return {"monster": m.id, "level": inst.level, "tag": inst.tag, "label": instance_text(db, inst)}


def plan_json(db: Database, sim, plan: Plan) -> Dict[str, Any]:
    """A plan with the full state of every monster involved at each step."""
    key = lambda inst: (db.monster(inst.monster).id, inst.level, inst.tag)
    tkey = key(plan.target)
    states = {tkey: plan.trace.start}
    target_state = plan.trace.start
    steps = []
    for st in plan.trace.steps:
        dk, rk = key(st.infusion.donor), key(st.infusion.recipient)
        donor_state = states.pop(dk, None) or sim.start_slots(dk[0], dk[1])
        states[rk] = st.after
        if rk == tkey:
            target_state = st.after
        steps.append({
            "donor": _inst_json(db, st.infusion.donor),
            "recipient": _inst_json(db, st.infusion.recipient),
            "to_target": rk == tkey,
            "donor_state": slots_json(donor_state),
            "payload": slots_json(st.donor_payload),
            "before": slots_json(st.before),
            "after": slots_json(st.after),
            "target": slots_json(target_state),
            "events": events_text(db, st.events),
            "ev": [[k, a, b] for k, a, b in st.events],
        })
    c = plan.cost
    return {
        "cost": {"infusions": c.infusions, "effort": round(c.effort, 1), "junk": c.junk, "unique": c.unique,
                 "levels": c.levels},
        "monsters": [dict(_inst_json(db, inst), role=role, effort=w.effort) for inst, w, role in plan.monsters],
        "steps": steps,
        "final": slots_json(plan.final),
        "warnings": list(plan.warnings),
    }


def result_json(db: Database, sim, res: Result) -> Dict[str, Any]:
    stats = {k: (v if isinstance(v, (int, float, str, bool)) or v is None else str(v)) for k, v in res.stats.items()}
    return {
        "ok": True,
        "target": _inst_json(db, res.target),
        "start": slots_json(res.start),
        "wanted": list(res.wanted),
        "lower_bound": res.lower_bound,
        "optimal": res.optimal,
        "nodes": res.nodes,
        "seconds": res.seconds,
        "note": res.note,
        "stats": stats,
        "plans": [plan_json(db, sim, p) for p in res.plans],
    }


class Engine:
    """One database and planner for the page's lifetime (loading them takes a moment in the browser)."""

    def __init__(self, db_path: Path | str = DEFAULT_DB):
        self.db = Database(db_path)
        self.planner = Planner(self.db)

    def plan(self, req: Dict[str, Any]) -> Dict[str, Any]:
        """req = {"target": monster id or name, "level": int (default max), "wanted": [ability ids or names],
        "prefs": {preference key: value} (preferences.toml keys; missing keys take the built-in defaults),
        "exact": bool, "start": [[ability id or name, lock], ...] (optional: the target's current list, top to
        bottom as the game shows it, for a target that was infused before)}"""
        try:
            prefs = parse_prefs(req.get("prefs") or {}, "preferences")
            opts = make_options(prefs, exact=bool(req.get("exact")) or None)
            m = self.db.monster(req["target"])
            level = m.max_level if req.get("level") is None else int(req["level"])
            start = None
            if req.get("start") is not None:
                rows = req["start"]
                if not isinstance(rows, list) or not all(isinstance(r, list) and len(r) == 2 for r in rows):
                    raise ValueError("start: expected a list of [ability, lock] pairs")
                if 1 <= level <= m.max_level:  # (the planner reports a bad level)
                    start = self.planner.sim.listed_slots(m.id, level, rows)
            res = self.planner.plan(m.id, level, req.get("wanted") or [], opts, start_slots=start)
        except (PlanningError, LookupFailed, ValueError, TypeError) as e:
            return {"ok": False, "error": _error_text(e)}
        return result_json(self.db, self.planner.sim, res)

    def plan_json(self, text: str) -> str:
        try:
            req = json.loads(text)
        except json.JSONDecodeError as e:
            return json.dumps({"ok": False, "error": f"bad request: {e}"})
        return json.dumps(self.plan(req))

    @staticmethod
    def check_prefs_json(text: str) -> str:
        """Validate the text of a preferences file: {"ok": true, "prefs": {key: value}} or {"ok": false, "error"}."""
        try:
            opts = make_options(parse_toml(text))
        except (PlanningError, TypeError) as e:
            return json.dumps({"ok": False, "error": str(e)})
        return json.dumps({"ok": True, "prefs": prefs_of(opts)})
