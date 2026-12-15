"""Build data/infusion.db (SQLite) from the CSV files in data/.

The CSVs are the editable source of truth; the database is regenerated from them:

    python build_db.py

Pipeline:  docs/guide_full.txt --tools/extract_monsters.py--> data/*.csv --build_db.py--> data/infusion.db
(data/abilities.csv is maintained by hand)

Query helpers: infusion_db.py
"""
import csv
import sqlite3
from pathlib import Path

ROOT = Path(__file__).parent
DATA = ROOT / "data"
DB_PATH = DATA / "infusion.db"

SCHEMA = """
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------- lookup tables
CREATE TABLE roles (
    role_id      INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,
    abbreviation TEXT NOT NULL UNIQUE
);
CREATE TABLE growth_types (
    growth_id INTEGER PRIMARY KEY,
    name      TEXT NOT NULL UNIQUE
);
CREATE TABLE locations (            -- one row per (area, era): 'Augusta Tower 200/300 AF' = two rows
    location_id INTEGER PRIMARY KEY,
    area        TEXT NOT NULL,
    era         TEXT NOT NULL,      -- kept as text: '010', '01X', '4XX', '???'
    is_dlc      INTEGER NOT NULL CHECK (is_dlc IN (0, 1)),
    UNIQUE (area, era)
);
CREATE TABLE constellations (
    constellation_id INTEGER PRIMARY KEY,
    name             TEXT NOT NULL UNIQUE
);
CREATE TABLE affinity_targets (
    target_id INTEGER PRIMARY KEY,
    name      TEXT NOT NULL UNIQUE,
    category  TEXT NOT NULL CHECK (category IN ('element', 'damage_type', 'ailment', 'group'))
);
CREATE TABLE habitat_zones (
    zone_id INTEGER PRIMARY KEY,
    name    TEXT NOT NULL UNIQUE
);
CREATE TABLE skills (               -- command abilities (role abilities and special attacks)
    skill_id INTEGER PRIMARY KEY,
    name     TEXT NOT NULL UNIQUE
);

-- ---------------------------------------------------------------- abilities (passive)
CREATE TABLE abilities (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    effect      TEXT,
    rank_normal INTEGER CHECK (rank_normal BETWEEN 1 AND 9),
    rank_yellow INTEGER CHECK (rank_yellow BETWEEN 10 AND 18),   -- always rank_normal + 9 (kept on request)
    type_group  TEXT NOT NULL,      -- "Same Type" family used by the yellow lock rules (derived, see docs)
    infusable   INTEGER NOT NULL CHECK (infusable IN (0, 1)),
    notes       TEXT,
    CHECK ((infusable = 1) = (rank_normal IS NOT NULL AND rank_yellow IS NOT NULL)),
    CHECK (rank_yellow IS NULL OR rank_yellow = rank_normal + 9)
);
CREATE INDEX idx_abilities_type_group ON abilities (type_group);

-- ---------------------------------------------------------------- monsters
CREATE TABLE monsters (
    monster_id          INTEGER PRIMARY KEY,         -- 1-152 = guide number; 153-164 = DLC monsters
    guide_ref           TEXT NOT NULL UNIQUE,        -- 'MONSTER 129' / 'DLC MONSTER 007'
    name                TEXT NOT NULL UNIQUE,        -- the two guide entries called 'Lightning' are 'COM Lightning' / 'RAV Lightning'
    is_dlc              INTEGER NOT NULL CHECK (is_dlc IN (0, 1)),
    role_id             INTEGER NOT NULL REFERENCES roles (role_id),
    growth_id           INTEGER NOT NULL REFERENCES growth_types (growth_id),
    max_level           INTEGER NOT NULL,
    speed               INTEGER,
    speed_note          TEXT,
    tame_rate_pct       REAL CHECK (tame_rate_pct BETWEEN 0 AND 100),   -- NULL = N/A or variable (see tame_rate_note)
    tame_rate_note      TEXT,
    base_hp_min         INTEGER NOT NULL,
    base_hp_max         INTEGER NOT NULL,
    base_strength_min   INTEGER NOT NULL,
    base_strength_max   INTEGER NOT NULL,
    base_magic_min      INTEGER NOT NULL,
    base_magic_max      INTEGER NOT NULL,
    is_unique           INTEGER NOT NULL CHECK (is_unique IN (0, 1)),   -- infusing it can lose it for good
    unique_basis        TEXT,
    acquisition_method  TEXT CHECK (acquisition_method IN ('Moogle Throw', 'Treasure', 'Green Stones', 'Quest Boss')),
    max_copies          INTEGER,                     -- NULL = no limit mentioned by the guide
    max_copies_with_dlc INTEGER,
    copy_limit_note     TEXT,
    is_rare_monster     INTEGER NOT NULL CHECK (is_rare_monster IN (0, 1)),
    is_rift_beast       INTEGER NOT NULL CHECK (is_rift_beast IN (0, 1)),
    is_time_gated       INTEGER NOT NULL CHECK (is_time_gated IN (0, 1)),  -- re-fought only by closing the Time Gate
    notes               TEXT,
    CHECK ((is_unique = 1) = (unique_basis IS NOT NULL))
);

CREATE TABLE monster_feral_links (  -- 1:1 with monsters: details differ per monster even when the name is shared
    monster_id           INTEGER PRIMARY KEY REFERENCES monsters (monster_id),
    name                 TEXT NOT NULL,
    description          TEXT,
    damage_type          TEXT,
    effect               TEXT,
    damage_modifier      REAL,
    damage_modifier_note TEXT,
    charge_time_s        INTEGER,
    ps3_combo            TEXT,
    xbox360_combo        TEXT
);

-- ---------------------------------------------------------------- many-to-many / child tables
CREATE TABLE monster_locations (
    monster_id  INTEGER NOT NULL REFERENCES monsters (monster_id),
    location_id INTEGER NOT NULL REFERENCES locations (location_id),
    PRIMARY KEY (monster_id, location_id)
);
CREATE TABLE monster_habitats (     -- wild spawn conditions from the notes ('Found in Rainy Weather; Clearwater Marshes')
    monster_id INTEGER NOT NULL REFERENCES monsters (monster_id),
    zone_id    INTEGER NOT NULL REFERENCES habitat_zones (zone_id),
    weather    TEXT NOT NULL CHECK (weather IN ('Sunny', 'Cloudy', 'Rainy')),
    PRIMARY KEY (monster_id, zone_id, weather)
);
CREATE TABLE monster_constellations (
    monster_id       INTEGER NOT NULL REFERENCES monsters (monster_id),
    constellation_id INTEGER NOT NULL REFERENCES constellations (constellation_id),
    PRIMARY KEY (monster_id, constellation_id)
);
CREATE TABLE monster_affinities (
    monster_id INTEGER NOT NULL REFERENCES monsters (monster_id),
    kind       TEXT NOT NULL CHECK (kind IN ('immune', 'resistant', 'halved', 'weak')),
    target_id  INTEGER NOT NULL REFERENCES affinity_targets (target_id),
    PRIMARY KEY (monster_id, kind, target_id)
);
CREATE TABLE monster_passives (     -- the core table: which monster learns which passive, at which level
    monster_id    INTEGER NOT NULL REFERENCES monsters (monster_id),
    ability_id    INTEGER NOT NULL REFERENCES abilities (id),
    learn_level   INTEGER NOT NULL CHECK (learn_level >= 0),            -- 0 = default (known from the start)
    learn_order   INTEGER NOT NULL,                                     -- order of appearance in the guide
    is_red_locked INTEGER NOT NULL CHECK (is_red_locked IN (0, 1)),
    PRIMARY KEY (monster_id, ability_id),
    UNIQUE (monster_id, learn_order)
);
CREATE INDEX idx_monster_passives_ability ON monster_passives (ability_id);
CREATE TABLE monster_skills (
    monster_id  INTEGER NOT NULL REFERENCES monsters (monster_id),
    skill_id    INTEGER NOT NULL REFERENCES skills (skill_id),
    learn_level INTEGER NOT NULL CHECK (learn_level >= 0),              -- 0 = default
    learn_order INTEGER NOT NULL,
    PRIMARY KEY (monster_id, skill_id),
    UNIQUE (monster_id, learn_order)
);
CREATE INDEX idx_monster_skills_skill ON monster_skills (skill_id);
CREATE TABLE valfodr_drops (        -- Perpetual Battlefield DLC: Valfodr forms and what they drop
    valfodr_level INTEGER NOT NULL,
    drop_type     TEXT NOT NULL CHECK (drop_type IN ('normal', 'rare')),
    monster_id    INTEGER NOT NULL UNIQUE REFERENCES monsters (monster_id),
    drop_rate_pct REAL NOT NULL,
    PRIMARY KEY (valfodr_level, drop_type)
);

-- ---------------------------------------------------------------- views
-- Every passive of every monster, readable.
CREATE VIEW v_monster_passives AS
SELECT m.monster_id, m.name AS monster, r.abbreviation AS role,
       a.id AS ability_id, a.name AS ability, a.type_group, a.rank_normal, a.rank_yellow,
       mp.learn_level, mp.learn_order, mp.is_red_locked
FROM monster_passives mp
JOIN monsters  m ON m.monster_id = mp.monster_id
JOIN roles     r ON r.role_id    = m.role_id
JOIN abilities a ON a.id         = mp.ability_id;

-- Loss-risk flags: what happens if this monster is consumed by an infusion.
CREATE VIEW v_monster_flags AS
SELECT m.monster_id, m.name AS monster, m.is_dlc, m.is_unique, m.unique_basis,
       m.acquisition_method, m.max_copies, m.max_copies_with_dlc,
       (SELECT group_concat('Valfodr Lv. ' || d.valfodr_level || ' ' || d.drop_type || ' drop (' || d.drop_rate_pct || '%)')
          FROM valfodr_drops d WHERE d.monster_id = m.monster_id) AS valfodr_drop,
       CASE
         WHEN m.is_unique = 1 AND EXISTS (SELECT 1 FROM valfodr_drops d WHERE d.monster_id = m.monster_id)
              THEN 'UNIQUE - re-obtainable only as a Valfodr drop (Perpetual Battlefield DLC)'
         WHEN m.is_unique = 1 THEN 'UNIQUE - no way to re-obtain it is stated by the guide'
         WHEN m.max_copies IS NOT NULL THEN 'LIMITED - at most ' || m.max_copies || ' copies'
         ELSE 'farmable'
       END AS loss_risk
FROM monsters m;

-- QUERY 1: which monsters have a given ability, from which level, plus where to find them and the loss risk.
CREATE VIEW v_ability_sources AS
SELECT p.ability_id, p.ability, p.rank_normal, p.type_group,
       p.monster_id, p.monster, p.role, p.learn_level, p.is_red_locked,
       m.max_level, m.tame_rate_pct, m.is_rare_monster, m.is_rift_beast, m.is_time_gated,
       f.loss_risk,
       (SELECT group_concat(l.area || ' ' || l.era || ' AF', '; ')
          FROM monster_locations ml JOIN locations l ON l.location_id = ml.location_id
         WHERE ml.monster_id = p.monster_id) AS locations
FROM v_monster_passives p
JOIN monsters m       ON m.monster_id = p.monster_id
JOIN v_monster_flags f ON f.monster_id = p.monster_id;

-- QUERY 2 (raw form): the other passives a monster has already learned when it learns a given ability.
-- Same-type upgrades are NOT collapsed here (HP +10% is still listed next to HP +25%);
-- use infusion_db.passives_at_level() for the effective list.
CREATE VIEW v_ability_context AS
SELECT p1.monster_id, p1.monster,
       p1.ability AS ability, p1.learn_level AS learn_level,
       p2.ability AS other_ability, p2.learn_level AS other_learn_level, p2.is_red_locked AS other_is_red_locked
FROM v_monster_passives p1
JOIN v_monster_passives p2
  ON p2.monster_id = p1.monster_id
 AND p2.ability_id <> p1.ability_id
 AND p2.learn_level <= p1.learn_level;
"""

LOAD_ORDER = [
    "roles", "growth_types", "locations", "constellations", "affinity_targets", "habitat_zones", "skills",
    "abilities", "monsters", "monster_feral_links", "monster_locations", "monster_habitats",
    "monster_constellations", "monster_affinities", "monster_passives", "monster_skills", "valfodr_drops",
]


def load_csv(con, table):
    """Insert data/<table>.csv into the table. Table and column names cannot be passed as SQL parameters, so they
    are checked against the schema (LOAD_ORDER and the table's own columns) before they go into the statement."""
    if table not in LOAD_ORDER:
        raise ValueError(f"unknown table {table!r}")
    with open(DATA / f"{table}.csv", newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader)
        rows = [[(v if v != "" else None) for v in r] for r in reader]
    columns = {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}
    unknown = [c for c in header if c not in columns]
    if unknown:
        raise ValueError(f"{table}.csv: columns not in the schema: {unknown}")
    names = ", ".join(f'"{c}"' for c in header)
    marks = ", ".join("?" * len(header))
    # identifiers checked above; the values go in as parameters
    con.executemany(f'INSERT INTO "{table}" ({names}) VALUES ({marks})', rows)  # noqa: S608
    return len(rows)


def build(con) -> dict:
    """Create the tables, load the CSVs and check the result; returns the row count of each table."""
    con.executescript(SCHEMA)
    counts = {t: load_csv(con, t) for t in LOAD_ORDER}
    con.commit()
    problems = []
    bad = con.execute("PRAGMA foreign_key_check").fetchall()
    if bad:
        problems.append(f"foreign key violations: {bad[:5]}")
    integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        problems.append(f"integrity check: {integrity}")
    if problems:
        raise ValueError("; ".join(problems))
    return counts


def main():
    # build next to the database and replace it only when everything checks out: a failed build keeps the old one
    tmp = DB_PATH.with_name(DB_PATH.name + ".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    try:
        counts = build(con)
        n_unique = con.execute("SELECT COUNT(*) FROM monsters WHERE is_unique = 1").fetchone()[0]
    except Exception as e:
        con.close()
        tmp.unlink(missing_ok=True)
        raise SystemExit(f"{DB_PATH.name} not built: {e}") from e
    con.close()
    tmp.replace(DB_PATH)

    print(f"{DB_PATH.name} built ({len(counts)} tables)")
    for t in LOAD_ORDER:
        print(f"  {t:24s} {counts[t]:5d} rows")
    print(f"flagged unique monsters: {n_unique}")


if __name__ == "__main__":
    main()
