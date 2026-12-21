"""Plain data types shared by every module of the package."""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import NamedTuple, Optional, Union

MAX_PASSIVES = 10


class Lock(IntEnum):
    NONE = 0
    YELLOW = 1
    RED = 2


class Slot(NamedTuple):
    """One passive ability held by a monster.

    `seq` is the age of the slot inside its monster: bigger = newer (a lock change counts as new). Among unlocked
    abilities of equal rank the newest one is listed first, and the oldest is the first to be dropped on overflow;
    yellow locks of equal rank are listed oldest first.
    """

    ability: int  # abilities.id
    lock: int  # Lock
    seq: int


@dataclass(frozen=True)
class Ability:
    id: int
    name: str
    effect: Optional[str]
    rank: Optional[int]  # None for red-lock-only abilities
    yellow_rank: Optional[int]  # rank + 9
    type_group: str  # "Same Type" family
    infusable: bool


@dataclass(frozen=True)
class Monster:
    id: int
    name: str
    role: str  # COM / RAV / SEN / SAB / SYN / MED
    max_level: int
    tame_rate_pct: Optional[float]
    is_dlc: bool
    is_unique: bool
    unique_basis: Optional[str]
    max_copies: Optional[int]
    max_copies_with_dlc: Optional[int]
    is_rare: bool
    is_rift_beast: bool
    is_time_gated: bool  # re-fought only by closing the Time Gate and replaying the area (guide's Special Notes)
    loss_risk: str
    locations: str

    @property
    def label(self) -> str:
        return self.name

    def hold_limit(self, valfodr_dlc: bool = False) -> int:
        """How many can be in the party at once: one of each monster (guide, "The Taming Lowdown"), except the
        Chocobos (three; Golden and Silver four with the DLC) and six special monsters (two with the DLC)."""
        return (self.max_copies_with_dlc if valfodr_dlc and self.max_copies_with_dlc else self.max_copies) or 1


MonsterRef = Union[int, str]  # id or name


@dataclass(frozen=True)
class Instance:
    """A concrete monster in an infusion process: which monster, brought to which level.

    `tag` tells apart two copies of the same monster at the same level (for example two Mud Frogs used as filters).
    Without a tag, equal (monster, level) pairs are the same copy.
    """

    monster: MonsterRef
    level: int
    tag: str = ""


@dataclass(frozen=True)
class Infusion:
    """One step of an infusion process: `donor` is consumed and its passives go into `recipient`."""

    donor: Instance
    recipient: Instance
