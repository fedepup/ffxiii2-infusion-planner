"""Infusion planner: find infusion processes that give a monster a wanted set of passive abilities.

    from ffxiii_infusion import Database, Planner, Options

    db = Database()
    result = Planner(db).plan("Chichu", 70, ["HP +30%", "Strength +35%", ...], Options(alternatives=3))
    for plan in result.plans:
        print(plan.cost, plan.steps)

How it works:

* Objective: least estimated game time ("effort": catching by tame rate, rarity, Time Gate replays, plus levelling,
  summed over the monsters consumed) or fewest infusions. A shortest sequence is not always the quickest to play.
* A plan is a tree: the target is the root, a workbench (filter) is an inner node, fresh monsters are leaves. Its
  length (number of infusions) equals the number of non-target monsters used.
* Donors are "windows": a monster at the lowest level giving a given passive list. Soft filters avoid donors above a
  level, below a tame rate, or time-gated, unless allowed or the only source of a wanted ability (the plan says so).
  With `focus` (default) an ability that has a clean, cheap donor (Yeoman Lv. 1 for Attack: ATB Charge II) is only
  sought from its best ones.
* Phase 1, constructive: beam passes that deliver the wanted abilities one at a time or in batches on a red-locked
  workbench (Mud Frog Lv. 19), which flushes the donors' junk before one infusion hands over the batch. In each pass
  the abilities below a rank threshold are yellow-locked (lowest first, or in free order), the rest delivered plainly
  in whatever order keeps them safe (junk-carrying donors first, since the newest of equal ranks stays); one pass
  decides each lock freely, and the last abilities may arrive locked on a workbench. Plans in seconds.
* Phases 2 and 3, A* on infusions then (effort objective) on effort, each bounded by the best plan so far: state =
  target list + stack of open workbenches; moves infuse a fresh window into the top, open a workbench, or close one.
  The heuristics are exact minimum set covers (counted, or weighted by effort) of the missing abilities plus those
  needing another copy because junk that can never leave sits above them (`_analyse`); they never overestimate, so the
  first plan each A* pops is the best with its moves. They find better plans than phase 1, alternatives, or a proof.
* Every move is simulated with the same rules as the step checker, and every returned plan is replayed again with
  `trace_sequence` before it is accepted.
"""
from __future__ import annotations

import heapq
import itertools
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

from .db import Database
from .model import MAX_PASSIVES, Infusion, Instance, Lock, Monster, MonsterRef, Slot
from .rules import Simulator
from .trace import Trace, trace_sequence

INF = float("inf")
State = Tuple[Slot, ...]


class PlanningError(ValueError):
    """The request cannot be satisfied as stated (the message says why)."""


# ----------------------------------------------------------------------------------------------------------------
# Inputs and outputs
# ----------------------------------------------------------------------------------------------------------------
@dataclass
class Options:
    exact: bool = False  # the final list must hold the wanted abilities (and red locks) and nothing else
    objective: str = "effort"  # "effort": least estimated game time first; "infusions": fewest infusions first
    allow_unique: bool = False  # may consume one-of-a-kind monsters (guide section 08)
    allow_dlc: bool = False  # may use DLC monsters as donors or workbenches
    has_valfodr_dlc: bool = False  # Perpetual Battlefield DLC: special monsters can be farmed from Valfodr
    exclude: Sequence[MonsterRef] = ()  # monsters never to use
    # Soft filters: monsters outside them are used only for an ability no other allowed monster can hand over.
    max_donor_level: Optional[int] = 60  # donors that must be levelled higher are avoided (None = no limit)
    min_tame_rate: Optional[float] = 10.0  # monsters with a lower tame rate (%) are avoided (None = no limit)
    avoid_time_gated: bool = True  # monsters re-fought only by closing the Time Gate (Academia 500 AF's Xolotl, ...)
    allow: Sequence[MonsterRef] = ()  # monsters exempt from the soft filters
    # Easy monsters that hand over nothing (only red-locked passives), offered as empty workbenches. You can hold only
    # one of each monster at a time, so a second Yeoman cannot go into a Yeoman: a carrier takes the first one's
    # passives, and the second goes into the carrier. The cheapest empty monsters are offered anyway.
    carriers: Sequence[MonsterRef] = ()
    # Effort of getting there: a monster found in none of these areas costs `travel_cost` more (one trip through the
    # Historia Crux). Areas as the guide writes them; a prefix is enough ("Archylte Steppe").
    home_areas: Sequence[str] = ("Archylte Steppe ??? AF",)
    travel_cost: float = 5.0
    max_infusions: int = 24  # longer plans with easy monsters can beat short ones with hard monsters
    workbench_depth: int = 1  # 1 = target <- workbench <- donors (all guide builds fit); 2 allows nested workbenches
    alternatives: int = 3  # plans to return (distinct donor sets)
    slack: int = 0  # alternatives may be this many infusions longer than the best plan ("infusions" objective)
    effort_slack: float = 0.15  # alternatives may cost this fraction more effort than the best plan ("effort")
    max_sources: int = 8  # donor windows considered per wanted ability (best first)
    focus: bool = True  # when an ability has a clean, cheap donor (Yeoman for Attack: ATB Charge II), skip the others
    node_limit: int = 400_000
    time_limit: float = 30.0  # seconds; the best plans found so far are returned when it runs out
    alt_nodes: int = 20_000  # extra nodes spent looking for alternatives once the first plan is found


@dataclass(frozen=True)
class Window:
    """A fresh monster brought to `level`: its passive list and what it would hand over."""

    id: int
    monster: Monster
    level: int
    state: State
    payload: State
    cover: int  # bitmask of wanted abilities in the payload
    junk: int  # payload abilities that are neither wanted nor a lower tier of a wanted one
    effort: float
    unique: bool

    @property
    def capacity(self) -> int:
        return MAX_PASSIVES - sum(1 for s in self.state if s.lock == Lock.RED)


@dataclass(frozen=True)
class Cost:
    """Compared through Options.objective (see `cost_key`), not field by field."""

    unique: int  # one-of-a-kind monsters consumed
    infusions: int
    junk: int  # unwanted abilities that reach the target during the process (+10 per one left in the result)
    effort: float  # estimated game time to gather the monsters (see Planner.window_effort)
    levels: int  # sum of the levels the monsters must reach

    def __add__(self, o: "Cost") -> "Cost":
        return Cost(self.unique + o.unique, self.infusions + o.infusions, self.junk + o.junk,
                    self.effort + o.effort, self.levels + o.levels)


ZERO = Cost(0, 0, 0, 0.0, 0)


def cost_key(c: Cost, objective: str) -> tuple:
    """Ranking of plans: unique monsters consumed first, then the objective, then the rest."""
    if objective == "infusions":
        return c.unique, c.infusions, round(c.effort, 1), c.junk, c.levels
    return c.unique, round(c.effort, 1), c.infusions, c.junk, c.levels


@dataclass
class Plan:
    target: Instance
    steps: List[Infusion]
    trace: Trace
    cost: Cost
    monsters: List[Tuple[Instance, Window, str]]  # every monster to gather: (instance, window, 'donor' | 'workbench')
    warnings: List[str]

    @property
    def final(self) -> State:
        return self.trace.final


@dataclass
class Result:
    target: Instance
    start: State
    wanted: List[int]  # ability ids
    plans: List[Plan]
    lower_bound: int  # no plan can use fewer infusions (set cover of the missing abilities)
    optimal: bool  # the first plan is proven best for the objective (fewest infusions or least effort), with these moves
    nodes: int
    seconds: float
    note: str = ""
    stats: Dict[str, object] = field(default_factory=dict)  # per-phase figures, for tuning and verbose output


# ----------------------------------------------------------------------------------------------------------------
# Planner
# ----------------------------------------------------------------------------------------------------------------
class Planner:
    def __init__(self, db: Database, sim: Optional[Simulator] = None):
        self.db = db
        self.sim = sim or Simulator(db)
        self._levels: Dict[int, List[Tuple[int, State]]] = {}

    # ------------------------------------------------------------------ data helpers
    def monster_windows(self, monster_id: int) -> List[Tuple[int, State]]:
        """The distinct passive lists a monster goes through while levelling, each with the lowest level giving it."""
        if monster_id not in self._levels:
            m = self.db.monsters[monster_id]
            levels = sorted({1} | {lv for lv, *_ in self.db.passives.get(monster_id, []) if 1 <= lv <= m.max_level})
            out, prev = [], None
            for lv in levels:
                st = self.sim.start_slots(monster_id, lv)
                if st != prev:
                    out.append((lv, st))
                    prev = st
            self._levels[monster_id] = out
        return self._levels[monster_id]

    @staticmethod
    def effort(m: Monster, opts: Options) -> float:
        """Rough game time to catch one, in battles: 100 / tame rate (expected battles for its crystal; 200 when it
        has no tame rate), x3 rare (hard to find), x2 Rift Beast, x4 time-gated (few spawns: replay the area to try
        again), x5 DLC, x10 unique with the Valfodr DLC (a rare drop) or x50 without (lost for good); plus the travel
        cost when it lives outside the home areas."""
        e = 100.0 / m.tame_rate_pct if m.tame_rate_pct else 200.0
        if m.is_rare:
            e *= 3
        if m.is_rift_beast:
            e *= 2
        if m.is_time_gated:
            e *= 4
        if m.is_dlc:
            e *= 5
        if m.is_unique:
            e *= 10 if opts.has_valfodr_dlc else 50
        return e + Planner.travel_effort(m, opts)

    @staticmethod
    def is_home(m: Monster, opts: Options) -> bool:
        areas = [a.lower() for a in opts.home_areas]
        return any(loc.lower().startswith(a) for loc in m.locations.split("; ") for a in areas)

    @staticmethod
    def travel_effort(m: Monster, opts: Options) -> float:
        """`travel_cost` for a monster that lives in none of the home areas (none when no home area is set)."""
        return 0.0 if not opts.home_areas or Planner.is_home(m, opts) else opts.travel_cost

    @staticmethod
    def level_effort(level: int) -> float:
        """Rough game time to level a fresh monster (they join at Lv. 1), in the same unit: nothing at Lv. 1, else 2
        (a trip to the Crystarium and its materials) + (level / 10)^2, so Lv. 12 costs 3.4, Lv. 20 6, Lv. 54 about 31,
        Lv. 99 about 100 (high levels need rare Crystarium materials)."""
        return 0.0 if level <= 1 else 2.0 + (level / 10) ** 2

    @classmethod
    def window_effort(cls, m: Monster, level: int, opts: Options) -> float:
        return round(cls.effort(m, opts) + cls.level_effort(level), 1)

    def copies_allowed(self, m: Monster, opts: Options) -> Optional[int]:
        """None = no limit."""
        if m.is_unique and opts.has_valfodr_dlc:
            return None  # farmable from Valfodr; plans gather one at a time
        n = m.max_copies_with_dlc if opts.has_valfodr_dlc else m.max_copies
        if m.is_unique and n is None:
            n = 1
        return n

    # ------------------------------------------------------------------ public entry point
    def plan(self, target: MonsterRef, level: Optional[int], wanted: Iterable, options: Optional[Options] = None,
             start_slots: Optional[Sequence[Slot]] = None) -> Result:
        opts = options or Options()
        t0 = time.perf_counter()
        ctx = _Context(self, target, level, wanted, opts, start_slots)
        return ctx.search(t0)


class _Context:
    """Everything that depends on one request: wanted set, donor windows, set-cover table, and the search itself."""

    def __init__(self, planner: Planner, target, level, wanted, opts: Options, start_slots):
        self.p, self.db, self.sim, self.opts = planner, planner.db, planner.sim, opts
        db, sim = self.db, self.sim
        self.tm = db.monster(target)
        self.level = self.tm.max_level if level is None else int(level)
        if not 1 <= self.level <= self.tm.max_level:
            raise PlanningError(f"{self.tm.name}: level must be 1..{self.tm.max_level}")
        self.target = Instance(self.tm.name, self.level)
        if opts.objective not in ("effort", "infusions"):
            raise PlanningError(f"unknown objective {opts.objective!r}: use 'effort' or 'infusions'")
        self.obj = opts.objective
        self.start: State = tuple(start_slots) if start_slots is not None else sim.start_slots(self.tm.id, self.level)
        self.type = db.type_id
        self.rank = sim._r
        self.cmp = db.compare_rank
        self._normalize(wanted)
        self._build_windows()
        self.limited: Dict[int, int] = {mid: n for mid, n in self.allowed.items() if n is not None}
        self._cover_cache: Dict[Tuple[FrozenSet[int], bool], List[float]] = {}
        self._infuse_cache: Dict[Tuple[State, int], State] = {}
        self._hold: Dict[int, int] = {}

    # ------------------------------------------------------------------ 1. validate the request
    def _normalize(self, wanted):
        db, opts = self.db, self.opts
        abil = []
        for w in wanted:
            a = db.ability(w)
            if a.id not in abil:
                abil.append(a.id)
        reds = {s.ability: s for s in self.start if s.lock == Lock.RED}
        red_types = {self.type[a]: a for a in reds}
        self.red_count = len(reds)
        self.capacity = MAX_PASSIVES - self.red_count
        errors = []
        seen_types: Dict[int, int] = {}
        W = []
        for a in abil:
            name = db.abilities[a].name
            t = self.type[a]
            if t in seen_types:
                errors.append(f"{name} and {db.abilities[seen_types[t]].name} are the same type: only one can be held")
                continue
            seen_types[t] = a
            if a in reds:
                continue  # red-locked on the target already: nothing to do
            if t in red_types:
                r = red_types[t]
                if self.cmp[r] >= self.cmp[a]:
                    errors.append(f"{name}: blocked by the target's red-locked {db.abilities[r].name}")
                    continue
            if not db.abilities[a].infusable:
                errors.append(f"{name} is red-lock only: it cannot be infused")
                continue
            W.append(a)
        need_slots = sum(1 for a in W if self.type[a] not in red_types)
        if need_slots > self.capacity:
            errors.append(f"{need_slots} wanted abilities need a free slot but {self.tm.name} has only {self.capacity} "
                          f"({self.red_count} red locks)")
        if errors:
            raise PlanningError("; ".join(errors))
        self.W = W
        self.wanted_all = abil
        self.n = len(W)
        self.bit = {a: 1 << i for i, a in enumerate(W)}
        self.full = (1 << self.n) - 1
        self.wtype = {self.type[a]: a for a in W}  # type -> wanted ability
        self.spare = self.capacity - need_slots
        excluded = {db.monster(x).id for x in opts.exclude}
        self.allowed: Dict[int, Optional[int]] = {}  # monster id -> copies allowed (None = unlimited)
        for m in db.monsters.values():
            if m.id in excluded or (m.is_dlc and not opts.allow_dlc) or (m.is_unique and not opts.allow_unique):
                continue
            n = self.p.copies_allowed(m, opts)
            if m.id == self.tm.id and n is not None:
                n -= 1  # the target itself is one copy
            if n is None or n > 0:
                self.allowed[m.id] = n

    # ------------------------------------------------------------------ 2. donor windows
    def _classify(self, payload: State) -> Tuple[int, int, bool]:
        """(cover mask, junk count, overshoot): overshoot = a higher tier of a wanted ability (would replace it)."""
        cover = junk = 0
        over = False
        for s in payload:
            a = s.ability
            if a in self.bit:
                cover |= self.bit[a]
                continue
            w = self.wtype.get(self.type[a])
            if w is None:
                junk += 1
            elif self.cmp[a] > self.cmp[w]:
                over = True
        return cover, junk, over

    def hold_limit(self, mid: int) -> int:
        """How many of this monster can be in the party at once (Monster.hold_limit)."""
        n = self._hold.get(mid)
        if n is None:
            n = self._hold[mid] = self.db.monsters[mid].hold_limit(self.opts.has_valfodr_dlc)
        return n

    def can_hold(self, held: Tuple[int, ...], mid: int) -> bool:
        """May a monster `mid` be caught while the monsters `held` (the target, open workbenches) are in the party?"""
        return held.count(mid) < self.hold_limit(mid)

    def _avoid_reasons(self, m: Monster, level: int) -> List[str]:
        """Why the soft filters avoid this monster at this level (empty = fine)."""
        opts = self.opts
        if m.id in self.allow_ids:
            return []
        out = []
        if opts.max_donor_level is not None and level > opts.max_donor_level:
            out.append(f"above Lv. {opts.max_donor_level}")
        if opts.min_tame_rate is not None and m.tame_rate_pct is not None and m.tame_rate_pct < opts.min_tame_rate:
            out.append(f"tame rate {m.tame_rate_pct:g}%")
        if opts.avoid_time_gated and m.is_time_gated:
            out.append("re-fought only by closing the Time Gate")
        return out

    def filters_text(self) -> str:
        o = self.opts
        parts = []
        if o.max_donor_level is not None:
            parts.append(f"donors up to Lv. {o.max_donor_level}")
        if o.min_tame_rate is not None:
            parts.append(f"tame rate {o.min_tame_rate:g}% or more")
        if o.avoid_time_gated:
            parts.append("no time-gated monsters")
        text = ", ".join(parts) if parts else "none"
        if parts and o.allow:
            text += " (exempt: " + ", ".join(self.db.monster(x).name for x in o.allow) + ")"
        if o.exclude:
            text += "; excluded: " + ", ".join(self.db.monster(x).name for x in o.exclude)
        return text

    def _build_windows(self):
        db, opts = self.db, self.opts
        for area in opts.home_areas:
            if not any(Planner.is_home(m, Options(home_areas=(area,))) for m in db.monsters.values()):
                raise PlanningError(f"unknown home area {area!r} (write it as the guide does, e.g. "
                                    f"'Archylte Steppe ??? AF' or just 'Archylte Steppe')")
        self.carrier_ids = [db.monster(x).id for x in opts.carriers]
        self.allow_ids = {db.monster(x).id for x in opts.allow} | set(self.carrier_ids)
        cands_all: List[tuple] = []  # (monster, level, state, payload, cover, junk, effort, avoid reasons)
        for mid in self.allowed:
            m = db.monsters[mid]
            for lv, st in self.p.monster_windows(mid):
                pay = self.sim.payload(st)
                cover, junk, over = self._classify(pay)
                if over:
                    continue
                cands_all.append((m, lv, st, pay, cover, junk, self.p.window_effort(m, lv, opts),
                                  self._avoid_reasons(m, lv)))
        # Soft filters with a rescue: a wanted ability whose donors are all avoided keeps its best avoided donors
        # (the user's rule: a hard-to-get monster is fine when it is the only one with the ability not red-locked).
        start_abilities = {s.ability for s in self.start}
        keep = [c for c in cands_all if not c[7]]
        self.rescued: Dict[Tuple[int, int], str] = {}  # (monster id, level) -> why it is used despite the filters
        for i, a in enumerate(self.W):
            if any(c[4] >> i & 1 for c in keep):
                continue
            hard = sorted((c for c in cands_all if c[7] and c[4] >> i & 1), key=lambda c: (c[5], c[6]))
            for c in hard[:3]:
                why = (f"{c[0].name} Lv. {c[1]} ({', '.join(c[7])}) is used because no monster within the filters "
                       f"hands over {db.abilities[a].name}")
                key = (c[0].id, c[1])
                if key not in self.rescued:
                    self.rescued[key] = why
                    keep.append(c)
        self.windows: List[Window] = [Window(k, m, lv, st, pay, cover, junk, effort, m.is_unique)
                                      for k, (m, lv, st, pay, cover, junk, effort, _r) in enumerate(keep)]
        W = self.windows
        # sources[i]: windows covering wanted ability i, Pareto-pruned, best first
        self.sources: List[List[int]] = []  # what the search uses (focused unless opts.focus is off)
        self.sources_wide: List[List[int]] = []  # every Pareto-optimal donor (the constructive phase also tries these)
        for i, a in enumerate(self.W):
            cands = [w for w in W if w.cover >> i & 1]
            if not cands and a not in start_abilities:  # held already: fine, it just cannot be supplied again
                raise PlanningError(f"no allowed monster can hand over {db.abilities[a].name}" + self._why_no_source(a))
            kept = self._pareto(cands)
            self.sources_wide.append([w.id for w in kept][: opts.max_sources])
            if opts.focus:
                kept = self._focus(kept)
            self.sources.append([w.id for w in kept][: opts.max_sources])
        # precursors[i]: windows carrying a lower tier of wanted ability i (it makes the wanted one yellow-locked)
        self.precursors: List[List[int]] = []
        for a in self.W:
            t, r = self.type[a], self.cmp[a]
            c = [w for w in W if any(self.type[s.ability] == t and self.cmp[s.ability] < r for s in w.payload)]
            c.sort(key=lambda w: (len(w.payload), w.effort, w.level))
            self.precursors.append([w.id for w in c[:5]])
        # pure filters: windows that hand over nothing, the cheapest per capacity
        best: Dict[int, Window] = {}
        for w in W:
            if not w.payload and w.capacity < MAX_PASSIVES:
                if w.capacity not in best or (w.effort, w.level) < (best[w.capacity].effort, best[w.capacity].level):
                    best[w.capacity] = w
        self.filters = [best[k].id for k in sorted(best)]
        # carriers: empty workbenches of any capacity: the user's (lowest empty level), then the cheapest others
        empty = sorted((w for w in W if not w.payload and w.capacity >= 2), key=lambda w: (w.effort, w.level))
        mine = []
        for mid in self.carrier_ids:
            if mid not in self.allowed:
                continue  # excluded, DLC or unique not allowed
            ws = [w for w in empty if w.monster.id == mid]
            if not ws:
                raise PlanningError(f"{db.monsters[mid].name} cannot be a carrier: it hands over a passive ability "
                                    f"at every level (a carrier must hold only red-locked ones)")
            mine.append(min(ws, key=lambda w: w.level).id)
        self.carriers = list(dict.fromkeys(mine + [w.id for w in empty[:2]]))
        self._unlockers: Dict[Tuple[int, float], List[int]] = {}
        self.cover_masks = sorted({w.cover for w in W if w.cover})
        # effort of one extra infusion (a precursor or a second copy), for the constructive phase's estimates
        useful = [W[w].effort for lst in self.sources + self.precursors for w in lst]
        self.m0 = min(useful) if useful else 10.0

    def _why_no_source(self, a: int) -> str:
        reasons = []
        for mid, _lv in self.db.sources.get(a, []):
            m = self.db.monsters[mid]
            if m.is_unique and not self.opts.allow_unique:
                reasons.append(f"{m.name} is unique (allow_unique)")
            elif m.is_dlc and not self.opts.allow_dlc:
                reasons.append(f"{m.name} is a DLC monster (allow_dlc)")
            elif mid not in self.allowed:
                reasons.append(f"{m.name} is excluded")
        # donors dropped because they also carry a higher tier of another wanted ability, which would replace it
        db = self.db
        over: Dict[Tuple[int, int, int], int] = {}  # (monster, higher tier, wanted ability) -> lowest level
        for mid in self.allowed:
            for lv, st in self.p.monster_windows(mid):
                pay = self.sim.payload(st)
                if not any(s.ability == a for s in pay):
                    continue
                for s in pay:
                    w = self.wtype.get(self.type[s.ability])
                    if w is not None and s.ability != w and self.cmp[s.ability] > self.cmp[w]:
                        over.setdefault((mid, s.ability, w), lv)
        for (mid, hi, w), lv in over.items():
            reasons.append(f"{db.monsters[mid].name} Lv. {lv} also hands over {db.abilities[hi].name}, which would "
                           f"replace the wanted {db.abilities[w].name}: want {db.abilities[hi].name} instead, or drop "
                           f"{db.abilities[w].name}")
        return f" ({'; '.join(sorted(set(reasons)))})" if reasons else ""

    def _pareto(self, cands: List[Window]) -> List[Window]:
        """Drop a window if another one covers the same wanted abilities with a subset of its other abilities
        (keeping any lower tier it carries) and no more effort. Order: fewest junk, most covered, least effort."""
        cands = sorted(cands, key=lambda w: (w.junk, -bin(w.cover).count("1"), w.effort))
        kept: List[Window] = []
        others = lambda w: frozenset(s.ability for s in w.payload if s.ability not in self.bit)
        for w in cands:
            ow = others(w)
            dominated = False
            for k in kept:
                if k.cover == w.cover and k.effort <= w.effort and others(k) <= ow and k.unique <= w.unique:
                    lost = ow - others(k)
                    if not any(self.type[x] in self.wtype for x in lost):
                        dominated = True
                        break
            if not dominated:
                kept.append(w)
        return kept

    @staticmethod
    def _focus(cands: List[Window]) -> List[Window]:
        """Go for the obvious donor. When an ability has clean donors (nothing unwanted in their payload), e.g.
        Yeoman Lv. 1 for Attack: ATB Charge II or Forked Cat for HP +30%, keep the two cheapest of them (two different
        monsters, so a second copy can lock it) and drop the others, unless one is far cheaper; donors that cover
        several wanted abilities at once are always kept. Without a clean donor, keep the three best."""
        multi = [w for w in cands if w.cover & (w.cover - 1)]
        single = [w for w in cands if not w.cover & (w.cover - 1)]
        clean = sorted((w for w in single if w.junk == 0), key=lambda w: (w.effort, w.level))
        keep, seen = [], set()
        for w in clean:
            if w.monster.id not in seen:
                keep.append(w)
                seen.add(w.monster.id)
            if len(keep) == 2:
                break
        if keep:
            limit = keep[0].effort / 2
            keep += [w for w in single if w.junk and w.effort < limit][:1]
        else:
            keep = single[:3]
        chosen = set(map(id, keep + multi))
        return [w for w in cands if id(w) in chosen]

    def unlockers(self, ability: int) -> List[int]:
        """Cheapest windows carrying a same-type ability of equal or lower rank (they remove a yellow lock)."""
        key = (self.type[ability], self.cmp[ability])
        if key not in self._unlockers:
            t, r = key
            c = [w for w in self.windows if any(self.type[s.ability] == t and self.cmp[s.ability] <= r for s in w.payload)]
            c.sort(key=lambda w: (len(w.payload), w.effort, w.level))
            self._unlockers[key] = [w.id for w in c[:3]]
        return self._unlockers[key]

    # ------------------------------------------------------------------ 3. set-cover heuristic
    def cover_table(self, exhausted: FrozenSet[int], weighted: bool = False) -> List[float]:
        """For each subset of the wanted abilities, the fewest fresh monsters (weighted: the least total effort) whose
        payloads together contain it. Both are lower bounds on what any plan still has to spend."""
        key = (exhausted, weighted)
        if key not in self._cover_cache:
            price: Dict[int, float] = {}
            for w in self.windows:
                if w.cover and w.monster.id not in exhausted:
                    c = w.effort if weighted else 1
                    if c < price.get(w.cover, INF):
                        price[w.cover] = c
            items = sorted(price.items())
            best = [INF] * (1 << self.n)
            best[0] = 0
            for s in range(1, 1 << self.n):
                b = INF
                for c, cost in items:
                    if c & s:
                        v = best[s & ~c] + cost
                        if v < b:
                            b = v
                best[s] = b
            self._cover_cache[key] = best
        return self._cover_cache[key]

    def _analyse(self, T: State, stack) -> Tuple[int, int, int]:
        """(missing, protect, need_copy) bitmasks for a search state.

        missing   : wanted abilities neither on the target nor in an open workbench.
        protect   : wanted abilities that must be yellow-locked when (or after) they reach the target. A junk ability
                    of higher BASE rank can only leave the target through the bottom of the list, so if more such junk
                    sits on the target than the result can keep (spare slots), anything below it is cut first.
        need_copy : protected abilities held UNLOCKED on the target with no copy pending in a workbench: only another
                    instance of the same ability (from another fresh monster) can lock them now, so the cover must
                    include them again. This keeps the heuristic admissible and makes it much sharper.
        """
        held = unlocked = 0
        junk_ranks = []
        for s in T:
            a = s.ability
            if s.lock == Lock.RED:
                held |= self.bit.get(a, 0)  # a wanted ability obtained by a red upgrade is held for good
                continue
            b = self.bit.get(a)
            if b:
                held |= b
                if s.lock == Lock.NONE:
                    unlocked |= b
                continue
            w = self.wtype.get(self.type[a])
            if w is not None and self.cmp[a] <= self.cmp[w]:
                continue  # lower tier of a wanted ability: replaced when the wanted one arrives
            junk_ranks.append(self.cmp[a])
        pending = 0
        for _wid, st, _n in stack:
            for s in st:
                b = self.bit.get(s.ability)
                if b:
                    pending |= b
        missing = self.full & ~(held | pending)
        protect = 0
        if junk_ranks:
            for a, b in self.bit.items():
                above = sum(1 for r in junk_ranks if r > self.cmp[a])
                if above > self.spare:
                    protect |= b
        need_copy = protect & unlocked & ~pending
        return missing, protect, need_copy

    # ------------------------------------------------------------------ 4. constructive phase
    def _deliveries(self, T: State, i: int, lock: bool, sources: List[List[int]]):
        """Ways to put wanted ability i on the target (directly), as tuples of window ids infused in that order.
        With `lock`, only ways that leave it yellow-locked: a lower tier first, or two copies, or a single donor when
        the target already holds a lower tier (or the ability itself, unlocked: then one more copy)."""
        a = self.W[i]
        src = sources[i][:4]
        held = next((s for s in T if self.type[s.ability] == self.type[a]), None)
        if held is not None:
            if held.ability == a:
                if not lock or held.lock != Lock.NONE:
                    yield ()
                else:
                    for x in src[:3]:
                        yield (x,)
                return
            if held.lock == Lock.RED or self.cmp[held.ability] > self.cmp[a]:
                if held.lock == Lock.RED and self.cmp[a] > self.cmp[held.ability]:
                    for x in src:
                        yield (x,)  # red upgrade
                return  # a higher tier blocks it
            for x in src:
                yield (x,)  # a lower tier is held: the wanted one arrives yellow-locked
            return
        if not lock:
            for x in src:
                yield (x,)
            return
        for x in src:
            for pre in self.precursors[i][:4]:
                yield (pre, x)
            for x2 in src[:3]:
                yield (x, x2)

    def _risk(self, T: State) -> int:
        """How exposed the unlocked wanted abilities are: for each, the junk sorted above it (an overflow cuts it
        before that junk). Lower tiers of wanted abilities are not junk: the wanted ability replaces them."""
        risk = above = 0
        for s in T:  # normalized: red locks, then best first
            if s.lock == Lock.RED:
                continue
            a = s.ability
            if a in self.bit:
                if s.lock == Lock.NONE:
                    risk += above
            elif self._is_junk(a):
                above += 1
        return risk

    def _is_junk(self, a: int) -> bool:
        w = self.wtype.get(self.type[a])
        return a not in self.bit and (w is None or self.cmp[a] > self.cmp[w])

    def _junk_profile(self, sources: List[List[int]]) -> List[List[float]]:
        """Per wanted ability, the base ranks of the junk its cleanest donor brings along."""
        floor = min(self.cmp[a] for a in self.W)
        out = []
        for i in range(self.n):
            best = None
            for wid in sources[i][:4]:
                ranks = sorted((self.rank[x.ability] for x in self.windows[wid].payload if self._is_junk(x.ability)),
                               reverse=True)
                key = (sum(1 for r in ranks if r >= floor), len(ranks))
                if best is None or key < best[0]:
                    best = (key, ranks)
            out.append(best[1] if best else [])
        return out

    def _lookahead(self, T: State, done: int, profile: List[List[float]]) -> int:
        """Unlocked wanted abilities on the target that the junk still to come will bury. Junk sorted above an
        unlocked ability can never be cut while that ability is there, so once more of it gathers than the spare
        slots, the ability needs a lock (at least one more infusion). Cases already buried count in the heuristic
        (need_copy), so only the ones the remaining donors will bury are counted here."""
        pend = [r for j in range(self.n) if not done >> j & 1 for r in profile[j]]
        if not pend:
            return 0
        n = above = 0
        for s in T:
            if s.lock == Lock.RED:
                continue
            a = s.ability
            if a in self.bit:
                if s.lock == Lock.NONE and above <= self.spare:
                    r = self.rank[a]
                    if above + sum(1 for x in pend if x >= r) > self.spare:
                        n += 1
            elif self._is_junk(a):
                above += 1
        return n

    def _locks_owed(self, T: State, todo: List[int]) -> int:
        """Extra infusions the abilities still to be delivered locked will cost beyond the one the heuristic counts:
        one each, unless the target already holds a lower tier (then their donor alone arrives locked)."""
        held = {self.type[s.ability]: s for s in T}
        n = 0
        for j in todo:
            a = self.W[j]
            s = held.get(self.type[a])
            if s is None or (s.ability == a and s.lock == Lock.NONE):
                n += 1
        return n

    def _apply(self, T: State, usage: Dict[int, int], cost: Cost, seq, count_junk: bool = True,
               held: Optional[Tuple[int, ...]] = None):
        """Infuse the windows `seq` into T in order: (new list, usage, cost), or None if a limited monster runs out or
        a donor cannot be held next to the monsters `held` (default: the target)."""
        u, c = dict(usage), cost
        held = held or (self.tm.id,)
        for wid in seq:
            w = self.windows[wid]
            mid = w.monster.id
            if mid in self.limited and u.get(mid, 0) >= self.limited[mid]:
                return None
            if not self.can_hold(held, mid):
                return None
            u[mid] = u.get(mid, 0) + 1
            T = self.infuse(T, wid)
            c = c + Cost(int(w.unique), 1, w.junk if count_junk else 0, w.effort, w.level)
        return T, u, c

    def infuse(self, T: State, wid: int) -> State:
        """sim.infuse(T, window payload), memoized: the constructive passes repeat many identical infusions."""
        key = (T, wid)
        out = self._infuse_cache.get(key)
        if out is None:
            if len(self._infuse_cache) > 400_000:
                self._infuse_cache.clear()
            out = self._infuse_cache[key] = self.sim.infuse(T, self.windows[wid].payload)
        return out

    def _workbench_builds(self, items: Tuple[int, ...], usage: Dict[int, int], sources: List[List[int]],
                          lock: bool = True):
        """Ways to bring `items` to the target together on a workbench. Yields (actions, payload, usage, cost of
        every monster used).

        lock=True: the last one or two wanted abilities, yellow-locked. The payload then lands as new locked slots
        (rule A2), so it can push out junk that outranks everything unlocked, which no direct delivery can (the guide's
        Valfodr ends with such a Gancanagh Ace). Workbench: a pure filter or a clean donor of one of the items.
        lock=False: a batch, in the given order (donors with junk first). The workbench is a monster with red locks
        (few free slots, e.g. Mud Frog Lv. 19 with five): the later donors push the junk of the earlier ones out of it,
        and one infusion then hands over the whole batch clean (the guide's favourite technique)."""
        W, limited = self.windows, self.limited
        if lock:
            cands = list(self.filters[:2]) + self.carriers
            for i in items:
                cands += [wid for wid in sources[i][:3] if W[wid].junk == 0]
            order = sorted(items, key=lambda i: self.cmp[self.W[i]])
        else:
            cands = [wid for wid in self.filters if W[wid].capacity >= len(items)][:2]
            order = list(items)
        for wb in dict.fromkeys(cands):
            w = W[wb]
            mid = w.monster.id
            if (mid in limited and usage.get(mid, 0) >= limited[mid]) or not self.can_hold((self.tm.id,), mid):
                continue
            held = (self.tm.id, mid)
            u0 = dict(usage)
            u0[mid] = u0.get(mid, 0) + 1
            partial = [(w.state, u0, Cost(int(w.unique), 1, 0, w.effort, w.level), [("open", wb)])]
            placed: List[int] = []
            for i in order:
                placed.append(i)
                nxt = []
                for K, u, c, acts in partial:
                    for seq in itertools.islice(self._deliveries(K, i, lock, sources), 6):
                        r = self._apply(K, u, c, seq, count_junk=False, held=held)
                        if r is None:
                            continue
                        hv = {x.ability: x.lock for x in r[0]}
                        if all(hv.get(self.W[j]) == Lock.YELLOW if lock else self.W[j] in hv for j in placed):
                            nxt.append((r[0], r[1], r[2], acts + [("in", x) for x in seq]))
                partial = sorted(nxt, key=lambda p: cost_key(p[2], self.obj))[:3]
            for K, u, c, acts in partial:
                pay = self.sim.payload(K)
                junk = sum(1 for x in pay if self._is_junk(x.ability))
                yield acts + [("close", wb)], pay, u, c + Cost(0, 0, junk, 0.0, 0)

    def _construct(self, deadline: float, sources: List[List[int]], rstar: Optional[float], strict: bool = True,
                   width: int = 30, scoring: str = "infusions") -> List[Tuple[Cost, List[tuple]]]:
        """One beam pass that delivers the wanted abilities straight to the target, one at a time.

        rstar = None: each ability may be delivered yellow-locked or plainly, in any order; the beam decides.
        rstar = r   : abilities ranked below r are delivered locked, the rest plainly (r = 0 locks nothing). With
                      `strict` the locked ones come first, lowest first (the user's strategy: once locked they outrank
                      everything unlocked, so later junk can only push out junk); otherwise in any order (a donor of
                      another ability may carry a lower tier that must arrive before the lock is made: Proto-behemoth's
                      Blue Chocobo brings Chain Bonus Boost, which would unlock Chain Bonus Boost II afterwards).
        Among plain deliveries the order matters: a donor whose junk ranks with the wanted abilities must come before
        the clean donors of that rank (the newest of equal ranks stays), as in the guide's Black Chocobo process.
        The last one or two abilities may also arrive locked on a workbench (see _workbench_builds).
        `scoring` ranks partial plans by their estimated infusions or effort: the first keeps many ties, which the
        structural tie-breaks below resolve (best at finding feasible plans); the second prefers cheap monsters.
        A partial plan is dropped when it loses a delivered ability or the lock it was delivered with."""
        W, sim, opts, limited = self.windows, self.sim, self.opts, self.limited
        profile = self._junk_profile(sources)
        floor = min(self.cmp[a] for a in self.W)
        threat = [sum(1 for r in profile[i] if r >= floor) for i in range(self.n)]
        # unl[j]: locked abilities that delivering j would unlock (every donor of j carries a same-type ability of
        # equal or lower rank, e.g. Fencer's Strength +20% against a locked Strength +35%): j should come first
        unl = []
        for j in range(self.n):
            m = 0
            for k, a in enumerate(self.W):
                if k != j and sources[j] and all(any(self.type[x.ability] == self.type[a] and self.cmp[x.ability] <= self.cmp[a]
                                                     for x in W[wid].payload) for wid in sources[j][:4]):
                    m |= 1 << k
            unl.append(m)
        low = [] if rstar is None else sorted((i for i in range(self.n) if self.rank[self.W[i]] < rstar),
                                              key=lambda i: (self.cmp[self.W[i]], len(sources[i])))
        lowset = set(low)
        # batches on a red-locked workbench: abilities whose donors bring junk first, then clean ones of high rank to
        # push that junk out of the workbench; one batch per workbench size
        dirt = [len(profile[i]) for i in range(self.n)]
        sizes = sorted({W[wid].capacity for wid in self.filters if W[wid].capacity >= 2})
        # cost, target list, limited-monster usage, actions, done mask, mask of abilities that must stay locked
        beam = [(ZERO, self.start, (), [], 0, 0)]
        finished = []  # every ability delivered (a batch delivers several at once, so this can happen early)
        full = (1 << self.n) - 1
        for _depth in range(self.n):
            if time.perf_counter() > deadline:
                return []
            nxt: Dict[tuple, tuple] = {}
            for cost, T, usage, acts, done, locked in beam:
                rest = [i for i in range(self.n) if not done >> i & 1]
                first = [i for i in low if not done >> i & 1][:1] if strict else []
                if first:
                    choices = [(first[0], True)]
                elif rstar is None:
                    choices = [(i, False) for i in rest] + [(i, True) for i in rest]
                else:
                    choices = [(i, i in lowset) for i in rest]
                moves = [((i,), lock) for i, lock in choices]
                if len(rest) <= 2:
                    moves.append((tuple(rest), None))  # None: on a workbench, locked
                if 2 <= len(rest) <= 3:
                    # one of the last few alone on a workbench: the others may then arrive plainly (a rank-8 ability
                    # pushes out older rank-8 junk), or their donor would spoil a shared workbench (Forked Cat's
                    # Magic +16% removes the lock of a Magic +35% already on the target)
                    moves += [((i,), None) for i in rest]
                if not first and len(rest) >= 3:
                    pool = [i for i in rest if rstar is None or i not in lowset
                            or any(x.ability == self.W[i] and x.lock != Lock.NONE for x in T)]
                    dirty = sorted((i for i in pool if dirt[i] and sources[i]), key=lambda i: -dirt[i])
                    if dirty:
                        clean = sorted((i for i in pool if not dirt[i] and sources[i]), key=lambda i: -self.cmp[self.W[i]])
                        batches = set()
                        for z in sizes:
                            for d in range(1, len(dirty) + 1):  # the d dirtiest, then clean ones to flush their junk
                                b = tuple(dirty[:d] + clean[: max(0, z - d)])
                                if len(b) >= 2:
                                    batches.add(b)
                        moves += [(b, "batch") for b in sorted(batches)]
                for items, lock in moves:
                    done2, locked2 = done, locked
                    for i in items:
                        done2 |= 1 << i
                        if lock is True or lock is None:
                            locked2 |= 1 << i
                    pending = sum(threat[j] for j in range(self.n) if not done2 >> j & 1)
                    if lock is None or lock == "batch":
                        options = ((a, sim.infuse(T, pay), u, cost + c)
                                   for a, pay, u, c in self._workbench_builds(items, dict(usage), sources,
                                                                               lock=lock is None))
                    else:
                        options = ((([("in", wid) for wid in seq]),) + r
                                   for seq in self._deliveries(T, items[0], lock, sources)
                                   for r in [self._apply(T, dict(usage), cost, seq)] if r is not None)
                    for new_acts, T2, u, c in options:
                        if c.infusions > opts.max_infusions:
                            continue
                        have = {x.ability: x.lock for x in T2}
                        if any(done2 >> j & 1 and (a not in have or (locked2 >> j & 1 and have[a] == Lock.NONE))
                               for j, a in enumerate(self.W)):
                            continue  # a delivered ability was pushed out, or lost the lock it needs
                        ut = tuple(sorted((m, k) for m, k in u.items() if m in limited))
                        h, he, _m, _p = self.h_of(T2, (), ut)
                        if h == INF or c.infusions + h > opts.max_infusions:
                            continue
                        k = (self.key_of(T2, (), ut), done2, locked2)
                        relock = sum(1 for j in range(self.n) if not done2 >> j & 1 and unl[j] & locked2)
                        extra = (self._lookahead(T2, done2, profile) + relock
                                 + self._locks_owed(T2, [j for j in low if not done2 >> j & 1]))
                        est_n = c.infusions + h + extra  # infusions the whole plan will likely need
                        est_e = round(c.effort + he + self.m0 * extra, 1)  # and its effort
                        main, other = (est_n, est_e) if scoring == "infusions" else (est_e, est_n)
                        # ties: fewer buried abilities, junk still to come, then fewer unlocked slots (locks are best
                        # made while the list has room: a precursor arriving into a full list is cut at once)
                        unlocked = sum(1 for x in T2 if x.lock == Lock.NONE)
                        score = (c.unique, main, self._risk(T2), pending, unlocked, other, c.junk, c.levels)
                        if k not in nxt or score < nxt[k][0]:
                            nxt[k] = (score, (c, T2, ut, acts + new_acts, done2, locked2))
            ranked = sorted(nxt.values(), key=lambda v: v[0])
            # a batch finishes several abilities at once, so its estimate trails single deliveries early on (their h
            # is optimistic): keep the best batch states too, or the beam never sees them through
            batched = [v for v in ranked[width:] if any(x[0] == "open" for x in v[1][3])][: width // 3]
            beam = []
            for _score, b in ranked[:width] + batched:
                (finished if b[4] == full else beam).append(b)
            if not beam:
                break
        return [(cost + Cost(0, 0, 10 * self._extras(T), 0.0, 0), acts) for cost, T, _u, acts, _d, _l in finished
                if self._is_goal(T)]

    def _constructive(self, deadline: float, lower_bound: int, lower_effort: float) -> List[Tuple[Cost, List[tuple]]]:
        """Every constructive pass, with the focused donors and then with all of them: each lock threshold (lock
        everything ... lock nothing) with the locked abilities first, then free lock choice, then each threshold in
        free order; ranked by infusions, then (effort objective) again ranked by effort. Stops early once a plan
        reaches the lower bound of the objective."""
        ranks = sorted({self.rank[a] for a in self.W})
        thresholds = [r + 1 for r in reversed(ranks)] + [0]
        passes = [(r, True) for r in thresholds] + [(None, False)] + [(r, False) for r in thresholds if r]
        lists = [self.sources] + ([self.sources_wide] if self.sources_wide != self.sources else [])
        scorings = ["infusions"] if self.obj == "infusions" else ["infusions", "effort"]
        reached = ((lambda c: c.infusions <= lower_bound) if self.obj == "infusions"
                   else (lambda c: c.effort <= lower_effort + 1e-6))
        out: List[Tuple[Cost, List[tuple]]] = []
        for scoring in scorings:
            for src in lists:
                for rstar, strict in passes:
                    if time.perf_counter() > deadline or any(reached(c) for c, _a in out):
                        return out
                    out += self._construct(deadline, src, rstar, strict, scoring=scoring)
        return out

    # ------------------------------------------------------------------ 5. search
    def _exhausted(self, usage) -> FrozenSet[int]:
        return frozenset(mid for mid, k in usage if k >= self.limited[mid])

    def h_of(self, T: State, stack, usage) -> Tuple[float, float, int, int]:
        """(admissible estimates of the infusions and of the effort still needed, missing mask, protect mask)."""
        missing, protect, need = self._analyse(T, stack)
        if self.opts.exact and self.spare > 0 and self._has_junk(T):
            return INF, INF, missing, protect
        ex = self._exhausted(usage)
        m = missing | need
        return self.cover_table(ex)[m], self.cover_table(ex, True)[m], missing, protect

    @staticmethod
    def primary(c: Cost, obj: str) -> float:
        return c.infusions if obj == "infusions" else c.effort

    @staticmethod
    def priority(obj: str, g: Cost, h: float, he: float, w: float = 1.0) -> tuple:
        """A* priority: unique monsters, estimated total of the objective (h weighted by w: w > 1 finds plans sooner,
        at most w times the best), then its h (deepest first, so a goal pops before an unfinished state of equal
        estimate), the other measure, junk, levels."""
        if obj == "infusions":
            return g.unique, g.infusions + w * h, h, g.junk, round(g.effort + he, 1), g.levels
        return g.unique, round(g.effort + w * he, 1), he, g.infusions + h, g.junk, g.levels

    def canon(self, st: State) -> tuple:
        """Search key of a passive list: ages renumbered inside each base rank. Two slots of different base rank
        never tie in the sort (yellow adds 9 and ranks are 1-9), so their relative age cannot matter."""
        out, cnt = [], {}
        base = self.rank
        for x in sorted(st, key=lambda x: x.seq):
            if x.lock == Lock.RED:
                out.append((x.ability, 2, 0))
            else:
                r = base[x.ability]
                k = cnt.get(r, 0)
                cnt[r] = k + 1
                out.append((x.ability, x.lock, k))
        out.sort()
        return tuple(out)

    def key_of(self, T: State, stack, usage) -> tuple:
        return self.canon(T), tuple((self.canon(st), n > 0) for _w, st, n in stack), usage

    def search(self, t0: float) -> Result:
        """1. Constructive phase: plans in a few seconds, and an upper bound on their length.
        2. A* on the number of infusions bounded by it: finds shorter plans (filters, workbenches, shared donors) or
           alternatives. The first plan it pops has the fewest infusions possible with its moves.
        3. (effort objective) A* on the effort, bounded by the cheapest plan so far: longer plans with easier monsters.
           The first plan it pops needs the least effort possible with its moves. Phase 2 runs first so that phase 3
           starts with a plan to beat (an unbounded effort search wanders among cheap dead ends); it stops soon after
           its first plan, collecting a few alternatives up to one infusion longer."""
        opts = self.opts
        W = self.windows
        limited = self.limited
        h_of, key_of = self.h_of, self.key_of

        start = (self.start, (), ())
        if self._is_goal(self.start):  # nothing to do (everything wanted is held already)
            plan = self._make_plan([], ZERO)
            return Result(self.target, self.start, self.wanted_all, [plan], 0, True, 0,
                          round(time.perf_counter() - t0, 2), "the target already holds every wanted ability",
                          {"objective": self.obj, "filters": self.filters_text(), "lower_bound_effort": 0.0})
        h0, he0, _, _ = h_of(*start)
        if h0 == INF:
            if opts.exact and self.spare > 0 and self._has_junk(self.start):
                junk = ", ".join(self.db.abilities[x.ability].name for x in self.start
                                 if x.lock != Lock.RED and self._is_junk(x.ability))
                raise PlanningError(f"exact result impossible: {self.tm.name} holds {junk}, and abilities only leave "
                                    f"by overflowing the list, which never happens when fewer abilities are wanted "
                                    f"than it has free slots (add abilities to the list, or drop the exact option)")
            raise PlanningError("the target's own abilities make the wanted list impossible (junk above an ability "
                                "that has no other source)")
        lower_bound = int(h0)
        key = lambda c: cost_key(c, self.obj)
        primary = self.primary
        priority = self.priority
        deadline = t0 + opts.time_limit
        total_nodes = 0
        found: Dict[tuple, Plan] = {}  # donor-set signature -> best plan with that set

        def accept(cost: Cost, actions) -> Optional[bool]:
            """True = new plan kept, False = valid but not new, None = failed the replay check."""
            try:
                plan = self._make_plan(actions, cost)
            except AssertionError:
                return None  # reached through a merged state whose exact ages differ: never accept unverified plans
            sig = tuple(sorted(Counter((w.monster.id, w.level) for _i, w, _r in plan.monsters).items()))
            if sig in found and key(found[sig].cost) <= key(cost):
                return False  # same monsters in another order or tree: not a real alternative
            found[sig] = plan
            return True

        def run(obj: str, node_budget: int, ub: Optional[float], until: float, wanted_plans: int, slack: float,
                w: float = 1.0):
            """A* on `obj`, never above `ub`; after the first plan it keeps going until `wanted_plans` are kept, within
            `slack` (infusions, or a fraction of the effort) of the first. Weighted (w > 1): the first plan is only
            within w times the best, but comes much sooner when plans are long. Returns (objective value of the
            first plan popped or None, search space exhausted)."""
            nonlocal total_nodes

            def within(value: float, best: float) -> bool:
                if obj == "infusions":
                    return value <= best + slack
                return value <= best * (1 + slack) + 1e-6

            start_key = key_of(*start)
            best_g: Dict[tuple, Cost] = {start_key: ZERO}
            exact: Dict[tuple, tuple] = {start_key: start}
            parent: Dict[tuple, Tuple[Optional[tuple], Optional[tuple]]] = {start_key: (None, None)}
            tie = itertools.count()
            heap = [(priority(obj, ZERO, h0, he0, w), next(tie), ZERO, start_key, None)]
            goals: List[Tuple[Cost, List[tuple]]] = []
            n_new = nodes = first_at = 0
            best_len = None

            def path_to(key) -> List[tuple]:
                out = []
                while key is not None:
                    prev, act = parent[key]
                    if act is not None:
                        out.append(act)
                    key = prev
                return out[::-1]

            while heap:
                f, _, g, skey, goal_idx = heapq.heappop(heap)
                if goal_idx is not None:
                    cost, actions = goals[goal_idx]
                    if best_len is not None and not within(primary(cost, obj), best_len):
                        break
                    r = accept(cost, actions)
                    if r is None:
                        continue
                    if best_len is None:
                        best_len, first_at = primary(cost, obj), nodes
                    n_new += bool(r)
                    if n_new >= wanted_plans or (len(found) >= wanted_plans and n_new):
                        break
                    continue
                if best_g.get(skey) != g:
                    continue  # stale entry
                if best_len is not None and not within(f[1], best_len):
                    break
                nodes += 1
                total_nodes += 1
                if best_len is not None and nodes > first_at + opts.alt_nodes:
                    break  # enough looking for alternatives
                if nodes > node_budget or time.perf_counter() > until:
                    return best_len, False
                T, stack, usage = exact[skey]
                for act, child, step_cost in self._moves(T, stack, dict(usage), W, limited):
                    cT, cstack, cusage = child
                    g2 = g + step_cost
                    if g2.infusions > opts.max_infusions or (ub is not None and primary(g2, obj) > ub + 1e-6):
                        continue
                    if not cstack and self._is_goal(cT):
                        final_cost = g2 + Cost(0, 0, 10 * self._extras(cT), 0.0, 0)
                        goals.append((final_cost, path_to(skey) + [act]))
                        heapq.heappush(heap, (priority(obj, final_cost, 0, 0), next(tie), final_cost, None,
                                              len(goals) - 1))
                        continue
                    h, he, _missing, _protect = h_of(cT, cstack, cusage)
                    if h == INF or g2.infusions + h > opts.max_infusions:
                        continue
                    if ub is not None and (g2.infusions + h if obj == "infusions" else g2.effort + he) > ub + 1e-6:
                        continue
                    ckey = key_of(cT, cstack, cusage)
                    old = best_g.get(ckey)
                    if old is not None and cost_key(old, obj) <= cost_key(g2, obj):
                        continue
                    best_g[ckey] = g2
                    exact[ckey] = child
                    parent[ckey] = (skey, act)
                    heapq.heappush(heap, (priority(obj, g2, h, he, w), next(tie), g2, ckey, None))
            return best_len, True

        # 1. constructive phase
        lock_deadline = t0 + min(opts.time_limit * 0.4, 20.0)
        for cost, actions in sorted(self._constructive(lock_deadline, lower_bound, he0), key=lambda x: key(x[0])):
            accept(cost, actions)
        best_n = lambda: min((p.cost.infusions for p in found.values()), default=None)
        best_e = lambda: min((p.cost.effort for p in found.values()), default=None)
        ub = best_n()
        stats = {"objective": self.obj, "filters": self.filters_text(), "construction_best": ub,
                 "construction_seconds": round(time.perf_counter() - t0, 2), "lower_bound_effort": round(he0, 1)}
        def until(fraction: float) -> float:
            """The moment when this fraction of the time left has passed."""
            now = time.perf_counter()
            return now + max(0.0, deadline - now) * fraction

        # 2. A* on infusions, never longer than what the construction found
        if self.obj == "infusions":
            first_val, exhausted = run("infusions", opts.node_limit, best_n(), deadline, opts.alternatives, opts.slack)
            stats["search_best"] = first_val
            best = best_n()
            optimal = first_val is not None or best == lower_bound
        else:
            first_n, exhausted = run("infusions", opts.node_limit, best_n(), until(0.4), max(opts.alternatives, 8), 1)
            stats["search_best"] = first_n
            stats["shortest_seconds"] = round(time.perf_counter() - t0, 2)
            # 3. A* on effort, never costlier than the cheapest plan so far: weighted, then exact
            stats["effort_before_phase3"] = best_e()
            run("effort", opts.node_limit, best_e(), until(0.5), 2, 0, w=1.5)
            first_val, ex3 = run("effort", opts.node_limit, best_e(), deadline, opts.alternatives, opts.effort_slack)
            exhausted = exhausted or ex3
            stats["effort_search_best"] = first_val
            best = best_e()
            optimal = first_val is not None or (best is not None and best <= he0 + 1e-6)
            if best_n() is not None:
                stats["fewest_infusions"] = best_n()
        note = ""
        if best is None:
            note = (f"no plan within {opts.max_infusions} infusions with the moves offered" if exhausted else
                    f"no plan found within the search budget ({total_nodes} nodes, {opts.time_limit:.0f}s)")
        elif not optimal and self.obj == "infusions":
            note = (f"best plan found; not proven shortest (search stopped after {total_nodes} nodes; "
                    f"no plan can be shorter than {lower_bound})")
        elif not optimal:
            note = (f"best plan found; not proven to need the least effort (search stopped after {total_nodes} nodes; "
                    f"any plan needs at least {lower_bound} infusions and effort {he0:.0f})")
        plans = sorted(found.values(), key=lambda p: key(p.cost))[: opts.alternatives]
        return Result(self.target, self.start, self.wanted_all, plans, lower_bound, optimal, total_nodes,
                      round(time.perf_counter() - t0, 2), note, stats)

    def _has_junk(self, T: State) -> bool:
        return any(s.lock != Lock.RED and s.ability not in self.bit
                   and not (self.type[s.ability] in self.wtype and self.cmp[s.ability] <= self.cmp[self.wtype[self.type[s.ability]]])
                   for s in T)

    def _extras(self, T: State) -> int:
        return sum(1 for s in T if s.lock != Lock.RED and s.ability not in self.bit)

    def _is_goal(self, T: State) -> bool:
        have = {s.ability for s in T}
        if not all(a in have for a in self.W):
            return False
        return not self.opts.exact or self._extras(T) == 0

    def _moves(self, T: State, stack, usage: Dict[int, int], W: List[Window], limited):
        """Yield (action, child key, step cost) for every move worth trying from this state."""
        sim = self.sim
        K = stack[-1][1] if stack else T
        missing, protect, _need = self._analyse(T, stack)
        kinds = {s.ability: s for s in K}
        ktypes = {self.type[s.ability]: s for s in K}

        held = (self.tm.id,) + tuple(W[e[0]].monster.id for e in stack)  # in the party while the next one is caught

        def can_use(w: Window) -> bool:
            mid = w.monster.id
            return (mid not in limited or usage.get(mid, 0) < limited[mid]) and self.can_hold(held, mid)

        def bump(mid):
            if mid not in limited:
                return tuple(sorted(usage.items()))
            u = dict(usage)
            u[mid] = u.get(mid, 0) + 1
            return tuple(sorted(u.items()))

        cands: Dict[int, None] = {}
        for i in range(self.n):
            if missing >> i & 1:
                cands.update(dict.fromkeys(self.sources[i]))
        for i, a in enumerate(self.W):
            if not protect >> i & 1:
                continue
            s = kinds.get(a)
            if s is not None and s.lock == Lock.NONE:
                cands.update(dict.fromkeys(self.sources[i]))  # a second copy locks it
            elif missing >> i & 1 and self.type[a] not in ktypes:
                cands.update(dict.fromkeys(self.precursors[i]))  # a lower tier first, so it arrives locked
        for s in K:
            if s.lock == Lock.YELLOW and s.ability not in self.bit:
                cands.update(dict.fromkeys(self.unlockers(s.ability)))  # unlock junk so it can be pushed out

        for wid in cands:
            w = W[wid]
            if not can_use(w):
                continue
            nK = self.infuse(K, wid)
            junk = 0 if stack else w.junk  # junk only counts when it reaches the target
            if stack:
                top = stack[-1]
                child = (T, stack[:-1] + ((top[0], nK, top[2] + 1),), bump(w.monster.id))
            else:
                child = (nK, (), bump(w.monster.id))
            yield ("in", wid), child, Cost(int(w.unique), 1, junk, w.effort, w.level)

        if len(stack) < self.opts.workbench_depth:
            # A workbench either filters (fewer than 10 free slots: it keeps only its top abilities) or, when the target
            # holds junk that outranks wanted abilities, builds yellow locks that travel with the abilities (A2).
            opens = [wid for wid in cands if W[wid].cover & missing and (W[wid].capacity < MAX_PASSIVES or protect)]
            opens += self.filters + self.carriers
            for wid in dict.fromkeys(opens):
                w = W[wid]
                if not can_use(w):
                    continue
                child = (T, stack + ((wid, w.state, 0),), bump(w.monster.id))
                yield ("open", wid), child, Cost(int(w.unique), 1, 0, w.effort, w.level)

        if stack and stack[-1][2] > 0:
            wid, st, _n = stack[-1]
            pay = sim.payload(st)
            if any(s.ability in self.bit for s in pay):
                rest = stack[:-1]
                if rest:
                    top = rest[-1]
                    child = (T, rest[:-1] + ((top[0], sim.infuse(top[1], pay), top[2] + 1),), tuple(sorted(usage.items())))
                    junk = 0
                else:
                    child = (sim.infuse(T, pay), (), tuple(sorted(usage.items())))
                    junk = sum(1 for s in pay if s.ability not in self.bit and self.type[s.ability] not in self.wtype)
                yield ("close", wid), child, Cost(0, 0, junk, 0.0, 0)

    # ------------------------------------------------------------------ 5. turn an action list into a checked plan
    def _make_plan(self, actions: List[tuple], cost: Cost) -> Plan:
        W = self.windows
        counts = Counter(W[wid].monster.id * 1000 + W[wid].level for _k, wid in actions if _k != "close")
        counts[self.tm.id * 1000 + self.level] += 1
        used: Dict[int, int] = Counter()

        def new_instance(w: Window) -> Instance:
            k = w.monster.id * 1000 + w.level
            used[k] += 1
            tag = str(used[k] + (1 if k == self.tm.id * 1000 + self.level else 0)) if counts[k] > 1 else ""
            return Instance(w.monster.name, w.level, tag)

        held = [self.tm.id]  # the target and the open workbenches: they are in the party when the next one is caught
        for kind, wid in actions:
            if kind == "close":
                held.pop()
                continue
            mid = W[wid].monster.id
            if not self.can_hold(tuple(held), mid):
                raise AssertionError(f"internal error: {W[wid].monster.name} caught while one is already held")
            if kind == "open":
                held.append(mid)
        steps: List[Infusion] = []
        monsters: List[Tuple[Instance, Window, str]] = []
        stack: List[Instance] = []
        for kind, wid in actions:
            if kind == "in":
                inst = new_instance(W[wid])
                monsters.append((inst, W[wid], "donor"))
                steps.append(Infusion(inst, stack[-1] if stack else self.target))
            elif kind == "open":
                inst = new_instance(W[wid])
                monsters.append((inst, W[wid], "workbench"))
                stack.append(inst)
            else:
                bench = stack.pop()
                steps.append(Infusion(bench, stack[-1] if stack else self.target))
        trace = trace_sequence(self.db, self.target, steps, start_slots=self.start, sim=self.sim)
        have = {s.ability for s in trace.final}
        if not all(a in have for a in self.W) or trace.leftovers:
            raise AssertionError("internal error: the replayed plan does not reach the wanted list")
        return Plan(self.target, steps, trace, cost, monsters, self._warnings(trace, monsters))

    def _warnings(self, trace: Trace, monsters) -> List[str]:
        out = []
        for _inst, w, _role in monsters:
            m = w.monster
            if m.is_unique:
                out.append(f"consumes {m.name}: {m.loss_risk}")
            elif m.max_copies is not None:
                out.append(f"uses {m.name}: {m.loss_risk}")
            if m.is_dlc:
                out.append(f"uses DLC monster {m.name}")
            if (m.id, w.level) in self.rescued:
                out.append(self.rescued[(m.id, w.level)])
        carried = False
        for st in trace.steps:
            types_before = {self.type[s.ability] for s in st.before}
            if any(s.lock == Lock.YELLOW and self.type[s.ability] not in types_before for s in st.donor_payload):
                carried = True
        if carried:
            out.append("relies on a yellow lock travelling with its ability into a recipient that lacks that type "
                       "(assumption A2, confirmed by the guide's Chichu walkthrough)")
        if any(s.lock == Lock.YELLOW for s in trace.final):
            out.append("do not level the target any further: a Crystarium upgrade of a yellow-locked type removes the lock")
        return list(dict.fromkeys(out))
