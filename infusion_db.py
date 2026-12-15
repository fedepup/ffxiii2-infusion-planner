"""Query helpers for data/infusion.db (build it first with `python build_db.py`).

    from infusion_db import connect, monsters_with_ability, passives_at_level, sources_with_context

    con = connect()
    monsters_with_ability(con, "HP +30%")                 # who has it, from which level, where, loss risk
    passives_at_level(con, "Forked Cat", 54)              # what Forked Cat holds at Lv. 54
    sources_with_context(con, "Role Resonance")           # each source monster + what else it holds at that moment

A monster can be given as an id or a name (names are unique: the two Lightnings are 'COM Lightning' and 'RAV Lightning').
"""
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "data" / "infusion.db"


def connect(path=DB_PATH):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def find_monster(con, monster):
    """Return (monster_id, max_level, name) for an id or a name (case-insensitive)."""
    if isinstance(monster, int):
        rows = con.execute("SELECT monster_id, max_level, name FROM monsters WHERE monster_id = ?", (monster,)).fetchall()
    else:
        rows = con.execute("SELECT monster_id, max_level, name FROM monsters WHERE name = ? COLLATE NOCASE", (monster,)).fetchall()
    if len(rows) != 1:
        raise LookupError(f"{monster!r}: {len(rows)} matches")
    return tuple(rows[0])


def ability_id(con, name):
    row = con.execute("SELECT id FROM abilities WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise LookupError(f"unknown ability {name!r}")
    return row[0]


def monsters_with_ability(con, ability_name):
    """Every monster that learns `ability_name`, lowest learn level first.

    Keys: monster, role, learn_level (0 = default), is_red_locked, max_level, tame_rate_pct,
    is_rare_monster, is_rift_beast, is_time_gated, loss_risk, locations.
    """
    aid = ability_id(con, ability_name)
    rows = con.execute(
        "SELECT monster_id, monster, role, learn_level, is_red_locked, max_level, tame_rate_pct, "
        "is_rare_monster, is_rift_beast, is_time_gated, loss_risk, locations FROM v_ability_sources "
        "WHERE ability_id = ? ORDER BY learn_level, monster",
        (aid,),
    ).fetchall()
    return [dict(r) for r in rows]


def passives_at_level(con, monster, level=None):
    """Passive abilities the monster actually holds at `level` (default: its max level).

    A later ability of the same type replaces the earlier one (HP +10% -> +16% -> +25% -> +30%): in the data, the
    same-type passives of every monster are learned in strictly increasing rank, and no monster ever needs more
    than 7 slots, so the 10-slot limit never matters for natural leveling.
    Ordered like the in-game list: red locks first, then by rank (highest first), newest first among equals.
    """
    mid, max_level, _ = find_monster(con, monster)
    level = max_level if level is None else level
    rows = con.execute(
        "SELECT ability, type_group, rank_normal, learn_level, learn_order, is_red_locked "
        "FROM v_monster_passives WHERE monster_id = ? AND learn_level <= ? ORDER BY learn_level, learn_order",
        (mid, level),
    ).fetchall()
    held = {}
    for r in rows:
        held[r["type_group"]] = dict(r)
    return sorted(
        held.values(),
        key=lambda p: (-p["is_red_locked"], -(p["rank_normal"] or 0), -p["learn_level"], -p["learn_order"]),
    )


def sources_with_context(con, ability_name):
    """For every monster that learns `ability_name`: the passives it holds at the level it learns it.

    Returns a list of dicts: the monsters_with_ability() fields plus `companions` (the other held passives).
    """
    out = []
    for src in monsters_with_ability(con, ability_name):
        held = passives_at_level(con, src["monster_id"], src["learn_level"])
        src["companions"] = [p for p in held if p["ability"] != ability_name]
        out.append(src)
    return out


def donor_passives(con, monster, level=None):
    """What a monster would hand over when infused: its held passives minus the red-locked ones."""
    return [p for p in passives_at_level(con, monster, level) if not p["is_red_locked"]]


def loss_risk(con, monster):
    """The 'loss risk' text of a monster (see v_monster_flags)."""
    mid, _, _ = find_monster(con, monster)
    return con.execute("SELECT loss_risk FROM v_monster_flags WHERE monster_id = ?", (mid,)).fetchone()[0]
