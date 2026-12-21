"""Command line front end.

    python -m ffxiii_infusion plan "Chichu" --level 70 --want "HP +30%" "Strength +35%" "Resist Physical +36%" ...
    python -m ffxiii_infusion plan "Chichu" --want-file wanted.txt --keep-natives --alternatives 5 -v
    python -m ffxiii_infusion plan "Chichu" --want-file wanted.txt --objective infusions --no-filters
    python -m ffxiii_infusion plan "Chichu" --want-file wanted.txt --max-level 45 --exclude Fencer --allow Xolotl
    python -m ffxiii_infusion plan "Chichu" --level 40 --start-file now.txt --want-file wanted.txt   (already infused)
    python -m ffxiii_infusion trace "Chichu" --level 70 steps.txt        (lines like "Lv. 19 Mud Frog <-- Lv. 24 Tonberry")
    python -m ffxiii_infusion monster "Forked Cat" --level 54
    python -m ffxiii_infusion sources "Role Resonance"

Ability and monster names ignore case and punctuation ("hp +30%", "Auto Haste").
`plan` reads preferences.toml at the project root (filters, allowed and excluded monsters, search time); its flags
override the file. A starting list (--start, --start-file) is the target's list as the game shows it, top to bottom,
for a target that was infused before: "Magic +35% (YL)" is yellow-locked, "HP +30% (8)" or "HP +30%" is not; the red
locks of its level are added when missing.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from .db import Database, LookupFailed
from .model import Infusion, Instance, Lock
from .planner import Planner, PlanningError
from .prefs import load_prefs, make_options
from .report import recruit_summary, result_text
from .rules import ListError, Simulator
from .trace import SequenceError, format_trace, list_text, party_conflicts, trace_sequence

STEP = re.compile(r"^\s*(?:\d+\)\s*)?Lv\.?\s*(\d+)\s+(.+?)\s*<--\s*Lv\.?\s*(\d+)\s+(.+?)\s*$")
MARK = re.compile(r"\s*\((YL|RL|\d+)\)\s*$", re.IGNORECASE)  # the guide's and the planner's "HP +30% (8)" notation
LOCKS = {"YL": Lock.YELLOW, "RL": Lock.RED}


def _lines(path: str) -> List[str]:
    """The lines of a list file, without numbering ("01) "), blank lines and # comments."""
    out = []
    for l in Path(path).read_text(encoding="utf-8").splitlines():
        l = re.sub(r"^\s*\d+\)\s*", "", l).strip()
        if l and not l.startswith("#"):
            out.append(l)
    return out


def _read_list(path: str) -> List[str]:
    return [MARK.sub("", l) for l in _lines(path)]


def _start_rows(items: List[str]) -> List[Tuple[str, Lock]]:
    """("Magic +35%", YELLOW) from "Magic +35% (YL)"; no mark or a rank means unlocked."""
    rows = []
    for l in items:
        l = re.sub(r"^\s*\d+\)\s*", "", l).strip()
        mark = MARK.search(l)
        rows.append((MARK.sub("", l), LOCKS.get(mark.group(1).upper(), Lock.NONE) if mark else Lock.NONE))
    return rows


def _start(sim: Simulator, monster_id: int, level: int, a) -> Optional[tuple]:
    """The custom starting list of --start / --start-file, or None for the monster's own list at its level."""
    if a.start is None and not a.start_file:
        return None
    items = list(a.start or []) + (_lines(a.start_file) if a.start_file else [])
    return sim.listed_slots(monster_id, level, _start_rows(items))


def cmd_plan(db: Database, a) -> int:
    wanted = list(a.want or [])
    if a.want_file:
        wanted += _read_list(a.want_file)
    sim = Simulator(db)
    m = db.monster(a.target)
    level = a.level or m.max_level
    start = _start(sim, m.id, level, a)
    if a.keep_natives:
        held = start if start is not None else sim.start_slots(m.id, level)
        wanted += [db.abilities[s.ability].name for s in held if s.lock != Lock.RED]
    if not wanted:
        print("nothing wanted: use --want and/or --want-file", file=sys.stderr)
        return 2
    prefs = {} if a.no_prefs else load_prefs(a.prefs)
    on = lambda flag: True if flag else None  # a store_true flag only ever switches something on
    off = lambda flag: False if flag else None
    opts = make_options(
        prefs, exact=on(a.exact), objective=a.objective, allow_unique=on(a.allow_unique), allow_dlc=on(a.allow_dlc),
        has_valfodr_dlc=on(a.valfodr_dlc), exclude=a.exclude, allow=a.allow, carriers=a.carriers,
        home_areas=a.home_area, travel_cost=a.travel_cost,
        max_donor_level=None if a.max_level is None else (a.max_level or 0),
        min_tame_rate=None if a.min_tame is None else (a.min_tame or 0.0),
        avoid_time_gated=off(a.allow_gated), max_infusions=a.max_infusions, alternatives=a.alternatives,
        slack=a.slack, time_limit=a.time_limit, workbench_depth=a.workbench_depth, focus=off(a.wide))
    # 0 means "no limit" for the two numeric filters (Options uses None for that)
    if opts.max_donor_level == 0:
        opts.max_donor_level = None
    if opts.min_tame_rate == 0:
        opts.min_tame_rate = None
    if a.no_filters:
        opts.max_donor_level = opts.min_tame_rate = None
        opts.avoid_time_gated = False
    res = Planner(db, sim).plan(m.id, level, wanted, opts, start_slots=start)
    print(result_text(db, res, verbose=a.verbose))
    if len(res.plans) > 1:
        print("\nMonsters consumed by each plan:")
        print(recruit_summary(db, res.plans))
    return 0 if res.plans else 1


def cmd_trace(db: Database, a) -> int:
    m = db.monster(a.target)
    target = Instance(m.name, a.level or m.max_level)
    steps = []
    text = Path(a.steps).read_text(encoding="utf-8") if a.steps != "-" else sys.stdin.read()
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.strip().startswith("#"):
            continue
        mt = STEP.match(line)
        if not mt:
            print(f"line {n}: expected 'Lv. 19 Mud Frog <-- Lv. 24 Tonberry', got {line!r}", file=sys.stderr)
            return 2
        rl, rn, dl, dn = mt.groups()
        rn, rtag = re.match(r"(.+?)\s*(?:\[(\w+)\])?$", rn).groups()
        dn, dtag = re.match(r"(.+?)\s*(?:\[(\w+)\])?$", dn).groups()
        steps.append(Infusion(Instance(db.monster(dn).name, int(dl), dtag or ""),
                              Instance(db.monster(rn).name, int(rl), rtag or "")))
    sim = Simulator(db)
    t = trace_sequence(db, target, steps, start_slots=_start(sim, m.id, target.level, a), sim=sim)
    print(format_trace(db, t, show_all_recipients=not a.target_only))
    conflicts = party_conflicts(db, target, steps, a.valfodr_dlc)
    if conflicts:
        print("\nNot playable as written (one of each monster in the party at a time; use an empty carrier such as "
              "Lv. 1 Chocobo or Goblin as the workbench instead):")
        print("\n".join(f"  - {c}" for c in conflicts))
    return 0


def cmd_monster(db: Database, a) -> int:
    sim = Simulator(db)
    m = db.monster(a.monster)
    tame = f"tame rate {m.tame_rate_pct:g}%" if m.tame_rate_pct is not None else "no tame rate"
    flags = [x for x, on in (("rare", m.is_rare), ("Rift Beast", m.is_rift_beast), ("DLC", m.is_dlc),
                             ("time-gated: fought again only by closing the Time Gate", m.is_time_gated)) if on]
    print(f"{m.name} ({m.role}), max level {m.max_level}, {tame}, {m.loss_risk}" + "".join(f", {f}" for f in flags))
    print(f"Found in: {m.locations or '-'}")
    lv = a.level or 1
    o = make_options(load_prefs())
    travel = Planner.travel_effort(m, o)
    print(f"Planner effort estimate at Lv. {lv}: {Planner.window_effort(m, lv, o)} (catching "
          f"{Planner.effort(m, o) - travel:.1f} + travel {travel:.1f} + levelling {Planner.level_effort(lv):.1f})")
    if a.level:
        st = sim.start_slots(m.id, a.level)
        print(f"Passives at Lv. {a.level} ({10 - sum(1 for s in st if s.lock == Lock.RED)} free slots):")
        print(list_text(db, st, indent="  "))
    else:
        print("Passives by level:")
        for lv, _order, aid, red in db.passives.get(m.id, []):
            ab = db.abilities[aid]
            mark = "RL" if red else (ab.rank if ab.rank is not None else "?")
            print(f"  Lv. {max(lv, 1):02d}  {ab.name} ({mark})")
    return 0


def cmd_sources(db: Database, a) -> int:
    sim = Simulator(db)
    ab = db.ability(a.ability)
    print(f"{ab.name}: rank {ab.rank if ab.rank is not None else '- (red-lock only)'}, type '{ab.type_group}'")
    if ab.effect:
        print(f"  {ab.effect}")
    rows = sorted(db.sources.get(ab.id, []), key=lambda x: (x[1], db.monsters[x[0]].name))
    if not rows:
        print("No monster can hand it over.")
    for mid, lv in rows:
        m = db.monsters[mid]
        lvl = max(lv, 1)
        up = db.next_upgrade_level(mid, ab.id)
        span = f"Lv. {lvl:02d}-{up - 1:02d}" if up else f"Lv. {lvl:02d}+   "
        others = [s for s in sim.payload(sim.start_slots(mid, lvl)) if s.ability != ab.id]
        comp = ", ".join(f"{db.abilities[s.ability].name} ({db.abilities[s.ability].rank})" for s in others) or "nothing else"
        notes = [] if m.loss_risk == "farmable" else [m.loss_risk]
        if m.tame_rate_pct is not None and m.tame_rate_pct < 10:
            notes.append(f"tame {m.tame_rate_pct:g}%")
        if m.is_time_gated:
            notes.append("time-gated")
        if m.is_dlc:
            notes.append("DLC")
        flags = f"  [{'; '.join(notes)}]" if notes else ""
        print(f"  {span} {m.name:20s} also hands over: {comp}{flags}")
    reds = db.red_only_sources.get(ab.id, [])
    if reds:
        print("  Red-locked (not transferable) on: " + ", ".join(db.monsters[m].name for m in reds))
    return 0


def add_start_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--start", nargs="*", metavar="ABILITY",
                   help="the target's current passives if it was infused before, top to bottom as the game lists them; "
                        "'Magic +35%% (YL)' is yellow-locked (default: what the target learns by levelling)")
    p.add_argument("--start-file", metavar="FILE",
                   help="the same, one ability per line (a plan's '01) Magic +35%% (YL)' lines work)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m ffxiii_infusion", description="FFXIII-2 monster infusion planner")
    ap.add_argument("--db", help="path to infusion.db (default: data/infusion.db)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="find infusion processes for a wanted list of passive abilities")
    p.add_argument("target", help="monster to build")
    p.add_argument("--level", type=int, help="target level before infusing (default: its max level)")
    p.add_argument("--want", nargs="+", metavar="ABILITY", help="wanted passive abilities")
    p.add_argument("--want-file", help="file with one wanted ability per line (the guide's '01) HP +30%% (8)' works)")
    p.add_argument("--keep-natives", action="store_true",
                   help="also want every passive the target already has, except its red locks")
    add_start_options(p)
    p.add_argument("--exact", action="store_true", help="the result must contain nothing but the wanted abilities")
    p.add_argument("--allow-unique", action="store_true", help="may consume one-of-a-kind monsters")
    p.add_argument("--allow-dlc", action="store_true", help="may use DLC monsters")
    p.add_argument("--valfodr-dlc", action="store_true", help="you own the Perpetual Battlefield DLC")
    p.add_argument("--objective", choices=["effort", "infusions"],
                   help="best plan = least estimated game time (effort, default) or fewest infusions")
    g = p.add_argument_group("monster filters (soft: a monster outside them is still used when it is the only one "
                             "that can hand over a wanted ability)")
    g.add_argument("--max-level", type=int, metavar="N", help="avoid donors above Lv. N (default 60; 0 = no limit)")
    g.add_argument("--min-tame", type=float, metavar="PCT",
                   help="avoid monsters with a tame rate below PCT%% (default 10; 0 = no limit)")
    g.add_argument("--allow-gated", action="store_true",
                   help="do not avoid monsters fought again only by closing the Time Gate (Xolotl, Apkallu, ...)")
    g.add_argument("--no-filters", action="store_true", help="switch off the three filters above")
    g.add_argument("--allow", nargs="+", metavar="MONSTER", help="monsters exempt from the filters")
    g.add_argument("--exclude", nargs="+", metavar="MONSTER", help="monsters never to use")
    g.add_argument("--carriers", nargs="+", metavar="MONSTER",
                   help="easy monsters that hand over nothing, used as empty workbenches (one of each monster can be "
                        "held at a time, so a second Yeoman goes into a carrier, not into the first Yeoman)")
    g.add_argument("--home-area", nargs="+", metavar="AREA",
                   help="areas you are happy to farm (default 'Archylte Steppe ??? AF'); monsters living elsewhere cost "
                        "--travel-cost more effort")
    g.add_argument("--travel-cost", type=float, metavar="N", help="effort of a trip to another area (default 5; 0 = none)")
    g.add_argument("--prefs", metavar="FILE", help="preferences file (default: preferences.toml at the project root)")
    g.add_argument("--no-prefs", action="store_true", help="ignore the preferences file")
    p.add_argument("--alternatives", type=int, help="number of plans to show (default 3)")
    p.add_argument("--slack", type=int,
                   help="objective 'infusions': alternatives may be this many infusions longer (default 0)")
    p.add_argument("--max-infusions", type=int, help="longest plan considered (default 24)")
    p.add_argument("--wide", action="store_true",
                   help="consider every donor of each ability, not only the obvious clean ones (slower)")
    p.add_argument("--workbench-depth", type=int, help="1 = no workbench inside a workbench (default)")
    p.add_argument("--time-limit", type=float,
                   help="seconds (default 30); a longer search may find better plans or prove the best one optimal")
    p.add_argument("-v", "--verbose", action="store_true", help="show every monster's list after each step")
    p.set_defaults(func=cmd_plan)

    t = sub.add_parser("trace", help="replay an infusion process and show the lists after each step")
    t.add_argument("target")
    t.add_argument("steps", help="file with one 'Lv. 19 Mud Frog <-- Lv. 24 Tonberry' per line ('-' = stdin)")
    t.add_argument("--level", type=int)
    add_start_options(t)
    t.add_argument("--target-only", action="store_true", help="only show the target's list after each step")
    t.add_argument("--valfodr-dlc", action="store_true", help="you own the Perpetual Battlefield DLC (copy limits)")
    t.set_defaults(func=cmd_trace)

    m = sub.add_parser("monster", help="a monster's passives (by level, or held at --level)")
    m.add_argument("monster")
    m.add_argument("--level", type=int)
    m.set_defaults(func=cmd_monster)

    s = sub.add_parser("sources", help="monsters that can hand over an ability, and what else they bring")
    s.add_argument("ability")
    s.set_defaults(func=cmd_sources)
    return ap


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    try:
        db = Database(a.db) if a.db else Database()
        return a.func(db, a)
    except (LookupFailed, PlanningError, SequenceError, ListError, FileNotFoundError) as e:
        print(f"error: {e.args[0] if e.args else e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
