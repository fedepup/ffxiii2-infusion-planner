"""Read-only access to data/infusion.db (build it with `python build_db.py`).

Everything the planner needs is loaded into memory once: the database is small (152 abilities, 164 monsters,
934 passive entries) and the search asks for the same data many times.
"""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .model import Ability, Monster, MonsterRef

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "infusion.db"


class LookupFailed(KeyError):
    """An ability or monster name could not be resolved (or is ambiguous)."""


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9+%]", "", text.lower())


class Database:
    def __init__(self, path: Path | str = DEFAULT_DB):
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"{path} not found: run `python build_db.py` first")
        con = sqlite3.connect(path)
        con.row_factory = sqlite3.Row
        self._load_abilities(con)
        self._load_monsters(con)
        self._load_passives(con)
        con.close()

    # ------------------------------------------------------------------ loading
    def _load_abilities(self, con):
        self.abilities: Dict[int, Ability] = {}
        self._ability_by_key: Dict[str, Ability] = {}
        for r in con.execute("SELECT id, name, effect, rank_normal, rank_yellow, type_group, infusable FROM abilities"):
            a = Ability(r["id"], r["name"], r["effect"], r["rank_normal"], r["rank_yellow"], r["type_group"], bool(r["infusable"]))
            self.abilities[a.id] = a
            self._ability_by_key[_norm(a.name)] = a
        n = max(self.abilities) + 1
        self.type_id: List[int] = [0] * n
        self.rank: List[Optional[int]] = [None] * n
        self.yellow_rank: List[Optional[int]] = [None] * n
        self.compare_rank: List[float] = [0.0] * n
        types: Dict[str, int] = {}
        groups: Dict[str, List[Ability]] = defaultdict(list)
        for a in self.abilities.values():
            self.type_id[a.id] = types.setdefault(a.type_group, len(types))
            self.rank[a.id], self.yellow_rank[a.id] = a.rank, a.yellow_rank
            groups[a.type_group].append(a)
        # Red-lock-only abilities have no rank in the guide. For red-upgrade comparisons they get a rank derived from
        # their name: 'X II' / 'X MAX' sit just above the best ranked ability of the type, plain 'X' just below the lowest
        # (the guide: Sazh's red-locked Feral Speed is upgraded by Feral Speed II). Used only when the type has such a pair.
        for g in groups.values():
            ranked = [a.rank for a in g if a.rank is not None]
            for a in g:
                if a.rank is not None:
                    self.compare_rank[a.id] = float(a.rank)
                    continue
                tier = 2 if a.name.endswith(" MAX") else 1 if a.name.endswith(" II") else 0
                if ranked:
                    self.compare_rank[a.id] = max(ranked) + 0.5 if tier else min(ranked) - 0.5
                else:
                    self.compare_rank[a.id] = 1.0 + tier

    def _load_monsters(self, con):
        loc = defaultdict(list)
        for r in con.execute(
            "SELECT ml.monster_id, l.area || ' ' || l.era || ' AF' AS place FROM monster_locations ml "
            "JOIN locations l ON l.location_id = ml.location_id ORDER BY ml.monster_id, l.location_id"
        ):
            loc[r["monster_id"]].append(r["place"])
        self.monsters: Dict[int, Monster] = {}
        self._monster_by_key: Dict[str, Monster] = {}
        q = (
            "SELECT m.*, r.abbreviation AS role, f.loss_risk FROM monsters m "
            "JOIN roles r ON r.role_id = m.role_id JOIN v_monster_flags f ON f.monster_id = m.monster_id"
        )
        for r in con.execute(q):
            m = Monster(
                r["monster_id"], r["name"], r["role"], r["max_level"], r["tame_rate_pct"],
                bool(r["is_dlc"]), bool(r["is_unique"]), r["unique_basis"], r["max_copies"], r["max_copies_with_dlc"],
                bool(r["is_rare_monster"]), bool(r["is_rift_beast"]), bool(r["is_time_gated"]), r["loss_risk"],
                "; ".join(loc[r["monster_id"]]),
            )
            self.monsters[m.id] = m
            if _norm(m.name) in self._monster_by_key:
                raise AssertionError(f"duplicate monster name {m.name!r}")
            self._monster_by_key[_norm(m.name)] = m

    def _load_passives(self, con):
        """monster id -> list of (learn_level, learn_order, ability_id, is_red_locked), in learning order."""
        self.passives: Dict[int, List[Tuple[int, int, int, bool]]] = defaultdict(list)
        for r in con.execute(
            "SELECT monster_id, ability_id, learn_level, learn_order, is_red_locked FROM monster_passives "
            "ORDER BY monster_id, learn_level, learn_order"
        ):
            self.passives[r["monster_id"]].append((r["learn_level"], r["learn_order"], r["ability_id"], bool(r["is_red_locked"])))
        # who can hand an ability over: ability id -> list of (monster id, learn level); red-locked entries never transfer
        self.sources: Dict[int, List[Tuple[int, int]]] = defaultdict(list)
        self.red_only_sources: Dict[int, List[int]] = defaultdict(list)
        for mid, rows in self.passives.items():
            for lv, _, aid, red in rows:
                (self.red_only_sources[aid].append(mid) if red else self.sources[aid].append((mid, lv)))

    # ------------------------------------------------------------------ lookups
    def ability(self, ref) -> Ability:
        """Resolve an ability by id or by name (case and punctuation are ignored)."""
        if isinstance(ref, Ability):
            return ref
        if isinstance(ref, int):
            return self.abilities[ref]
        a = self._ability_by_key.get(_norm(ref))
        if a is None:
            close = [x.name for k, x in self._ability_by_key.items() if _norm(ref)[:6] in k][:5]
            raise LookupFailed(f"unknown ability {ref!r}" + (f" (did you mean {close}?)" if close else ""))
        return a

    def monster(self, ref: MonsterRef) -> Monster:
        """Resolve a monster by id or by name (case and punctuation are ignored)."""
        if isinstance(ref, Monster):
            return ref
        if isinstance(ref, int):
            return self.monsters[ref]
        m = self._monster_by_key.get(_norm(ref))
        if m is None:
            close = [x.name for k, x in self._monster_by_key.items() if _norm(ref) in k][:5]
            raise LookupFailed(f"unknown monster {ref!r}" + (f" (did you mean {close}?)" if close else ""))
        return m

    # ------------------------------------------------------------------ monster facts
    def learn_level(self, monster_id: int, ability_id: int) -> Optional[int]:
        for lv, _, aid, _red in self.passives.get(monster_id, []):
            if aid == ability_id:
                return lv
        return None

    def next_upgrade_level(self, monster_id: int, ability_id: int) -> Optional[int]:
        """Level at which the monster replaces `ability_id` with another ability of the same type (None = never)."""
        rows = self.passives.get(monster_id, [])
        pos = next((i for i, r in enumerate(rows) if r[2] == ability_id), None)
        if pos is None:
            return None
        for lv, _, aid, _red in rows[pos + 1:]:
            if self.type_id[aid] == self.type_id[ability_id]:
                return lv
        return None

    def red_lock_count(self, monster_id: int, level: int) -> int:
        return sum(1 for lv, _, _, red in self.passives.get(monster_id, []) if red and lv <= level)

    def free_slots(self, monster_id: int, level: int) -> int:
        return 10 - self.red_lock_count(monster_id, level)
