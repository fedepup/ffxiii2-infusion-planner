"""Extract the 48 recommended builds ([TTBLDnn], [NMBLDnn], [DLBLDnn]) of the guide into a JSON test fixture.

    python tools/extract_builds.py [docs/guide_full.txt] [--out tests/guide_builds.json]

Each build holds the final passive list printed by the guide and the "Infuse in this order" steps. The fixture is
used by tests/test_guide_builds.py: replaying the steps must give the same set of abilities as the guide's list.

The guide prints base ranks even where the ability ends up yellow-locked, so only the ability names are compared;
the marks are kept in the fixture for reference.

Format notes:
  - a step can list alternative donors ("Lv. 36 Thermadon or Lv. 29 Narasimha"): `donors` holds all of them;
  - a step can be limited to one variant of the build ("(only for Strength build)"): `only_for` = "Strength";
    a final entry like "Strength +35% (7) or Magic +35% (7)" gets `options` = ["Strength +35%", "Magic +35%"];
  - "(learn ...)" notes, possibly wrapped onto the next line, go to `learn`;
  - the two guide monsters called "Lightning" are named by role ("COM Lightning" / "RAV Lightning") as in the database.
"""
import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUIDE = ROOT / "docs" / "guide_full.txt"
OUT = ROOT / "tests" / "guide_builds.json"

STEP = re.compile(r"^\s*(?:\d+\)\s*)?Lv\.\s*(\d+(?:/\d+)?)\s+(.+?)\s*<--\s*(.+?)\s*$")
DONOR = re.compile(r"Lv\.\s*(\d+(?:/\d+)?)\s+(.+?)\s*(?=\s+or\s+Lv\.|$)")
PASSIVE = re.compile(r"^\s*(\d+)\)\s+(.+?)\s*\((YL|RL|\d)\)\s*$")
NOTE = re.compile(r"\s*\(([^)]*)\)?\s*$")  # trailing "(...)" note; the closing paren may be on the next line
CONT = re.compile(r"\s{3,}([^()]+)\)\s*$")  # "Lv. 19 Fencer       Blindside)": end of a note wrapped from the line above
ROLE_ABBR = {"Commando": "COM", "Ravager": "RAV", "Sentinel": "SEN", "Saboteur": "SAB", "Synergist": "SYN", "Medic": "MED"}
DUPLICATE_NAMES = {"Lightning"}


def check(condition, message="") -> None:
    """A sanity check on what was read from the guide (unlike assert, it also runs under python -O)."""
    if not condition:
        raise ValueError(f"guide check failed{': ' if message != '' else ''}{message}")


def lvl(text):
    """Gilgamesh is written 'Lv. 09/13'; the last number is used."""
    return int(text.split("/")[-1])


def parse_build(blk):
    tag = blk[0].strip()
    name = re.match(r"^Monster-+:\s*(.+)$", blk[1].strip()).group(1).strip()
    role = re.match(r"^Monster Role-+:\s*(.+)$", blk[2].strip()).group(1).strip()

    def fix(n):
        return f"{ROLE_ABBR[role]} {n}" if n in DUPLICATE_NAMES else n

    k = next(i for i, l in enumerate(blk) if l.strip().startswith("The Build"))
    final = []
    for l in blk[k + 1:]:
        m = PASSIVE.match(l)
        if m:
            text = m.group(2)
            options = [re.sub(r"\s*\((?:YL|RL|\d)\)$", "", o).strip() for o in text.split(" or ")]
            entry = {"ability": options[0], "mark": m.group(3)}
            if len(options) > 1:
                entry["options"] = options
            final.append(entry)
        elif final:
            break
    io = next(i for i, l in enumerate(blk) if l.strip().startswith("Infuse in this order"))
    steps = []
    for l in blk[io + 1:]:
        m = STEP.match(l)
        if not m:
            break
        rest = m.group(3)
        cont = CONT.search(rest)
        if cont and steps and steps[-1]["learn"] and steps[-1]["learn"].endswith(","):
            steps[-1]["learn"] += " " + cont.group(1).strip()
            rest = rest[: cont.start()].strip()
        learn = only_for = None
        note = NOTE.search(rest)
        if note:
            text = note.group(1).strip()
            rest = rest[: note.start()].strip()
            if text.startswith("learn"):
                learn = text
            else:
                v = re.fullmatch(r"only for (\w+) build", text)
                if not v:
                    raise ValueError(f"{tag}: unknown note {text!r}")
                only_for = v.group(1)
        donors = [{"level": lvl(a), "name": fix(b.strip())} for a, b in DONOR.findall(rest)]
        step = {"recipient": {"level": lvl(m.group(1)), "name": fix(m.group(2).strip())}, "donors": donors, "learn": learn}
        if only_for:
            step["only_for"] = only_for
        steps.append(step)
    remaining = any(l.strip().startswith("Remaining") for l in blk[k:io])
    return {"tag": tag, "header": fix(name), "final": final, "steps": steps, "has_remaining_slots": remaining}


def main(path=GUIDE, out=OUT):
    L = [line.rstrip() for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    idx = [i for i, l in enumerate(L) if re.match(r"^\[(TTBLD|NMBLD|DLBLD)\d+\]\s*$", l.strip())]
    builds = []
    for n, i in enumerate(idx):
        j = idx[n + 1] if n + 1 < len(idx) else len(L)
        b = parse_build(L[i:j])
        b["target"] = b["steps"][-1]["recipient"]  # the last recipient is the monster being built
        builds.append(b)
    check(len(builds) == 48, len(builds))
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(builds, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(builds)} builds -> {out}")
    for b in builds:
        print(f"  {b['tag']} {b['header']:24s} target Lv.{b['target']['level']:02d} {b['target']['name']:20s} "
              f"{len(b['final'])} passives, {len(b['steps'])} steps")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("guide", nargs="?", default=GUIDE, help="the guide as plain text (default: docs/guide_full.txt)")
    ap.add_argument("--out", type=Path, default=OUT, help="output JSON (default: tests/guide_builds.json)")
    a = ap.parse_args()
    main(a.guide, a.out)
