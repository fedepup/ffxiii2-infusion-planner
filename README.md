<p align="center">
  <img src="logo/logo-banner.png" alt="FFXIII-2 Infusion Planner" width="600">
</p>

# FFXIII-2 Infusion Planner

Plan monster infusions for *Final Fantasy XIII-2*. Choose a monster and the passive abilities you want it to end
with; the planner tells you which monsters to catch, at which level, and in which order to infuse them. It prefers
plans that are quick to play.

- **Web app:** [fedepup.github.io/ffxiii2-infusion-planner/](https://fedepup.github.io/ffxiii2-infusion-planner/) runs in the browser on desktop and mobile, with nothing to
  install.
- **Command line:** Python 3.11 or newer, no other dependencies.

## What it does

- **Simulates the infusion rules:** ranks, yellow and red locks, the 10-slot limit, same-type upgrades, and which of
  two abilities of equal rank stays.
- **Searches for the best plan,** by one of two measures:
  - fewest infusions;
  - least effort: an estimate of game time from tame rates, rare monsters, Time Gate replays, levelling and travel.
- **Lets you set limits:** avoid donors above a level, low tame rates and time-gated monsters, or exclude monsters
  entirely. It also respects the rule that you can hold only one of each monster at a time.
- **Shows every step:** the passive list of each monster before and after each infusion.
- **Checks a process typed by hand,** for example one copied from a guide, step by step.

## Web app

1. Choose the monster and its level (the maximum by default). The table fills with the abilities it already has.
   If the monster was infused before, press **Custom start…** and enter its current list as the game shows it,
   ticking **YL** for the yellow-locked abilities: the plan then starts from that list.
2. Set the final abilities: ✎ picks the ability for a row, ✕ empties a row (an empty row accepts anything). Click an
   ability or a monster name for its details: rank, effect, which monsters hand it over, tame rate, locations.
3. Press **Generate**. Browse the plans and step through them: each step shows the monster infused, the recipient's
   list and the target's list.
4. **Preferences** holds the same settings as `preferences.toml`, saved in your browser. You can download them as a
   file or load one.

The planner runs in your browser through [Pyodide](https://pyodide.org) (Python compiled to WebAssembly). The first
visit downloads about 6 MB, which the browser then caches. Nothing is sent to a server. The search is about 3 times
slower than on the command line, so raise the time limit in the preferences for long lists.

## Command line

Run from the repository folder:

```sh
python -m ffxiii_infusion plan "Chichu" --level 70 --want "HP +30%" "Strength +35%" "Resist Physical +36%"
python -m ffxiii_infusion plan "Chichu" --want-file wanted.txt --alternatives 5 -v
python -m ffxiii_infusion plan "Chichu" --level 40 --start-file now.txt --want-file wanted.txt   # infused before
python -m ffxiii_infusion trace "Chichu" --level 70 steps.txt     # lines like "Lv. 19 Mud Frog <-- Lv. 24 Tonberry"
python -m ffxiii_infusion monster "Forked Cat" --level 54
python -m ffxiii_infusion sources "Role Resonance"
```

Ability and monster names ignore case and punctuation (`"hp +30%"` works). `python -m ffxiii_infusion plan --help`
lists every option.

For a monster that was infused before, `--start-file` (or `--start`) gives its current list, top to bottom as the
game shows it, one ability per line: `Magic +35% (YL)` is yellow-locked, `HP +30% (8)` or `HP +30%` is not, and the
red locks of its level are added if you leave them out. The "Result:" lines of a plan can be pasted as they are.
`trace` accepts the same options.

`plan` reads [preferences.toml](preferences.toml), which sets the objective, the monster limits, the monsters to
allow or exclude, carriers, home areas, and the search time. Command line flags override it.

## How it works

Every candidate step is simulated with the game's rules, and every plan returned is replayed once more from the
start before it is shown. The search works in two stages:

1. A fast constructive pass delivers the wanted abilities one by one or in batches, using a workbench monster that
   filters out unwanted abilities. It finds good plans in seconds.
2. A* searches then look for shorter or cheaper plans, and alternatives. When the time limit allows, they prove the
   best plan optimal.

Effort is a rough estimate of game time:
- catching: 100 / tame rate, ×3 for rare monsters, ×2 for Rift Beasts, ×4 for monsters fought again only by closing
  the Time Gate, ×5 for DLC monsters;
- levelling: 2 + (level / 10)²;
- travel: a fixed cost for monsters outside your home areas.

## Project layout

| Path | Contents |
|---|---|
| `ffxiii_infusion/` | the Python package: rules, simulator, planner, command line, web API |
| `web/` | the web app (static files) |
| `data/` | the CSV files (the editable source) and `infusion.db` built from them |
| `tools/` | extraction from the guide, web build, guide comparison |
| `tests/` | the test suite |
| `build_db.py`, `infusion_db.py` | database build and query helpers |

## Development

```sh
python -m pip install -r requirements-dev.txt
python -m pytest              # about 2 minutes
ruff check .                  # pyflakes, bugbear and bandit security rules (pyproject.toml)
python build_db.py            # rebuild data/infusion.db from data/*.csv
python tools/build_web.py && python -m http.server -d web 8000    # web app at http://localhost:8000
```

The CSV files were extracted from the guide with `tools/extract_monsters.py` and `tools/extract_builds.py`. The guide
is not in this repository (see below); [docs/README.md](docs/README.md) explains how to get it and run the
extraction again.

### Publishing the web app

In the repository's settings, under Pages, set the source to **GitHub Actions**. Every push to `main` then builds and
publishes the web app (`.github/workflows/pages.yml`). Tests and lint run on every push and pull request
(`.github/workflows/tests.yml`).

Every monster has a picture slot, which shows its initials until a picture is set.
To add pictures, create `web/images.json`, mapping monster names to picture paths (relative to `web/`) or URLs, for example `{"Chocobo": "img/chocobo.webp"}`, then run `python tools/build_web.py`.

## Data and credits

The monster and ability data and the recommended builds come from the **Monster Infusion FAQ** (version 2.10) for
Final Fantasy XIII-2 by **sakurayule, BMSirius and Taly932**, published on [GameFAQs](https://gamefaqs.gamespot.com/xbox360/619314-final-fantasy-xiii-2/faqs/63731).
All credit for that research goes to them. Their guide may not be re-hosted, so it is not included here: read it on
GameFAQs.

Final Fantasy XIII-2 and all related names and game content are trademarks and/or copyrights of Square Enix Co., Ltd.
This is an unofficial, non-commercial fan project, not affiliated with or endorsed by Square Enix.
The license of this repository applies only to the original source code, not to any Square Enix content.

## License

The code is released under the [MIT License](LICENSE).
The license covers this repository's code.
It grants no rights over the game or the guide.
