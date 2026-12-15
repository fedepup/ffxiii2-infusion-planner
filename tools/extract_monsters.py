"""Extract the Tameable Monster List ([MLTameV]) of the FFXIII-2 Monster Infusion FAQ into normalized CSV tables.

    python tools/extract_monsters.py [docs/guide_full.txt] [--out data]

Reads   docs/guide_full.txt     (the guide as plain text; default path)
        data/abilities.csv      (to resolve passive ability names to ability ids)
Writes  <out>/*.csv             (one CSV per table; <out> defaults to data/)

Everything that is not copied verbatim from the guide (typo fixes, id assignment, flags) is done here. No
third-party dependency.
"""
import argparse
import collections
import csv
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
GUIDE = ROOT / "docs" / "guide_full.txt"
OUT = DATA  # overridden by --out


def check(condition, message="") -> None:
    """A sanity check on what was read from the guide (unlike assert, it also runs under python -O)."""
    if not condition:
        raise ValueError(f"guide check failed{': ' if message != '' else ''}{message}")

# ----------------------------------------------------------------------------------------------------------------
# 1. Read the guide and cut the monster blocks
# ----------------------------------------------------------------------------------------------------------------
KEY = re.compile(
    r"^\s*(Name|Role|Location|Max Level|Speed|Tame Rate|Growth|Immune|Resistant|Halved|Weak|Constellation|"
    r"Feral Link|Description|Type|Effect|Damage Modifier|Charge Time|PS3 Combo|PSN Combo|Xbox 360 Combo|"
    r"Default Passive|Default Skill|Special Notes)-*:\s*(.*)$"
)
LVKEY = re.compile(r"^\s*Lvl?\.\s*(\d+)\s+(Skill|Passive)-*:\s*(.*)$")  # the guide sometimes writes "Lvl."
RIGHT = re.compile(r"(Minimum|Maximum|Manimum) Base (HP|Strength|Magic)-*:\s*([\d,]+)")  # "Manimum" = guide typo


def read_lines(path):
    return [line.rstrip() for line in Path(path).read_text(encoding="utf-8").splitlines()]


def find_section(L, title, must_follow=None):
    for i, l in enumerate(L):
        if title in l and l.strip().startswith("| |"):
            if must_follow is None or any(must_follow in x for x in L[i:i + 12]):
                return i
    raise ValueError(f"section not found: {title}")


def monster_blocks(L):
    s = find_section(L, "Tameable Monster List - [MLTameV]", must_follow="widget624")
    e = find_section(L[s + 1:], "Special Monsters - [SpecMon]") + s + 1
    out, cur = [], None
    for l in L[s:e]:
        m = re.match(r"^(DLC )?MONSTER (\d+)\s*$", l.strip())
        if m:
            cur = dict(dlc=bool(m.group(1)), num=int(m.group(2)), lines=[])
            out.append(cur)
        elif cur is not None and l.strip() and not set(l.strip()) <= set(".+-|~o ") and not l.strip().startswith("|"):
            cur["lines"].append(l)
    return out


def parse_block(b):
    d = dict(dlc=b["dlc"], num=b["num"], f=collections.OrderedDict(), stats={}, entries=[])
    cur = None
    for line in b["lines"]:
        for m in RIGHT.finditer(line):
            kind = {"Minimum": "min", "Maximum": "max", "Manimum": "max"}[m.group(1)]
            d["stats"][f"{kind}_{m.group(2).lower()}"] = int(m.group(3).replace(",", ""))
        left = RIGHT.sub("", line).rstrip()
        if not left.strip():
            continue
        m = LVKEY.match(left)
        if m:
            ent = dict(level=int(m.group(1)), kind=m.group(2).lower(), raw=m.group(3).strip())
            d["entries"].append(ent)
            cur = ("e", ent)
            continue
        m = KEY.match(left)
        if m:
            k, v = m.group(1), m.group(2).strip()
            if k in ("Default Passive", "Default Skill"):
                ent = dict(level=0, kind=k.split()[1].lower(), raw=v)
                d["entries"].append(ent)
                cur = ("e", ent)
            else:
                d["f"].setdefault(k, []).append(v)
                cur = ("f", k)
            continue
        if cur is None:
            raise ValueError(f"orphan line in monster {b['num']}: {line!r}")
        if cur[0] == "f":
            d["f"][cur[1]].append(left.strip())
        else:
            cur[1]["raw"] += " " + left.strip()
    return d


# ----------------------------------------------------------------------------------------------------------------
# 2. Normalisation helpers
# ----------------------------------------------------------------------------------------------------------------
def ws(s):
    return re.sub(r"\s+", " ", s).strip()


def key(s):
    return re.sub(r"[^a-z0-9+%]", "", s.lower())


AREA_FIX = {"Archlyte Steppe": "Archylte Steppe", "Archylte Steppes": "Archylte Steppe",
            "Bresha Ruina": "Bresha Ruins", "Yaschaf Massif": "Yaschas Massif"}
GROWTH_FIX = {"Early Peeker": "Early Peaker"}
SKILL_FIX = {"Medigaurd": "Mediguard"}
ROLE_ABBR = {"Commando": "COM", "Ravager": "RAV", "Sentinel": "SEN", "Saboteur": "SAB", "Synergist": "SYN", "Medic": "MED"}
AFFINITY_CATEGORY = {"Fire": "element", "Ice": "element", "Lightning": "element", "Wind": "element",
                     "Physical": "damage_type", "Magic": "damage_type",
                     "Poison": "ailment", "Wound": "ailment", "Pain": "ailment", "Fog": "ailment",
                     "All Elements": "group", "All Ailments": "group"}
ZONES = ["Plains of Eternity", "Grave Ridge", "Stonestump Wastelands", "Clearwater Marshes", "Sanctorium"]


def parse_locations(raw):
    """'Augusta Tower 200/300 AF' -> [('Augusta Tower', '200', 0), ('Augusta Tower', '300', 0)]"""
    raw = ws(raw)
    dlc = 1 if "(DLC)" in raw else 0
    raw = raw.replace("(DLC)", "").strip()
    m = re.match(r"^(.+?)\s+AF\s+\?\?\?$", raw) or re.match(r"^(.+?)\s+([0-9X?/]+)\s+AF$", raw)
    if not m:
        raise ValueError(f"unparsed location: {raw!r}")
    area = AREA_FIX.get(m.group(1), m.group(1))
    eras = ["???"] if m.re.pattern.endswith(r"\?\?\?$") else m.group(2).split("/")
    return [(area, e, dlc) for e in eras]


def parse_tame(raw):
    raw = ws(raw)
    if raw.lower() == "n/a":
        return None, None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)%", raw)
    return (float(m.group(1)), None) if m else (None, raw)


def parse_speed(raw):
    raw = ws(raw)
    if re.fullmatch(r"\d+", raw):
        return int(raw), None
    return None, (None if raw.upper() == "N/A" else raw)


def parse_charge(raw):
    m = re.fullmatch(r"(\d+):(\d{2})", ws(raw))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def na(v):
    v = ws(v)
    return None if v.upper() in ("N/A", "") else v


# Copy limits stated in section 06 "The Taming Lowdown". name -> (max, max with Perpetual Battlefield DLC)
COPY_LIMITS = {}
for n in ("Leyak", "Rangda", "Cactuarama", "Cactuarina", "Nanochu", "Chichu"):
    COPY_LIMITS[n] = (1, 2, "Second copy only if the first one was obtained as a Valfodr drop (Perpetual Battlefield DLC).")
for n in ("Gigantuar", "Twilight Odin"):
    COPY_LIMITS[n] = (1, 1, "Only one at a time, even with the DLC.")
for n in ("Golden Chocobo", "Silver Chocobo"):
    COPY_LIMITS[n] = (3, 4, "Limited to three; four with the DLC if a Valfodr drop is obtained before the Moogle-related one.")
for n in ("Chocobo", "Red Chocobo", "Blue Chocobo", "Green Chocobo", "Purple Chocobo", "Black Chocobo", "White Chocobo"):
    COPY_LIMITS[n] = (3, 3, "Up to three of each colour. The guide lists Yellow; the plain 'Chocobo' entry is assumed to be the yellow one.")
# DLC monsters with no tame rate and no battle: not stated by the guide, flagged conservatively
INFERRED_UNIQUE = {("Sazh", "Serendipity"), ("COM Lightning", "Valhalla")}
# Special Notes saying a monster can only be fought again by closing the Time Gate and replaying the area (few spawns per
# visit, e.g. Academia 500 AF's Xolotl, or Rift Beasts once the story is over). Cactuarina's "base of the Time Gate" is a place.
TIME_GATED = re.compile(r"close the (?:relevant )?Time Gates?", re.I)


def write_csv(name, fields, rows):
    with open(OUT / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(fields)
        for r in rows:
            w.writerow(["" if v is None else v for v in r])
    print(f"  {name}.csv: {len(rows)} rows")


# ----------------------------------------------------------------------------------------------------------------
# 3. Main
# ----------------------------------------------------------------------------------------------------------------
def main(guide_path=GUIDE):
    L = read_lines(guide_path)
    monsters = [parse_block(b) for b in monster_blocks(L)]
    check(len(monsters) == 164, len(monsters))

    # abilities already in the database
    with open(DATA / "abilities.csv", newline="", encoding="utf-8") as f:
        abil = {key(r["name"]): r for r in csv.DictReader(f)}
    check(len(abil) == 152)

    # ---- ids ---------------------------------------------------------------------------------------------------
    for m in monsters:
        m["id"] = m["num"] if not m["dlc"] else 152 + m["num"]
        m["name"] = ws(" ".join(m["f"]["Name"]))
        m["ref"] = ("DLC MONSTER %03d" if m["dlc"] else "MONSTER %03d") % m["num"]
    by_name = collections.defaultdict(list)
    for m in monsters:
        by_name[m["name"]].append(m)
    # A name shared by several entries (only 'Lightning') gets its role as prefix, as the guide's build sections do:
    # 'COM Lightning' (Valhalla) and 'RAV Lightning' (Coliseum).
    for name, group in list(by_name.items()):
        if len(group) > 1:
            for m in group:
                m["name"] = f"{ROLE_ABBR[ws(' '.join(m['f']['Role']))]} {name}"
            del by_name[name]
            for m in group:
                by_name[m["name"]].append(m)
    check(all(len(g) == 1 for g in by_name.values()), "monster names must be unique")

    # ---- lookup tables -----------------------------------------------------------------------------------------
    roles = sorted({ws(" ".join(m["f"]["Role"])) for m in monsters}, key=list(ROLE_ABBR).index)
    role_id = {r: i for i, r in enumerate(roles, 1)}
    growth_names = sorted({GROWTH_FIX.get(ws(" ".join(m["f"]["Growth"])), ws(" ".join(m["f"]["Growth"]))) for m in monsters})
    growth_id = {g: i for i, g in enumerate(growth_names, 1)}

    loc_rows, loc_id = [], {}
    for m in monsters:
        m["locs"] = []
        for raw in m["f"]["Location"]:
            for area, era, dlc in parse_locations(raw):
                if (area, era) not in loc_id:
                    loc_id[(area, era)] = len(loc_id) + 1
                    loc_rows.append((loc_id[(area, era)], area, era, dlc))
                if loc_id[(area, era)] not in m["locs"]:
                    m["locs"].append(loc_id[(area, era)])

    const_names = sorted({c.strip() for m in monsters for c in re.split(r",", " ".join(m["f"]["Constellation"])) if c.strip()})
    const_id = {c: i for i, c in enumerate(const_names, 1)}

    aff_names = sorted({t.strip() for m in monsters for k in ("Immune", "Resistant", "Halved", "Weak")
                        for t in re.split(r",", " ".join(m["f"][k])) if na(t)})
    check(set(aff_names) <= set(AFFINITY_CATEGORY), set(aff_names) - set(AFFINITY_CATEGORY))
    aff_id = {a: i for i, a in enumerate(aff_names, 1)}

    # ---- feral links: details differ per monster even when the name is shared -> 1:1 table keyed by monster ----------
    fl_rows = []
    for m in monsters:
        g = lambda k, m=m: ws(" ".join(m["f"][k]))  # noqa: E731
        dm = re.match(r"([\d.]+)\s*(.*)$", g("Damage Modifier"))
        combos = "PS3 Combo" if "PS3 Combo" in m["f"] else "PSN Combo"
        fl_rows.append((m["id"], g("Feral Link"), g("Description"), g("Type"), g("Effect"),
                        float(dm.group(1)) if dm else None, (dm.group(2).strip("() ") or None) if dm else None,
                        parse_charge(g("Charge Time")), na(g(combos)), na(g("Xbox 360 Combo"))))

    # ---- habitats from the special notes -------------------------------------------------------------------------
    zone_id = {z: i for i, z in enumerate(ZONES, 1)}
    for m in monsters:
        note = ws(" ".join(m["f"].get("Special Notes", [])))
        m["note"] = note or None
        found = re.findall(r"Found in (Sunny|Cloudy|Rainy) Weather;\s*(" + "|".join(ZONES) + ")", note)
        check(len(found) == note.count("Found in"), (m["name"], note))
        m["habitats"] = sorted(set((zone_id[z], w) for w, z in found))
        m["rare"] = int("is a rare monster" in note)
        m["rift"] = int("Rift Beast" in note)

    # ---- special monsters (section 08) and Valfodr drops (section 05) ---------------------------------------------
    special = {}
    for l in L:
        m = re.search(r"(Moogle Throw|Treasure|Green Stones|Quest Boss)\s*-+\s*MONSTER (\d+)\s*$", l)
        if m and "---" in l:
            special[int(m.group(2))] = m.group(1)
    check(len(special) == 10, special)
    drops = []
    for i, l in enumerate(L):
        m = re.match(r"^Valfodr\s+Lv\.\s*(\d+)", l)
        if m:
            seg = " ".join(L[i + 1:i + 6])
            for kind, rate, name in re.findall(r"(Normal|Rare) Drop-*:\s*(\d+)%\s*-\s*([A-Za-z ]+?)(?=\s+(?:Normal|Rare) Drop|\s+\.{5}|$)", seg):
                drops.append((int(m.group(1)), kind.lower(), float(rate), name.strip()))
    check(len(drops) == 10, drops)
    drop_rows = []
    for lv, kind, rate, name in drops:
        check(len(by_name[name]) == 1, name)
        drop_rows.append((lv, kind, by_name[name][0]["id"], rate))
    check({r[2] for r in drop_rows} == {m["id"] for m in monsters if not m["dlc"] and m["num"] in special})

    # ---- passives and skills -------------------------------------------------------------------------------------
    skill_names, skill_id = {}, {}
    pas_rows, skl_rows, problems = [], [], []
    for m in monsters:
        po = so = 0
        seen = set()
        for e in m["entries"]:
            raw = ws(e["raw"])
            rl = int(raw.endswith("(RL)"))
            name = re.sub(r"\s*\(RL\)$", "", raw).strip()
            if e["kind"] == "passive":
                a = abil.get(key(name))
                if a is None:
                    problems.append(f"{m['name']}: unknown passive {name!r}")
                    continue
                if int(a["infusable"]) == 0 and not rl:
                    problems.append(f"{m['name']}: red-lock-only ability {a['name']} not marked RL")
                if a["id"] in seen:
                    problems.append(f"{m['name']}: duplicate passive {a['name']}")
                    continue
                seen.add(a["id"])
                po += 1
                pas_rows.append((m["id"], int(a["id"]), e["level"], po, rl))
            else:
                if rl:
                    problems.append(f"{m['name']}: skill marked RL {name!r}")
                name = SKILL_FIX.get(name, name)
                k = key(name)
                if k not in skill_id:
                    skill_id[k] = len(skill_id) + 1
                    skill_names[skill_id[k]] = name
                so += 1
                skl_rows.append((m["id"], skill_id[k], e["level"], so))
    print("extraction problems:", problems or "none")
    if problems:
        raise SystemExit(1)

    # ---- monsters ------------------------------------------------------------------------------------------------
    mon_rows = []
    for m in monsters:
        g = lambda k, m=m: ws(" ".join(m["f"][k]))  # noqa: E731
        tame, tame_note = parse_tame(g("Tame Rate"))
        speed, speed_note = parse_speed(g("Speed"))
        st = m["stats"]
        check(len(st) == 6, (m["name"], st))
        is_special = (not m["dlc"]) and m["num"] in special
        first_area = parse_locations(m["f"]["Location"][0])[0][0]
        inferred = m["dlc"] and tame is None and (m["name"], first_area) in INFERRED_UNIQUE
        lim = COPY_LIMITS.get(m["name"]) if not m["dlc"] else None
        mon_rows.append((
            m["id"], m["ref"], m["name"], int(m["dlc"]),
            role_id[g("Role")], growth_id[GROWTH_FIX.get(g("Growth"), g("Growth"))],
            int(g("Max Level")), speed, speed_note, tame, tame_note,
            st["min_hp"], st["max_hp"], st["min_strength"], st["max_strength"], st["min_magic"], st["max_magic"],
            int(is_special or inferred),
            "guide section 08 (Special Monsters)" if is_special else ("inferred: DLC monster with no tame rate" if inferred else None),
            special.get(m["num"]) if not m["dlc"] else None,
            lim[0] if lim else None, lim[1] if lim else None, lim[2] if lim else None,
            m["rare"], m["rift"], int(bool(TIME_GATED.search(m["note"] or ""))), m["note"],
        ))
    check(sum(r[17] for r in mon_rows) == 12)  # 10 special monsters + 2 inferred DLC ones
    check(sum(r[25] for r in mon_rows) == 11, [r[2] for r in mon_rows if r[25]])  # 7 Academia monsters + 4 Rift Beasts

    # ---- write ---------------------------------------------------------------------------------------------------
    print("writing CSVs to", OUT)
    write_csv("roles", ["role_id", "name", "abbreviation"], [(role_id[r], r, ROLE_ABBR[r]) for r in roles])
    write_csv("growth_types", ["growth_id", "name"], [(i, n) for n, i in growth_id.items()])
    write_csv("locations", ["location_id", "area", "era", "is_dlc"], loc_rows)
    write_csv("constellations", ["constellation_id", "name"], [(i, n) for n, i in const_id.items()])
    write_csv("affinity_targets", ["target_id", "name", "category"], [(i, n, AFFINITY_CATEGORY[n]) for n, i in aff_id.items()])
    write_csv("habitat_zones", ["zone_id", "name"], [(i, z) for z, i in zone_id.items()])
    write_csv("monster_feral_links", ["monster_id", "name", "description", "damage_type", "effect", "damage_modifier",
                                      "damage_modifier_note", "charge_time_s", "ps3_combo", "xbox360_combo"], fl_rows)
    write_csv("skills", ["skill_id", "name"], sorted(skill_names.items()))
    write_csv("monsters", ["monster_id", "guide_ref", "name", "is_dlc", "role_id", "growth_id",
                           "max_level", "speed", "speed_note", "tame_rate_pct", "tame_rate_note",
                           "base_hp_min", "base_hp_max", "base_strength_min", "base_strength_max",
                           "base_magic_min", "base_magic_max", "is_unique", "unique_basis", "acquisition_method",
                           "max_copies", "max_copies_with_dlc", "copy_limit_note", "is_rare_monster", "is_rift_beast",
                           "is_time_gated", "notes"], mon_rows)
    write_csv("monster_locations", ["monster_id", "location_id"], [(m["id"], l) for m in monsters for l in m["locs"]])
    write_csv("monster_habitats", ["monster_id", "zone_id", "weather"], [(m["id"], z, w) for m in monsters for z, w in m["habitats"]])
    write_csv("monster_constellations", ["monster_id", "constellation_id"],
              [(m["id"], const_id[c.strip()]) for m in monsters for c in re.split(",", " ".join(m["f"]["Constellation"])) if c.strip()])
    write_csv("monster_affinities", ["monster_id", "kind", "target_id"],
              [(m["id"], k.lower(), aff_id[t.strip()]) for m in monsters for k in ("Immune", "Resistant", "Halved", "Weak")
               for t in re.split(",", " ".join(m["f"][k])) if na(t)])
    write_csv("monster_passives", ["monster_id", "ability_id", "learn_level", "learn_order", "is_red_locked"], pas_rows)
    write_csv("monster_skills", ["monster_id", "skill_id", "learn_level", "learn_order"], skl_rows)
    write_csv("valfodr_drops", ["valfodr_level", "drop_type", "monster_id", "drop_rate_pct"], drop_rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("guide", nargs="?", default=GUIDE, help="the guide as plain text (default: docs/guide_full.txt)")
    ap.add_argument("--out", type=Path, default=DATA, help="output folder for the CSVs (default: data/)")
    args = ap.parse_args()
    OUT = args.out
    OUT.mkdir(parents=True, exist_ok=True)
    main(args.guide)
