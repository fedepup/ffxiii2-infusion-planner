"""Text output for planner results, in the guide's style ("Gather these monsters" / "Infuse in this order")."""
from __future__ import annotations

from collections import Counter
from typing import List

from .db import Database
from .model import Lock
from .planner import Plan, Result
from .trace import format_trace, instance_text, list_text


def _n(k: int, word: str) -> str:
    return f"{k} {word}{'' if k == 1 else 's'}"


def plan_text(db: Database, plan: Plan, index: int = 1, verbose: bool = False) -> str:
    c = plan.cost
    lines = [f"=== Plan {index}: {_n(c.infusions, 'infusion')} | effort {c.effort:.0f} | "
             f"unwanted abilities through the target: {c.junk}"
             + (f" | consumes {c.unique} unique monster(s)" if c.unique else "")]
    lines.append("Gather these monsters (effort = estimated time to catch and level each one):")
    lines.append(f"  01) {instance_text(db, plan.target):28s} target")
    for i, (inst, w, role) in enumerate(plan.monsters, 2):
        m = w.monster
        tame = f"tame {m.tame_rate_pct:g}%" if m.tame_rate_pct else "tame n/a"
        extra = "".join(f"; {x}" for x, on in (("rare", m.is_rare), ("time-gated", m.is_time_gated)) if on)
        lines.append(f"  {i:02d}) {instance_text(db, inst):28s} {role:9s} effort {w.effort:5.1f}; {tame}{extra}; "
                     f"{m.locations}")
    lines.append("Infuse in this order:")
    width = max(len(instance_text(db, s.recipient)) for s in plan.steps)
    for i, s in enumerate(plan.steps, 1):
        lines.append(f"  {i:02d}) {instance_text(db, s.recipient):{width}s} <-- {instance_text(db, s.donor)}")
    lines.append("Result:")
    lines.append(list_text(db, plan.final, indent="  "))
    if plan.warnings:
        lines.append("Notes:")
        lines.extend(f"  - {w}" for w in plan.warnings)
    if verbose:
        lines.append("Step by step:")
        lines.append(format_trace(db, plan.trace))
    return "\n".join(lines)


def result_text(db: Database, res: Result, verbose: bool = False) -> str:
    start_reds = sum(1 for s in res.start if s.lock == Lock.RED)
    lines = [f"Target: {instance_text(db, res.target)} ({db.monster(res.target.monster).role}), "
             f"{10 - start_reds} free passive slots",
             "Starts with:", list_text(db, res.start, indent="  "),
             "Wanted: " + ", ".join(db.abilities[a].name for a in res.wanted)]
    st = res.stats or {}
    objective = st.get("objective", "infusions")
    if objective == "effort":
        best = f"effort {res.plans[0].cost.effort:.0f}" if res.plans else "-"
        status = ("least effort possible" if res.optimal else "not proven least effort") if res.plans else "no plan"
        bound = f"lower bounds {_n(res.lower_bound, 'infusion')}, effort {st.get('lower_bound_effort', 0):.0f}"
    else:
        best = _n(res.plans[0].cost.infusions, "infusion") if res.plans else "-"
        status = ("shortest possible" if res.optimal else "not proven shortest") if res.plans else "no plan"
        bound = f"lower bound {_n(res.lower_bound, 'infusion')}"
    if "filters" in st:
        lines.append(f"Monster filters: {st['filters']}")
    lines.append(f"Search ({'least effort' if objective == 'effort' else 'fewest infusions'} first): {res.nodes} nodes "
                 f"in {res.seconds:.1f}s; {bound}; best {best} ({status})")
    if verbose and st:
        line = (f"  constructive phase: best {st.get('construction_best') or '-'} infusions in "
                f"{st.get('construction_seconds')}s; A* on infusions: first plan {st.get('search_best') or '-'}")
        if objective == "effort":
            e = st.get("effort_search_best")
            line += f"; A* on effort: first plan {f'{e:.0f}' if e is not None else '-'}"
        lines.append(line)
    if res.note:
        lines.append(f"Note: {res.note}")
    for i, p in enumerate(res.plans, 1):
        lines.append("")
        lines.append(plan_text(db, p, i, verbose))
    return "\n".join(lines)


def recruit_summary(db: Database, plans: List[Plan]) -> str:
    """One line per plan: the monsters it consumes (handy to compare alternatives)."""
    out = []
    for i, p in enumerate(plans, 1):
        cnt = Counter(f"Lv. {w.level} {w.monster.name}" for _inst, w, _r in p.monsters)
        out.append(f"{i}) " + ", ".join(f"{n} x{k}" if k > 1 else n for n, k in cnt.items()))
    return "\n".join(out)
