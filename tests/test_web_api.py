"""The JSON API of the web app (ffxiii_infusion/web_api.py) and the build of web/data."""
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ffxiii_infusion import party_conflicts, trace_sequence  # noqa: E402
from ffxiii_infusion.model import Infusion, Instance, Lock  # noqa: E402
from ffxiii_infusion.prefs import make_options, parse_prefs, parse_toml, prefs_of  # noqa: E402
from ffxiii_infusion.web_api import Engine, game_data  # noqa: E402


def slots(states):
    return [[s.ability, int(s.lock)] for s in states]


class WebApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = Engine()
        cls.db = cls.engine.db
        cls.game = game_data(cls.engine.db, cls.engine.planner)

    def monster_json(self, name):
        return next(m for m in self.game["monsters"] if m["name"] == name)

    def test_game_data(self):
        game = self.game
        self.assertEqual((len(game["monsters"]), len(game["abilities"])), (len(self.db.monsters), len(self.db.abilities)))
        json.dumps(game)  # plain JSON
        chocobo = self.monster_json("Chocobo")
        self.assertEqual((chocobo["hold"], chocobo["tame"]), (3, 100))
        # the windows give the same list as the simulator at every level
        sim = self.engine.planner.sim
        for m in game["monsters"][:40]:
            for level in range(1, m["max_level"] + 1):
                window = [s for lv, s in m["windows"] if lv <= level][-1]
                self.assertEqual(window, slots(sim.start_slots(m["id"], level)), (m["name"], level))
        # catching effort without travel: the page adds travel and levelling
        self.assertEqual(self.monster_json("Gancanagh")["catch"], 10.0)
        self.assertTrue(game["types"][game["abilities"][0]["type"]])
        self.assertIn("Archylte Steppe ??? AF", game["areas"])
        self.assertEqual(set(game["default_prefs"]), set(game["builtin_prefs"]))

    def test_plan_request(self):
        db = self.db
        res = self.engine.plan({"target": "Cactuar", "wanted": ["HP +30%", "Strength +35%"], "prefs": {"time_limit": 5}})
        self.assertTrue(res["ok"] and res["plans"])
        json.dumps(res)
        target = Instance(db.monster(res["target"]["monster"]).name, res["target"]["level"])
        inst = lambda x: Instance(db.monsters[x["monster"]].name, x["level"], x["tag"])  # noqa: E731
        for p in res["plans"]:
            self.assertEqual(len(p["steps"]), p["cost"]["infusions"])
            steps = [Infusion(inst(s["donor"]), inst(s["recipient"])) for s in p["steps"]]
            trace = trace_sequence(db, target, steps)
            self.assertEqual(slots(trace.final), p["final"])
            self.assertEqual(party_conflicts(db, target, steps), [])
            # each step: the donor's whole list, what it hands over (no red locks), and the target's list
            for s, st in zip(p["steps"], trace.steps):
                self.assertEqual(s["payload"], slots(st.donor_payload))
                self.assertTrue(all(lock != Lock.RED for _a, lock in s["payload"]))
                self.assertLessEqual({a for a, _l in s["payload"]}, {a for a, _l in s["donor_state"]})
                self.assertEqual(s["after"], slots(st.after))
            self.assertEqual(p["steps"][-1]["target"], p["final"])
            self.assertLessEqual({"HP +30%", "Strength +35%"}, {db.abilities[a].name for a, _l in p["final"]})

    def test_plan_request_workbench_steps(self):
        """A workbench (filter) step: the donor's state is what it received, not its natural list."""
        res = self.engine.plan({"target": "Chocobo", "level": 99, "prefs": {"time_limit": 8, "alternatives": 1},
                                "wanted": ["HP +30%", "Strength +35%", "Resist Physical +36%", "Resist Magic +36%",
                                           "Role Resonance"]})
        self.assertTrue(res["ok"])
        for p in res["plans"]:
            state = {}
            for s in p["steps"]:
                key = (s["donor"]["monster"], s["donor"]["level"], s["donor"]["tag"])
                if key in state:
                    self.assertEqual(s["donor_state"], state.pop(key))
                state[(s["recipient"]["monster"], s["recipient"]["level"], s["recipient"]["tag"])] = s["after"]

    def test_plan_request_errors(self):
        plan = self.engine.plan
        cases = [
            ({"target": "Cactuar", "wanted": ["HP +20%"]}, "unknown ability"),
            ({"target": "Cactuar", "wanted": [], "prefs": {"allow": ["Fencr"]}}, "unknown monster 'Fencr'"),
            ({"target": "Cactuar", "wanted": ["HP +30%"], "prefs": {"max_lvl": 3}}, "unknown preference"),
            ({"target": "Cactuar", "level": 46, "wanted": []}, "level must be 1..45"),
            # the only Strength +35% donors also carry Magic +35%, which would replace the kept Magic +10%
            ({"target": "Gorgonopsid", "level": 20, "wanted": ["Strength +35%", "Magic +10%"]},
             "Tonberry Lv. 24 also hands over Magic +35%, which would replace the wanted Magic +10%"),
        ]
        for req, error in cases:
            res = plan(req)
            self.assertFalse(res["ok"], req)
            self.assertIn(error, res["error"])
        self.assertFalse(json.loads(self.engine.plan_json("{nope"))["ok"])
        nothing = plan({"target": "Cactuar", "wanted": []})
        self.assertTrue(nothing["ok"])
        self.assertEqual(nothing["plans"][0]["steps"], [])

    def test_plan_request_with_a_starting_list(self):
        now = [["Attack: ATB Charge II", 2], ["Magic +35%", 1], ["Chain Bonus Boost II", 1], ["Siphon Boost II", 1],
               ["Feral Speed II", 1], ["HP +30%", 0], ["Role Resonance", 0], ["Resist Physical +36%", 0],
               ["Resist Magic +36%", 0], ["Quick Stagger", 0]]
        ids = [[self.db.ability(a).id, lock] for a, lock in now]
        wanted = [a for a, lock in now[1:-1]] + ["Auto-Bravery"]
        res = self.engine.plan({"target": "RAV Lightning", "level": 13, "wanted": wanted, "start": ids[1:],
                                "prefs": {"time_limit": 5, "alternatives": 1}})
        self.assertTrue(res["ok"] and res["plans"], res.get("error"))
        self.assertEqual(res["start"], ids)  # the red lock is added, the order kept
        p = res["plans"][0]
        self.assertEqual(next(s for s in p["steps"] if s["to_target"])["before"], ids)
        self.assertIn([self.db.ability("Auto-Bravery").id, 0], p["final"])
        cases = [
            ([["HP +30%", 0], ["HP +25%", 0]], "same type"),
            ([["Critical: Haste", 2]], "cannot be red-locked"),
            ([["HP +30%", 7]], "not a valid Lock"),
            ([["HP +30%", None]], ""),
            ([["Nope", 0]], "unknown ability"),
            ("HP +30%", "list of [ability, lock] pairs"),
            ([["HP +30%"]], "list of [ability, lock] pairs"),
        ]
        for start, error in cases:
            with self.subTest(start=start):
                res = self.engine.plan({"target": "RAV Lightning", "level": 13, "wanted": [], "start": start})
                self.assertFalse(res["ok"])
                self.assertIn(error, res["error"])

    def test_prefs_round_trip(self):
        opts = make_options(parse_prefs({"max_level": 0, "min_tame_rate": 0, "allow": ["Fencer"], "time_limit": 12}))
        self.assertEqual((opts.max_donor_level, opts.min_tame_rate, opts.time_limit), (None, None, 12))
        back = prefs_of(opts)
        self.assertEqual((back["max_level"], back["min_tame_rate"], back["allow"]), (0, 0, ["Fencer"]))
        self.assertEqual(prefs_of(make_options(parse_prefs(back))), back)
        # the project's preferences.toml, through the web app's check
        text = (ROOT / "preferences.toml").read_text(encoding="utf-8")
        checked = json.loads(Engine.check_prefs_json(text))
        self.assertTrue(checked["ok"])
        self.assertEqual(checked["prefs"], prefs_of(make_options(parse_toml(text))))
        self.assertFalse(json.loads(Engine.check_prefs_json("max_level = 'x'"))["ok"])

    def test_build_web(self):
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            import build_web
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "images.json").write_text('{"Chocobo": "img/chocobo.webp"}', encoding="utf-8")
            build_web.build(out, ROOT / "preferences.toml")
            game = json.loads((out / "data" / "game.json").read_text(encoding="utf-8"))
            self.assertEqual(next(m for m in game["monsters"] if m["name"] == "Chocobo")["image"], "img/chocobo.webp")
            with zipfile.ZipFile(out / "data" / "engine.zip") as z:
                names = set(z.namelist())
            self.assertLessEqual({"ffxiii_infusion/web_api.py", "ffxiii_infusion/planner.py", "data/infusion.db",
                                  "preferences.toml"}, names)
            for logo in ("logo.svg", "logo-banner.svg"):  # Pages publishes only web/
                self.assertEqual((out / "data" / logo).read_bytes(), (ROOT / "logo" / logo).read_bytes())
            (out / "images.json").write_text('{"Chocobbo": "x.png"}', encoding="utf-8")
            with self.assertRaises(SystemExit):
                build_web.build(out, ROOT / "preferences.toml")


if __name__ == "__main__":
    unittest.main()
