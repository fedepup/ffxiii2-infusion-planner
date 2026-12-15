"""Compare the guide's 48 recommended builds with the planner's solutions, side by side, in one Markdown file.

    python tools/compare_builds.py                       # -> docs/build_comparison.md, 30 s per build
    python tools/compare_builds.py --time-limit 60 --workers 16 --out /tmp/cmp.md TTBLD07 DLBLD07
    python tools/compare_builds.py --objective infusions --no-prefs --no-filters    # the old shortest-plan comparison

For each build the planner is asked for the guide's final list on the same target at the same level, with the options
of preferences.toml (objective, monster filters, allowed and excluded monsters), and unique and DLC monsters allowed
only when the guide's own process uses them. The guide's process is replayed with the simulator, so both final lists
below are simulated (with yellow locks, which the guide does not print).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from multiprocessing import Pool
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ffxiii_infusion import (Database, Infusion, Instance, Planner, PlanningError, party_conflicts,  # noqa: E402
                             trace_sequence)
from ffxiii_infusion.prefs import load_prefs, make_options  # noqa: E402
from ffxiii_infusion.trace import slot_text  # noqa: E402

BUILDS = json.loads((ROOT / "tests" / "guide_builds.json").read_text(encoding="utf-8"))
_db = _planner = None


def cases():
    """(build, variant) pairs: RAV Lightning has a Strength and a Magic version."""
    for b in BUILDS:
        variants = sorted({s["only_for"] for s in b["steps"] if s.get("only_for")}) or [None]
        for v in variants:
            yield b, v


def inst(name: str, level: int, tag: str = "") -> str:
    return f"Lv. {level:02d} {name}" + (f" [{tag}]" if tag else "")


def solve(job):
    """Run in a worker: replay the guide's process, plan the same list, return plain data for the report."""
    global _db, _planner
    if _db is None:
        _db = Database()
        _planner = Planner(_db)
    db, planner = _db, _planner
    b, variant, settings = job
    steps = [s for s in b["steps"] if s.get("only_for") in (None, variant)]
    wanted = [next(o for o in p["options"] if o.startswith(variant)) if "options" in p else p["ability"] for p in b["final"]]
    target = db.monster(b["target"]["name"])
    level = b["target"]["level"]
    donors = [db.monster(s["donors"][0]["name"]) for s in steps]
    opts = make_options(settings, alternatives=1,
                        allow_unique=any(m.is_unique for m in donors if m.id != target.id),
                        allow_dlc=any(m.is_dlc for m in donors))
    allowed = {db.monster(x).id for x in opts.allow}

    def outside(m, lv):
        """Why the filters would avoid this donor ('' = they would not)."""
        if m.id in allowed:
            return ""
        why = []
        if opts.max_donor_level is not None and lv > opts.max_donor_level:
            why.append(f"Lv. {lv}")
        if opts.min_tame_rate is not None and m.tame_rate_pct is not None and m.tame_rate_pct < opts.min_tame_rate:
            why.append(f"tame {m.tame_rate_pct:g}%")
        if opts.avoid_time_gated and m.is_time_gated:
            why.append("time-gated")
        return ", ".join(why)

    # the guide's process, replayed
    seq = [Infusion(Instance(s["donors"][0]["name"], s["donors"][0]["level"]),
                    Instance(s["recipient"]["name"], s["recipient"]["level"])) for s in steps]
    gtrace = trace_sequence(db, Instance(target.name, level), seq)
    have = {db.abilities[x.ability].name for x in gtrace.final}
    guide = {
        "steps": [],
        "final": [slot_text(db, x) for x in gtrace.final],
        "reaches": set(wanted) <= have,
        "effort": round(sum(Planner.window_effort(m, s["donors"][0]["level"], opts) for m, s in zip(donors, steps)), 1),
        "outside": sorted({f"{inst(m.name, s['donors'][0]['level'])} ({outside(m, s['donors'][0]['level'])})"
                           for m, s in zip(donors, steps) if outside(m, s["donors"][0]["level"])}),
        "unique": sum(1 for m in donors if m.is_unique),
        "workbenches": len({(s["recipient"]["name"], s["recipient"]["level"]) for s in steps
                            if s["recipient"]["name"] != target.name}),
        "monsters": Counter((d.name, s["donors"][0]["level"]) for d, s in zip(donors, steps)),
    }
    for s in steps:
        d = s["donors"][0]
        text = f"{inst(s['recipient']['name'], s['recipient']['level'])} <-- {inst(d['name'], d['level'])}"
        notes = [f"or {inst(a['name'], a['level'])}" for a in s["donors"][1:]]
        if s.get("learn"):
            notes.append(s["learn"])
        guide["steps"].append(text + (f" ({'; '.join(notes)})" if notes else ""))

    # the planner
    t0 = time.perf_counter()
    ours = {"error": None}
    try:
        res = planner.plan(target.id, level, wanted, opts)
    except PlanningError as e:
        ours["error"] = str(e)
        res = None
    if res is not None and res.plans:
        p = res.plans[0]
        ours.update(
            steps=[f"{inst(db.monster(x.recipient.monster).name, x.recipient.level, x.recipient.tag)} <-- "
                   f"{inst(db.monster(x.donor.monster).name, x.donor.level, x.donor.tag)}" for x in p.steps],
            final=[slot_text(db, x) for x in p.final],
            effort=round(p.cost.effort, 1),
            unique=p.cost.unique,
            workbenches=sum(1 for _i, _w, role in p.monsters if role == "workbench"),
            monsters=Counter((w.monster.name, w.level) for _i, w, _r in p.monsters),
            optimal=res.optimal, lower_bound=res.lower_bound, note=res.note,
            lower_effort=res.stats.get("lower_bound_effort"),
            outside=sorted({f"{inst(w.monster.name, w.level)} ({outside(w.monster, w.level)})"
                            for _i, w, _r in p.monsters if outside(w.monster, w.level)}),
            warnings=[w for w in p.warnings if not w.startswith("do not level")],
            party=party_conflicts(db, p.target, p.steps, opts.has_valfodr_dlc),
        )
    elif res is not None:
        ours["error"] = res.note or "no plan found"
    ours["seconds"] = round(time.perf_counter() - t0, 1)
    title = b["header"] + (f" ({variant} version)" if variant else "")
    ours["objective"] = opts.objective
    ours["home"] = ", ".join(opts.home_areas) or "none"
    ours["travel"] = f"{opts.travel_cost:g}"
    ours["filters"] = res.stats.get("filters", "") if res is not None else ""
    return dict(tag=b["tag"], title=title, target=inst(target.name, level), wanted=wanted, variant=variant,
                remaining=b["has_remaining_slots"], unique_ok=opts.allow_unique, dlc_ok=opts.allow_dlc,
                guide=guide, ours=ours)


def monsters_text(c: Counter, both: Optional[Counter] = None) -> str:
    """Monsters with counts; for one also in `both`, the count is the extra copies."""
    both = both or Counter()
    def one(key, k):
        if key in both:
            return f"{inst(*key)} (+{k} {'copy' if k == 1 else 'copies'})"
        return inst(*key) + (f" ×{k}" if k > 1 else "")
    return ", ".join(one(key, k) for key, k in sorted(c.items(), key=lambda x: x[0][0]))


def side_by_side(left, right, head) -> list:
    rows = [f"| # | {head[0]} | {head[1]} |", "|---:|---|---|"]
    for i in range(max(len(left), len(right))):
        a = left[i] if i < len(left) else ""
        b = right[i] if i < len(right) else ""
        rows.append(f"| {i + 1} | {a} | {b} |")
    return rows


def report(rows, time_limit: float) -> str:
    first = next((r["ours"] for r in rows if r["ours"].get("filters") is not None), {})
    objective = first.get("objective", "effort")
    best = "least effort" if objective == "effort" else "fewest infusions"
    out = ["# Guide builds vs planner solutions", "",
           f"Generated by `tools/compare_builds.py` ({time.strftime('%Y-%m-%d')}, {time_limit:.0f} s per build). For each of "
           "the guide's recommended builds, the planner was asked for the guide's final list on the same target at the same "
           "level. Unique and DLC monsters were allowed only when the guide's own process uses them.", "",
           f"Planner settings (from `preferences.toml`): objective **{objective}** (best plan = {best}); monster filters: "
           f"{first.get('filters') or 'none'}. A monster outside the filters is used only when no other monster can hand "
           "over one of the wanted abilities (Tezcatlipoca for Auto-Tetradefense, Metallicactuar for Auto-Faith, ...).", "",
           "- **Effort** estimates the game time to gather the monsters, summed over every monster consumed: "
           "100 / tame rate % to catch one (200 if it cannot be tamed), ×3 rare, ×2 Rift Beast, ×4 time-gated (fought "
           "again only by closing the Time Gate), ×5 DLC, ×50 unique (×10 with the Valfodr DLC); plus the travel cost "
           f"({first.get('travel', '')}) when it lives outside the home areas ({first.get('home', '')}); plus, unless "
           "it is used at Lv. 1, 2 + (level / 10)² to level it (Lv. 12 → 3.4, Lv. 54 → 31, Lv. 99 → 100). The guide's "
           "effort is computed the same way.",
           "- **Outside filters** lists the monsters of a process that the planner's filters avoid (the guide does not "
           "follow them; the planner uses one only when it is the sole source of a wanted ability).",
           "- **Steps** use the guide's notation: `recipient <-- donor`. A recipient other than the build's target is a "
           "workbench. `[1]`, `[2]` tell apart two copies of the same monster at the same level, used one after the "
           "other: the party holds one of each monster at a time (three Chocobos), so a second copy never goes into "
           "the first one; the planner uses an empty carrier (e.g. Lv. 1 Chocobo or Goblin) as the workbench instead.",
           "- **Final lists** are both *simulated*: the guide's process was replayed with the simulator. The guide prints base "
           "ranks only, so the yellow locks (YL) it omits show up here. (RL) = red lock, (n) = rank.",
           f"- **Proven** means no plan with {'less effort' if objective == 'effort' else 'fewer infusions'} exists with "
           "the planner's moves and filters; otherwise the planner stopped at its time limit with the best plan found.", "",
           "## Summary", "",
           "| Build | Target | Guide infusions | Planner infusions | Guide effort | Planner effort | Δ effort | Proven |",
           "|---|---|---:|---:|---:|---:|---:|:---:|"]
    totals = Counter()
    counts = Counter()
    for r in rows:
        g, o = r["guide"], r["ours"]
        n_g = len(g["steps"])
        if o["error"]:
            out.append(f"| {r['tag']} | {r['title']} | {n_g} | – | {g['effort']:.0f} | – | | |")
            counts["unsolved"] += 1
            continue
        n_o = len(o["steps"])
        totals.update(g_n=n_g, o_n=n_o, g_e=g["effort"], o_e=o["effort"])
        d = o["effort"] - g["effort"]
        counts["cheaper" if d < -0.05 else "same" if abs(d) <= 0.05 else "costlier"] += 1
        counts["shorter" if n_o < n_g else "equal" if n_o == n_g else "longer"] += 1
        anchor = (r["tag"].strip("[]") + ("-" + r["variant"] if r["variant"] else "")).lower()
        out.append(f"| [{r['tag'].strip('[]')}](#{anchor}) | {r['title']} | {n_g} | {n_o} | {g['effort']:.0f} | "
                   f"{o['effort']:.0f} | {d:+.0f} | {'yes' if o['optimal'] else ''} |")
    out += ["", f"{len(rows)} comparisons. Effort: planner lower {counts['cheaper']}, equal {counts['same']}, higher "
                f"{counts['costlier']}; in total guide {totals['g_e']:.0f}, planner {totals['o_e']:.0f}. Infusions: planner "
                f"fewer {counts['shorter']}, equal {counts['equal']}, more {counts['longer']}; in total guide "
                f"{totals['g_n']}, planner {totals['o_n']}"
            + (f". Unsolved: {counts['unsolved']}" if counts["unsolved"] else "") + ".", ""]

    for r in rows:
        g, o = r["guide"], r["ours"]
        anchor = (r["tag"].strip("[]") + ("-" + r["variant"] if r["variant"] else "")).lower()
        out += ["---", "", f'<a id="{anchor}"></a>', "", f"## {r['tag']} {r['title']}", "",
                f"Target: **{r['target']}**. Wanted (the guide's final list): {', '.join(r['wanted'])}."]
        if r["remaining"]:
            out.append("The guide leaves some slots free (\"Remaining N slots\"): only these abilities are required.")
        allowed = [x for x, ok in (("unique", r["unique_ok"]), ("DLC", r["dlc_ok"])) if ok]
        if allowed:
            out.append(f"The planner was allowed {' and '.join(allowed)} monsters, as the guide uses them.")
        out.append("")
        if not g["reaches"]:
            out += ["> The guide's own process does not reach its printed list when replayed (see the final lists).", ""]
        if o.get("party"):
            out += ["> The planner's process needs two of one monster at once: " + "; ".join(o["party"]), ""]
        if o["error"]:
            out += [f"**Planner: no plan.** {o['error']}", ""]
            out += side_by_side(g["steps"], [], ("Guide", "Planner"))
            out.append("")
            continue
        if o["optimal"]:
            proven = "proven least effort" if objective == "effort" else "proven shortest"
        else:
            proven = (f"best found in the time limit (any plan needs at least {o['lower_bound']} infusions"
                      + (f" and effort {o['lower_effort']:.0f}" if objective == "effort" and o.get("lower_effort") else "")
                      + ")")
        out += ["| | Guide | Planner |", "|---|---:|---:|",
                f"| Infusions | {len(g['steps'])} | {len(o['steps'])} |",
                f"| Effort | {g['effort']:.0f} | {o['effort']:.0f} |",
                f"| Workbenches | {g['workbenches']} | {o['workbenches']} |",
                f"| Unique monsters consumed | {g['unique']} | {o['unique']} |",
                f"| Outside filters | {', '.join(g['outside']) or '–'} | {', '.join(o['outside']) or '–'} |", "",
                f"Planner: {proven}, {o['seconds']} s.", ""]
        out += ["**Infusion order**", ""] + side_by_side(g["steps"], o["steps"], ("Guide", "Planner")) + [""]
        only_g, only_o = g["monsters"] - o["monsters"], o["monsters"] - g["monsters"]
        if not only_g and not only_o:
            out += ["Same monsters, different order." if g["steps"] != o["steps"] else "Identical process.", ""]
        else:
            both = g["monsters"] & o["monsters"]
            out += [f"- Only in the guide: {monsters_text(only_g, both) or '–'}",
                    f"- Only in the planner: {monsters_text(only_o, both) or '–'}",
                    f"- In both: {monsters_text(both) or '–'}", ""]
        out += ["**Final list (simulated)**", ""] + side_by_side(g["final"], o["final"], ("Guide", "Planner")) + [""]
        if o["warnings"]:
            out += ["Planner notes: " + "; ".join(o["warnings"]) + ".", ""]
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tags", nargs="*", help="only these builds (e.g. TTBLD07 DLBLD07)")
    ap.add_argument("--time-limit", type=float, default=30.0, help="seconds per build (default 30)")
    ap.add_argument("--workers", type=int, default=8, help="builds planned in parallel (default 8)")
    ap.add_argument("--out", default=str(ROOT / "docs" / "build_comparison.md"))
    ap.add_argument("--objective", choices=["effort", "infusions"], help="override the preferences' objective")
    ap.add_argument("--prefs", help="preferences file (default: preferences.toml at the project root)")
    ap.add_argument("--no-prefs", action="store_true", help="built-in defaults instead of a preferences file")
    ap.add_argument("--no-filters", action="store_true", help="switch off the monster filters")
    a = ap.parse_args(argv)
    settings = {} if a.no_prefs else load_prefs(a.prefs)
    settings["time_limit"] = a.time_limit
    if a.objective:
        settings["objective"] = a.objective
    if a.no_filters:
        settings.update(max_donor_level=None, min_tame_rate=None, avoid_time_gated=False)
    jobs = [(b, v, settings) for b, v in cases() if not a.tags or b["tag"].strip("[]") in a.tags]
    with Pool(max(1, a.workers)) as pool:
        rows = []
        for r in pool.imap(solve, jobs):
            rows.append(r)
            o = r["ours"]
            got = f"{len(o['steps']):2d} / {o['effort']:6.1f}" if not o["error"] else "--"
            print(f"{r['tag']} {r['title']:34s} guide {len(r['guide']['steps']):2d} / {r['guide']['effort']:6.1f}"
                  f"  planner {got}   (infusions / effort)", flush=True)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)  # docs/ is not in the repository
    Path(a.out).write_text(report(rows, a.time_limit), encoding="utf-8")
    print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
