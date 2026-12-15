"""Build the data files of the web app (web/), which GitHub Pages serves as a static site.

    python tools/build_web.py            # writes web/data/game.json and web/data/engine.zip
    python -m http.server -d web 8000    # then open http://localhost:8000

web/data/game.json   monsters, abilities, passive lists at each level, default preferences (shown without Python)
web/data/engine.zip  the ffxiii_infusion package, data/infusion.db and preferences.toml, unpacked by web/worker.js
                     into Pyodide (Python compiled to WebAssembly), which runs the planner in the browser
web/images.json      optional: {"Monster name": "picture URL or path relative to web/"}; copied into game.json
web/data/logo*.svg   copies of logo/logo.svg and logo/logo-banner.svg (Pages publishes only web/)
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ffxiii_infusion import Database, Planner  # noqa: E402
from ffxiii_infusion.db import DEFAULT_DB  # noqa: E402
from ffxiii_infusion.prefs import DEFAULT_PREFS  # noqa: E402
from ffxiii_infusion.web_api import game_data  # noqa: E402

LOGOS = ("logo.svg", "logo-banner.svg")  # in logo/
FIXED_TIME = (2020, 1, 1, 0, 0, 0)  # same zip bytes for the same files (no spurious changes)


def build(out: Path, prefs: Path) -> None:
    data = out / "data"
    data.mkdir(parents=True, exist_ok=True)
    images_file = out / "images.json"
    images = json.loads(images_file.read_text(encoding="utf-8")) if images_file.exists() else {}
    db = Database(DEFAULT_DB)
    game = game_data(db, Planner(db), DEFAULT_DB, prefs, images)
    unknown = sorted(set(images) - {m["name"] for m in game["monsters"]})
    if unknown:
        raise SystemExit(f"{images_file}: unknown monsters {unknown}")
    (data / "game.json").write_text(json.dumps(game, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")

    files = sorted((ROOT / "ffxiii_infusion").glob("*.py"))
    with zipfile.ZipFile(data / "engine.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.writestr(zipfile.ZipInfo(f"ffxiii_infusion/{f.name}", FIXED_TIME), f.read_bytes(), zipfile.ZIP_DEFLATED)
        z.writestr(zipfile.ZipInfo("data/infusion.db", FIXED_TIME), DEFAULT_DB.read_bytes(), zipfile.ZIP_DEFLATED)
        if prefs.exists():
            z.writestr(zipfile.ZipInfo("preferences.toml", FIXED_TIME), prefs.read_bytes(), zipfile.ZIP_DEFLATED)
    for name in LOGOS:
        shutil.copyfile(ROOT / "logo" / name, data / name)
    sizes = {p.name: p.stat().st_size // 1024 for p in (data / "game.json", data / "engine.zip")}
    print(f"wrote {data}: " + ", ".join(f"{k} {v} KB" for k, v in sizes.items())
          + f"; {len(game['monsters'])} monsters, {len(game['abilities'])} abilities, {len(images)} pictures")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "web", help="web app folder (default: web/)")
    ap.add_argument("--prefs", type=Path, default=DEFAULT_PREFS,
                    help="preferences file giving the page's default preferences (default: preferences.toml)")
    a = ap.parse_args()
    build(a.out, a.prefs)


if __name__ == "__main__":
    main()
