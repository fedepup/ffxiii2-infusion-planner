"""The infusion rules, as pure functions over immutable slot tuples.

A monster's passive list is a tuple of `Slot`s in canonical order: red locks first, then the other slots sorted by
effective rank (yellow = rank + 9), newest first among equals. Canonical tuples are hashable, which lets the planner
cache and de-duplicate states.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

from .db import Database
from .model import MAX_PASSIVES, Lock, Slot

Event = Tuple  # (kind, ability_id, other_ability_id | None)
EventLog = Optional[List[Event]]

# event kinds written to the optional log
ADDED, YELLOW, YELLOW_UP, UNLOCK, RED_UP, IGNORED, VANISHED, CUT = (
    "added", "yellow", "yellow_up", "unlock", "red_up", "ignored", "vanished", "cut",
)


class Simulator:
    def __init__(self, db: Database):
        self.db = db
        n = len(db.type_id)
        # sort rank of an unlocked / yellow-locked slot
        self._r = [float(db.rank[i]) if db.rank[i] is not None else db.compare_rank[i] for i in range(n)]
        self._y = [float(db.yellow_rank[i]) if db.yellow_rank[i] is not None else db.compare_rank[i] + 9 for i in range(n)]
        self._type = db.type_id
        self._cmp = db.compare_rank
        self._start: Dict[Tuple[int, int], Tuple[Slot, ...]] = {}

    # ------------------------------------------------------------------ states
    def start_slots(self, monster_id: int, level: int) -> Tuple[Slot, ...]:
        """Passives a monster holds at `level` just from levelling: a later ability of the same type replaces the earlier one."""
        key = (monster_id, level)
        if key not in self._start:
            held: Dict[int, tuple] = {}
            for lv, order, aid, red in self.db.passives.get(monster_id, []):
                if lv > level:
                    break
                held[self._type[aid]] = (lv, order, aid, red)
            items = sorted(held.values(), key=lambda t: (t[0], t[1]))
            self._start[key] = self.normalize([Slot(aid, Lock.RED if red else Lock.NONE, i) for i, (_, _, aid, red) in enumerate(items)])
        return self._start[key]

    def make_state(self, entries: Sequence[Tuple[object, int]]) -> Tuple[Slot, ...]:
        """Build a state from (ability name or id, lock) pairs, oldest first (for a custom starting list)."""
        slots = [Slot(self.db.ability(a).id, int(lock), i) for i, (a, lock) in enumerate(entries)]
        return self.normalize(slots)

    @staticmethod
    def payload(slots: Sequence[Slot]) -> Tuple[Slot, ...]:
        """What a monster hands over when infused: everything but its red locks, oldest first."""
        return tuple(sorted((s for s in slots if s.lock != Lock.RED), key=lambda s: s.seq))

    def abilities(self, slots: Sequence[Slot]) -> frozenset:
        return frozenset(s.ability for s in slots)

    # ------------------------------------------------------------------ rules
    def normalize(self, slots: Sequence[Slot], log: EventLog = None) -> Tuple[Slot, ...]:
        """Sort, cut to capacity (10 - red locks), and renumber the ages 0..n-1."""
        reds = [s for s in slots if s.lock == Lock.RED]
        rest = [s for s in slots if s.lock != Lock.RED]
        r, y = self._r, self._y
        rest.sort(key=lambda s: (-(y[s.ability] if s.lock == Lock.YELLOW else r[s.ability]), -s.seq))
        cap = MAX_PASSIVES - len(reds)
        if log is not None:
            log.extend((CUT, s.ability, None) for s in rest[cap:])
        rest = rest[:cap]
        age = {id(s): i for i, s in enumerate(sorted(reds + rest, key=lambda s: s.seq))}
        reds.sort(key=lambda s: -s.seq)
        return tuple(Slot(s.ability, s.lock, age[id(s)]) for s in reds + rest)

    def infuse(self, recipient: Sequence[Slot], payload: Sequence[Slot], log: EventLog = None) -> Tuple[Slot, ...]:
        """Infuse a donor's payload into a recipient and return the recipient's new passive list.

        For every donor ability whose type the recipient already holds (compared on BASE ranks, r = held, d = donor):
          held unlocked : d >= r -> donor's ability, yellow-locked;  d < r -> nothing happens
          held yellow   : d >  r -> donor's ability, stays yellow;   d <= r -> held ability stays, lock removed
          held red      : d >  r -> donor's ability, red-locked;     d <= r -> donor's ability vanishes
        Abilities of a type the recipient lacks are added (keeping the donor's lock). The list is then sorted and
        cut to capacity.
        """
        cur: List[Slot] = list(recipient)
        by_type = {self._type[s.ability]: i for i, s in enumerate(cur)}
        seq = len(cur)
        cmp = self._cmp
        for p in payload:
            a = p.ability
            t = self._type[a]
            i = by_type.get(t)
            if i is None:
                cur.append(Slot(a, p.lock, seq))
                by_type[t] = len(cur) - 1
                seq += 1
                if log is not None:
                    log.append((ADDED, a, None))
                continue
            held = cur[i]
            r, d = cmp[held.ability], cmp[a]
            if held.lock == Lock.RED:
                if d > r:
                    cur[i] = Slot(a, Lock.RED, seq)
                    seq += 1
                    if log is not None:
                        log.append((RED_UP, a, held.ability))
                elif log is not None:
                    log.append((VANISHED, a, held.ability))
            elif held.lock == Lock.YELLOW:
                if d > r:
                    cur[i] = Slot(a, Lock.YELLOW, seq)
                    seq += 1
                    if log is not None:
                        log.append((YELLOW_UP, a, held.ability))
                else:
                    # The unlocked ability counts as the newest one: the guide's Chichu walkthrough (section 09) lists the
                    # just-unlocked Strength +35% above the older Role Resonance of equal rank. Keeping the old age instead
                    # does not reproduce that list (tested against every guide build, see tests/test_guide_builds.py).
                    cur[i] = Slot(held.ability, Lock.NONE, seq)
                    seq += 1
                    if log is not None:
                        log.append((UNLOCK, held.ability, a))
            else:
                if d >= r:
                    cur[i] = Slot(a, Lock.YELLOW, seq)
                    seq += 1
                    if log is not None:
                        log.append((YELLOW, a, held.ability))
                elif log is not None:
                    log.append((IGNORED, a, held.ability))
        return self.normalize(cur, log)

    # ------------------------------------------------------------------ convenience
    def infuse_monster(self, recipient: Sequence[Slot], donor_monster: int, donor_level: int, log: EventLog = None):
        """Infuse a fresh monster (only its levelling passives) into `recipient`."""
        return self.infuse(recipient, self.payload(self.start_slots(donor_monster, donor_level)), log)

    def eff_rank(self, slot: Slot) -> float:
        return self._y[slot.ability] if slot.lock == Lock.YELLOW else self._r[slot.ability]

    def capacity(self, slots: Sequence[Slot]) -> int:
        return MAX_PASSIVES - sum(1 for s in slots if s.lock == Lock.RED)
