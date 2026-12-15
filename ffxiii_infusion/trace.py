"""Check tool: replay a sequence of infusions and report every monster's passive list after each step.

    from ff13_infusion import Database, Instance, Infusion, trace_sequence, format_trace

    db = Database()
    chichu = Instance("Chichu", 70)
    bench = Instance("Mud Frog", 19)
    steps = [Infusion(Instance("Tonberry", 24), bench), ..., Infusion(bench, chichu)]
    t = trace_sequence(db, chichu, steps)
    print(format_trace(db, t))

The same function checks the sequences produced by the planner, or sequences typed by hand from the guide.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .db import Database
from .model import Infusion, Instance, Lock, Slot
from .rules import ADDED, CUT, IGNORED, RED_UP, UNLOCK, VANISHED, YELLOW, YELLOW_UP, Simulator


class SequenceError(ValueError):
    """The sequence is not executable (for example, a monster is infused into itself)."""


@dataclass
class StepTrace:
    index: int  # 1-based
    infusion: Infusion
    donor_payload: Tuple[Slot, ...]  # what the donor handed over
    before: Tuple[Slot, ...]  # recipient before the step
    after: Tuple[Slot, ...]  # recipient after the step
    events: List[tuple] = field(default_factory=list)


@dataclass
class Trace:
    target: Instance
    start: Tuple[Slot, ...]  # target before the first step
    steps: List[StepTrace]
    final: Tuple[Slot, ...]  # target after the last step
    leftovers: List[Instance]  # monsters that were prepared but never infused into anything (usually a mistake)

    def target_lists(self) -> List[Tuple[Slot, ...]]:
        """The target's passive list at the start and after each step (steps that touch other monsters repeat it)."""
        out, cur = [self.start], self.start
        for s in self.steps:
            if s.infusion.recipient == self.target:
                cur = s.after
            out.append(cur)
        return out


def _key(db: Database, inst: Instance) -> Tuple[int, int, str]:
    return db.monster(inst.monster).id, inst.level, inst.tag


def trace_sequence(
    db: Database,
    target: Instance,
    infusions: Sequence[Infusion],
    start_slots: Optional[Sequence[Slot]] = None,
    sim: Optional[Simulator] = None,
) -> Trace:
    """Replay `infusions` in order.

    A monster that appears for the first time (as donor or as recipient) starts with the passives it learns by
    levelling to its level. A monster that was a recipient earlier keeps the passives it received. A donor is consumed:
    using the same (monster, level, tag) again later means a second copy. `start_slots` replaces the target's natural
    passive list (for a target that is already partly infused).
    """
    sim = sim or Simulator(db)
    tkey = _key(db, target)
    mid, lvl, _ = tkey
    start = tuple(start_slots) if start_slots is not None else sim.start_slots(mid, lvl)
    states: Dict[Tuple[int, int, str], Tuple[Slot, ...]] = {tkey: start}
    steps: List[StepTrace] = []
    for i, inf in enumerate(infusions, 1):
        dk, rk = _key(db, inf.donor), _key(db, inf.recipient)
        if dk == rk:
            raise SequenceError(f"step {i}: a monster cannot be infused into itself")
        if dk == tkey:
            raise SequenceError(f"step {i}: the target cannot be used as a donor")
        donor_state = states.pop(dk) if dk in states else sim.start_slots(dk[0], dk[1])
        payload = sim.payload(donor_state)
        before = states[rk] if rk in states else sim.start_slots(rk[0], rk[1])
        log: list = []
        after = sim.infuse(before, payload, log)
        states[rk] = after
        steps.append(StepTrace(i, inf, payload, before, after, log))
    leftovers = [Instance(db.monster(k[0]).id, k[1], k[2]) for k in states if k != tkey]
    return Trace(target, start, steps, states[tkey], leftovers)


def party_conflicts(db: Database, target: Instance, infusions: Sequence[Infusion],
                    valfodr_dlc: bool = False) -> List[str]:
    """Steps that need two of one monster in the party at once (one of each monster at a time, except Chocobos and
    some special monsters: Monster.hold_limit). A monster joins the party when it first appears, as recipient or
    donor (the latest moment it can be caught), and leaves when it is infused into another; the target stays."""
    tkey = _key(db, target)
    held: Dict[Tuple[int, int, str], int] = {tkey: tkey[0]}
    out = []
    for i, inf in enumerate(infusions, 1):
        for inst in (inf.recipient, inf.donor):
            k = _key(db, inst)
            if k in held:
                continue
            m = db.monsters[k[0]]
            if sum(1 for v in held.values() if v == m.id) >= m.hold_limit(valfodr_dlc):
                out.append(f"step {i}: Lv. {k[1]} {m.name} must be caught while another {m.name} is still in the "
                           f"party (only {m.hold_limit(valfodr_dlc)} at a time)")
            held[k] = m.id
        held.pop(_key(db, inf.donor), None)
    return out


# ---------------------------------------------------------------------------------------------------------------
# Text output
# ---------------------------------------------------------------------------------------------------------------
def slot_text(db: Database, s: Slot) -> str:
    """`HP +30% (YL)`, `Pack Mentality (4)`, `Improved Debuffing II (RL)`, as in the guide."""
    a = db.abilities[s.ability]
    mark = "RL" if s.lock == Lock.RED else "YL" if s.lock == Lock.YELLOW else (str(a.rank) if a.rank is not None else "?")
    return f"{a.name} ({mark})"


def list_text(db: Database, slots: Sequence[Slot], indent: str = "      ") -> str:
    if not slots:
        return f"{indent}(no passive abilities)"
    return "\n".join(f"{indent}{i:02d}) {slot_text(db, s)}" for i, s in enumerate(slots, 1))


def instance_text(db: Database, inst: Instance, target: Optional[Instance] = None) -> str:
    m = db.monster(inst.monster)
    tag = f" [{inst.tag}]" if inst.tag else ""
    return f"Lv. {inst.level:02d} {m.label}{tag}"


_EVENT_TEXT = {
    ADDED: "{0} added",
    YELLOW: "{0} yellow-locked",
    YELLOW_UP: "{0} replaces {1}, yellow-locked",
    UNLOCK: "{0} unlocked ({1} had no effect)",
    RED_UP: "{0} replaces red-locked {1}",
    IGNORED: "{0} ignored ({1} is held)",
    VANISHED: "{0} vanished (red-locked {1} stays)",
    CUT: "{0} dropped (no free slot)",
}


def events_text(db: Database, events: Sequence[tuple]) -> List[str]:
    out = []
    for kind, a, b in events:
        names = (db.abilities[a].name, db.abilities[b].name if b is not None else "")
        out.append(_EVENT_TEXT[kind].format(*names))
    return out


def format_trace(db: Database, trace: Trace, show_events: bool = True, show_all_recipients: bool = True) -> str:
    """Guide-style text: one block per step with the recipient's list afterwards."""
    lines = [f"Target: {instance_text(db, trace.target)}", "Start:", list_text(db, trace.start)]
    for st in trace.steps:
        inf = st.infusion
        lines.append("")
        lines.append(f"{st.index:02d}) {instance_text(db, inf.recipient)} <-- {instance_text(db, inf.donor)}")
        is_target = inf.recipient == trace.target
        if is_target or show_all_recipients:
            lines.append(f"    {'Target' if is_target else 'Recipient'} passives after the step:")
            lines.append(list_text(db, st.after))
        if show_events and st.events:
            lines.append("    " + "; ".join(events_text(db, st.events)))
    if trace.leftovers:
        lines.append("")
        lines.append("Never infused anywhere: " + ", ".join(instance_text(db, i) for i in trace.leftovers))
    return "\n".join(lines)


def compare_lists(db: Database, actual: Sequence[Slot], expected: Sequence[Tuple[str, str]]) -> List[str]:
    """Compare a passive list with `[(ability name, 'YL' | 'RL' | rank)]` (the guide's notation). Returns differences."""
    def key(name, mark):
        a = db.ability(name)
        lock = Lock.YELLOW if mark == "YL" else Lock.RED if mark == "RL" else Lock.NONE
        return a.id, int(lock)

    got = {(s.ability, int(s.lock)) for s in actual}
    want = {key(n, m) for n, m in expected}
    out = [f"missing: {db.abilities[a].name} ({['', 'YL', 'RL'][lock] or 'unlocked'})" for a, lock in sorted(want - got)]
    out += [f"unexpected: {slot_text(db, s)}" for s in actual if (s.ability, int(s.lock)) not in want]
    return out
