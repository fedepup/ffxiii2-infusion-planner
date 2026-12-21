"""Tests of the infusion planner and of the command line front end.

    python -m pytest tests/test_planner.py

Every plan the planner returns has already been replayed step by step with the simulator (Planner refuses plans whose
replay does not reach the wanted list); these tests check it again from the outside, and compare plan lengths with the
guide's recommended builds on a few fast cases. Tests about plan length use SHORTEST (fewest infusions, no monster
filters); the defaults (least effort, filters on) have tests of their own.
"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ffxiii_infusion import (Database, Infusion, Instance, ListError, Lock, Options, Planner,  # noqa: E402
                             PlanningError, party_conflicts, trace_sequence)
from ffxiii_infusion.cli import main  # noqa: E402
from ffxiii_infusion.planner import _Context, cost_key  # noqa: E402
from ffxiii_infusion.prefs import load_prefs, make_options  # noqa: E402

# the planner as it was before the effort objective: fewest infusions, every monster allowed
SHORTEST = dict(objective="infusions", max_donor_level=None, min_tame_rate=None, avoid_time_gated=False)

BUILDS = {b["tag"].strip("[]"): b for b in json.loads((Path(__file__).parent / "guide_builds.json").read_text("utf-8"))}

# a RAV Lightning infused in game (tests/test_guide_builds.py: test_equal_yellow_locks_in_lock_order), as listed
RAV_NOW = [("Attack: ATB Charge II", Lock.RED), ("Magic +35%", Lock.YELLOW), ("Chain Bonus Boost II", Lock.YELLOW),
           ("Siphon Boost II", Lock.YELLOW), ("Feral Speed II", Lock.YELLOW), ("HP +30%", Lock.NONE),
           ("Role Resonance", Lock.NONE), ("Resist Physical +36%", Lock.NONE), ("Resist Magic +36%", Lock.NONE),
           ("Quick Stagger", Lock.NONE)]

CHICHU = ["HP +30%", "Strength +35%", "Resist Physical +36%", "Resist Magic +36%", "Role Resonance", "Feral Speed II",
          "Siphon Boost II", "Chain Bonus Boost II", "Attack: ATB Charge II", "Pack Mentality"]


def guide_request(db, tag):
    """(target id, level, wanted, options, guide length) for a guide build."""
    b = BUILDS[tag]
    variant = "Strength" if any(s.get("only_for") for s in b["steps"]) else None
    steps = [s for s in b["steps"] if s.get("only_for") in (None, variant)]
    wanted = [next(o for o in p["options"] if o.startswith(variant)) if "options" in p else p["ability"] for p in b["final"]]
    target = db.monster(b["target"]["name"])
    donors = [db.monster(s["donors"][0]["name"]) for s in steps]
    opts = dict(allow_unique=any(m.is_unique for m in donors if m.id != target.id), allow_dlc=any(m.is_dlc for m in donors),
                **SHORTEST)
    return target.id, b["target"]["level"], wanted, opts, len(steps)


class PlannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = Database()
        cls.planner = Planner(cls.db)

    def names(self, slots):
        return {self.db.abilities[s.ability].name for s in slots}

    def check_plan(self, res, wanted):
        self.assertTrue(res.plans, res.note)
        for plan in res.plans:
            again = trace_sequence(self.db, plan.target, plan.steps)
            self.assertTrue(set(wanted) <= self.names(again.final), plan.steps)
            self.assertEqual(plan.cost.infusions, len(plan.steps))
            self.assertFalse(again.leftovers)
            self.assertEqual(party_conflicts(self.db, plan.target, plan.steps), [], plan.steps)

    def test_chichu_walkthrough_build_is_shorter_than_the_guide(self):
        # section 09 / TTBLD02: the guide needs 8 infusions; 6 are enough and the search proves it
        res = self.planner.plan("Chichu", 70, CHICHU, Options(alternatives=2, time_limit=30, **SHORTEST))
        self.check_plan(res, CHICHU)
        self.assertEqual(res.plans[0].cost.infusions, 6)
        self.assertTrue(res.optimal)
        self.assertEqual(res.lower_bound, 5)

    def test_black_chocobo_needs_the_right_order(self):
        # TTBLD07 (guide: 9). The rank-6 junk of Clematis must arrive before the clean rank-6 donors (the newest of
        # equal ranks stays): the constructive phase finds 8 within seconds
        tid, lv, wanted, extra, guide = guide_request(self.db, "TTBLD07")
        res = self.planner.plan(tid, lv, wanted, Options(alternatives=1, time_limit=8, **extra))
        self.check_plan(res, wanted)
        self.assertLessEqual(res.plans[0].cost.infusions, 8)
        self.assertLess(res.plans[0].cost.infusions, guide)

    def test_valfodr_needs_a_workbench(self):
        # DLBLD07: rank-9 and rank-8 junk sit above everything, so all ten abilities must be locked and the last ones
        # must arrive locked on a workbench to push the junk out (no direct delivery can)
        tid, lv, wanted, extra, guide = guide_request(self.db, "DLBLD07")
        res = self.planner.plan(tid, lv, wanted, Options(alternatives=1, time_limit=10, **extra))
        self.check_plan(res, wanted)
        plan = res.plans[0]
        self.assertLessEqual(plan.cost.infusions, guide)
        self.assertIn("workbench", [role for _i, _w, role in plan.monsters])
        self.assertTrue(all(s.lock in (Lock.YELLOW, Lock.RED) for s in plan.final))

    def test_fast_guide_builds_are_matched_or_beaten(self):
        for tag in ["TTBLD08", "TTBLD10", "TTBLD11", "DLBLD09", "NMBLD10", "NMBLD12", "NMBLD19"]:
            with self.subTest(tag):
                tid, lv, wanted, extra, guide = guide_request(self.db, tag)
                res = self.planner.plan(tid, lv, wanted, Options(alternatives=1, time_limit=10, **extra))
                self.check_plan(res, wanted)
                self.assertLessEqual(res.plans[0].cost.infusions, guide)

    def test_exact_result(self):
        # five abilities on a ten-slot target: no overflow ever happens, so every donor must be clean
        wanted = ["Attack: ATB Charge II", "Strength +25%", "Feral Speed II", "Pack Mentality", "HP +30%"]
        res = self.planner.plan("Chichu", 70, wanted, Options(exact=True, alternatives=1, time_limit=10, **SHORTEST))
        self.check_plan(res, wanted)
        self.assertEqual(self.names(res.plans[0].final), set(wanted))

    def test_exact_result_impossible_with_junk_and_free_slots(self):
        tid, lv, wanted, extra, _guide = guide_request(self.db, "TTBLD08")
        with self.assertRaises(PlanningError) as cm:
            self.planner.plan(tid, lv, wanted[:-2], Options(exact=True, time_limit=5, **extra))
        self.assertIn("exact result impossible", str(cm.exception))

    def test_alternatives_use_different_monsters(self):
        res = self.planner.plan("Chichu", 70, CHICHU, Options(alternatives=3, slack=1, time_limit=30, **SHORTEST))
        self.check_plan(res, CHICHU)
        sigs = [sorted((w.monster.id, w.level) for _i, w, _r in p.monsters) for p in res.plans]
        self.assertEqual(len(sigs), len({tuple(s) for s in sigs}))
        keys = [cost_key(p.cost, "infusions") for p in res.plans]
        self.assertEqual(keys, sorted(keys))

    def test_focused_sources(self):
        # the obvious donor only: Yeoman for Attack: ATB Charge II, Forked Cat (and Lucidon) for HP +30%
        ctx = _Context(self.planner, "Black Chocobo", 99, ["Attack: ATB Charge II", "HP +30%"], Options(**SHORTEST), None)
        donors = lambda i: {ctx.windows[w].monster.name for w in ctx.sources[i]}
        self.assertEqual(donors(0), {"Yeoman"})
        self.assertIn("Forked Cat", donors(1))
        self.assertNotIn("Pulse Gladiator", donors(1))
        # wide keeps every Pareto-optimal donor (Yeoman alone dominates the other Attack: ATB Charge II donors now that
        # levelling costs (level / 10)^2, so look at Resist Magic +36%)
        ctx = _Context(self.planner, "Black Chocobo", 99, ["Resist Magic +36%"], Options(**SHORTEST), None)
        self.assertEqual(ctx.sources, [ctx.sources_wide[0][: len(ctx.sources[0])]])
        self.assertGreater(len(ctx.sources_wide[0]), len(ctx.sources[0]))
        wide = _Context(self.planner, "Black Chocobo", 99, ["Resist Magic +36%"], Options(focus=False, **SHORTEST), None)
        self.assertEqual(wide.sources, wide.sources_wide)

    def test_excluded_monster_is_not_used(self):
        res = self.planner.plan("Black Chocobo", 99, ["Attack: ATB Charge II"],
                                Options(exclude=["Yeoman"], alternatives=1, time_limit=10))
        self.check_plan(res, ["Attack: ATB Charge II"])
        self.assertNotIn("Yeoman", {w.monster.name for _i, w, _r in res.plans[0].monsters})

    # ---- monster filters and the effort objective
    def window_names(self, ctx):
        return {w.monster.name for w in ctx.windows}

    def test_filters_drop_hard_monsters(self):
        ctx = _Context(self.planner, "Chichu", 70, CHICHU, Options(), None)
        for w in ctx.windows:
            m = w.monster
            with self.subTest(f"{m.name} Lv. {w.level}"):
                self.assertLessEqual(w.level, 60)
                self.assertFalse(m.is_time_gated)
                self.assertTrue(m.tame_rate_pct is None or m.tame_rate_pct >= 10)
        self.assertEqual(ctx.rescued, {})
        loose = _Context(self.planner, "Chichu", 70, CHICHU, Options(**SHORTEST), None)
        self.assertTrue({"Xolotl", "Pulse Gladiator", "Fencer"} <= self.window_names(loose))

    def test_allow_and_exclude(self):
        allowed = _Context(self.planner, "Chichu", 70, CHICHU, Options(allow=["Fencer", "Xolotl"]), None)
        self.assertTrue({"Fencer", "Xolotl"} <= self.window_names(allowed))
        both = _Context(self.planner, "Chichu", 70, CHICHU, Options(allow=["Fencer"], exclude=["Fencer"]), None)
        self.assertNotIn("Fencer", self.window_names(both))

    def test_only_source_is_used_despite_the_filters(self):
        # Tezcatlipoca (tame rate 3%, time-gated) is the only monster that hands over Auto-Tetradefense
        res = self.planner.plan("Black Chocobo", 99, ["Auto-Tetradefense"], Options(alternatives=1, time_limit=10))
        self.check_plan(res, ["Auto-Tetradefense"])
        plan = res.plans[0]
        self.assertIn("Tezcatlipoca", {w.monster.name for _i, w, _r in plan.monsters})
        self.assertTrue(any(w.startswith("Tezcatlipoca Lv. 60 (tame rate 3%, re-fought only by closing the Time Gate)")
                            and "Auto-Tetradefense" in w for w in plan.warnings), plan.warnings)

    def test_effort_objective_trades_infusions_for_easier_monsters(self):
        # without filters the shortest Chichu build needs Lv. 70 Pulse Gladiator and time-gated Xolotl; the effort
        # objective prefers a longer plan with easy monsters
        loose = dict(max_donor_level=None, min_tame_rate=None, avoid_time_gated=False)
        short = self.planner.plan("Chichu", 70, CHICHU, Options(objective="infusions", alternatives=1, time_limit=10,
                                                                **loose)).plans[0]
        cheap = self.planner.plan("Chichu", 70, CHICHU, Options(objective="effort", alternatives=1, time_limit=20,
                                                                **loose))
        self.check_plan(cheap, CHICHU)
        self.assertLess(cheap.plans[0].cost.effort, short.cost.effort)
        self.assertGreaterEqual(cheap.plans[0].cost.infusions, short.cost.infusions)
        self.assertEqual(cheap.stats["objective"], "effort")

    def test_workbench_batch_like_the_guide(self):
        # NMBLD02: five donors into a Lv. 19 Mud Frog (five red locks) flush their junk there; one infusion then
        # hands the five abilities to the target. Within the default filters this is the cheapest way.
        tid, lv, wanted, extra, guide = guide_request(self.db, "NMBLD02")
        res = self.planner.plan(tid, lv, wanted, Options(alternatives=1, time_limit=8, allow=["Fencer"]))
        self.check_plan(res, wanted)
        plan = res.plans[0]
        self.assertLessEqual(plan.cost.infusions, guide)
        self.assertIn("workbench", [role for _i, _w, role in plan.monsters])

    # ---- one of each monster in the party at a time
    def test_party_rule(self):
        yeoman, chocobo = self.db.monster("Yeoman"), self.db.monster("Chocobo")
        self.assertEqual(yeoman.hold_limit(), 1)
        self.assertEqual(chocobo.hold_limit(), 3)
        bad = [Infusion(Instance("Ceratoraptor", 2), Instance("Yeoman", 1, "1")),
               Infusion(Instance("Yeoman", 1, "2"), Instance("Yeoman", 1, "1")),
               Infusion(Instance("Yeoman", 1, "1"), Instance("Cactuar", 45))]
        self.assertEqual(len(party_conflicts(self.db, Instance("Cactuar", 45), bad)), 1)
        good = [Infusion(Instance("Yeoman", 1, "1"), Instance("Chocobo", 1)),
                Infusion(Instance("Yeoman", 1, "2"), Instance("Chocobo", 1)),  # the first Yeoman is gone by now
                Infusion(Instance("Chocobo", 1), Instance("Cactuar", 45))]
        self.assertEqual(party_conflicts(self.db, Instance("Cactuar", 45), good), [])
        # the guide's own processes never need two of one monster at once
        for tag, b in BUILDS.items():
            seq = [Infusion(Instance(st["donors"][0]["name"], st["donors"][0]["level"]),
                            Instance(st["recipient"]["name"], st["recipient"]["level"])) for st in b["steps"]
                   if st.get("only_for") in (None, "Strength")]
            with self.subTest(tag):
                self.assertEqual(party_conflicts(self.db, Instance(b["target"]["name"], b["target"]["level"]), seq), [])
        ctx = _Context(self.planner, "Cactuar", 45, ["Attack: ATB Charge II"], Options(), None)
        self.assertFalse(ctx.can_hold((ctx.tm.id, yeoman.id), yeoman.id))
        self.assertTrue(ctx.can_hold((ctx.tm.id, chocobo.id), chocobo.id))
        self.assertFalse(ctx.can_hold((ctx.tm.id,), ctx.tm.id))  # no second Cactuar while building one

    def test_effort_model(self):
        # Gancanagh Lv. 1 (tame 10%, Archylte Steppe, no levelling) beats White Chocobo Lv. 7 (Oerba 300 AF) and
        # Lancer Lv. 12 (Vile Peaks 200 AF), whose 15% tame rate alone would make them look cheaper
        o = Options()
        effort = lambda name, lv, opts=o: Planner.window_effort(self.db.monster(name), lv, opts)
        self.assertEqual(effort("Gancanagh", 1), 10.0)
        self.assertLess(effort("Gancanagh", 1), effort("White Chocobo", 7))
        self.assertLess(effort("Gancanagh", 1), effort("Lancer", 12))
        nowhere = Options(home_areas=())  # tame rate alone: White Chocobo's 15% wins
        self.assertGreater(effort("Gancanagh", 1, nowhere), effort("White Chocobo", 7, nowhere))
        self.assertEqual(Planner.level_effort(1), 0.0)
        self.assertEqual(Planner.level_effort(20), 6.0)
        ctx = _Context(self.planner, "Chichu", 70, ["Feral Speed II"], o, None)
        self.assertEqual([ctx.windows[w].monster.name for w in ctx.sources[0]], ["Gancanagh"])
        self.assertTrue(Planner.is_home(self.db.monster("Goblin"), Options(home_areas=["archylte steppe"])))
        with self.assertRaises(PlanningError) as cm:
            _Context(self.planner, "Chichu", 70, ["Feral Speed II"], Options(home_areas=["Archylte Step 500 AF"]), None)
        self.assertIn("unknown home area", str(cm.exception))

    def test_carriers(self):
        ctx = _Context(self.planner, "Cactuar", 45, ["Attack: ATB Charge II"], Options(carriers=["Goblin"]), None)
        first = ctx.windows[ctx.carriers[0]]
        self.assertEqual((first.monster.name, first.level, first.payload), ("Goblin", 1, ()))
        self.assertIn("Chocobo", {ctx.windows[w].monster.name for w in ctx.carriers})  # the cheapest empty one
        with self.assertRaises(PlanningError) as cm:
            _Context(self.planner, "Cactuar", 45, ["Attack: ATB Charge II"], Options(carriers=["Gancanagh"]), None)
        self.assertIn("cannot be a carrier", str(cm.exception))

    def test_request_errors(self):
        cases = [
            (["Strength +35%", "Strength +25%"], "same type"),
            (["Weak Spot"], "red-lock only"),
            (["HP +30%"] * 1 + ["Strength +35%", "Magic +35%", "Resist Physical +36%", "Resist Magic +36%",
                                  "Role Resonance", "Feral Speed II", "Siphon Boost II", "Chain Bonus Boost II",
                                  "Attack: ATB Charge II", "Quick Stagger"], "free slot"),
        ]
        for wanted, msg in cases:
            with self.subTest(msg):
                with self.assertRaises(PlanningError) as cm:
                    self.planner.plan("Chichu", 70, wanted, Options(time_limit=5))
                self.assertIn(msg, str(cm.exception))
        with self.subTest("blocked by a red lock"):
            with self.assertRaises(PlanningError) as cm:
                self.planner.plan("Chocobo", 99, ["Critical: Power Surge"], Options(time_limit=5))  # II is red
            self.assertIn("blocked", str(cm.exception))
        with self.subTest("nothing to do"):
            res = self.planner.plan("Chichu", 70, ["Pack Mentality"], Options(time_limit=5))
            self.assertEqual(res.plans[0].cost.infusions, 0)
        with self.subTest("already red-locked"):
            res = self.planner.plan("Chocobo", 90, ["Critical: Power Surge"], Options(time_limit=5))
            self.assertEqual(res.plans[0].cost.infusions, 0)


class StartListTests(unittest.TestCase):
    """A custom starting list: the target was infused before."""

    @classmethod
    def setUpClass(cls):
        cls.db = Database()
        cls.planner = Planner(cls.db)
        cls.sim = cls.planner.sim
        cls.rav = cls.db.monster("RAV Lightning").id

    def listed(self, slots):
        return [(self.db.abilities[s.ability].name, Lock(s.lock)) for s in slots]

    def test_list_as_shown_in_game(self):
        self.assertEqual(self.listed(self.sim.listed_slots(self.rav, 13, RAV_NOW)), RAV_NOW)
        # red locks of the level are added; equal ranks keep the listed order (yellow and unlocked alike)
        rows = [("Feral Speed II", Lock.YELLOW), ("Siphon Boost II", Lock.YELLOW), ("Quick Stagger", Lock.NONE),
                ("HP +25%", Lock.NONE)]
        self.assertEqual(self.listed(self.sim.listed_slots(self.rav, 13, rows)), [("Attack: ATB Charge II", Lock.RED)] + rows)
        # a red lock that an earlier infusion upgraded (Koboldroid Yin's red Strength +25%); a lower tier is refused
        yin = self.db.monster("Koboldroid Yin").id
        self.assertIn(("Strength +25%", Lock.RED), self.listed(self.sim.start_slots(yin, 40)))
        got = self.listed(self.sim.listed_slots(yin, 40, [("Strength +35%", Lock.RED)]))
        self.assertIn(("Strength +35%", Lock.RED), got)
        self.assertNotIn(("Strength +25%", Lock.RED), got)
        with self.assertRaisesRegex(ListError, "cannot be red-locked"):
            self.sim.listed_slots(yin, 40, [("Strength +16%", Lock.RED)])

    def test_impossible_lists_are_refused(self):
        many = ["HP +30%", "Role Resonance", "Quick Stagger", "Magic +35%", "Strength +35%", "Resist Magic +36%",
                "Resist Physical +36%", "Auto-Haste", "Auto-Bravery", "Auto-Faith"]
        cases = [
            ([("HP +30%", Lock.NONE), ("HP +25%", Lock.YELLOW)], "same type"),
            ([("Critical: Haste", Lock.RED)], "cannot be red-locked"),
            ([("Attack: ATB Charge II", Lock.NONE)], "holds red-locked Attack: ATB Charge II"),
            ([("Perpetual Poison", Lock.NONE)], "red-lock only"),
            ([(a, Lock.NONE) for a in many], "only 9 free slots"),
        ]
        for rows, error in cases:
            with self.subTest(rows=rows):
                with self.assertRaisesRegex(ListError, error):
                    self.sim.listed_slots(self.rav, 13, rows)

    def test_plan_from_the_starting_list(self):
        start = self.sim.listed_slots(self.rav, 13, RAV_NOW)
        wanted = [a for a, lock in RAV_NOW if lock != Lock.RED and a != "Quick Stagger"] + ["Auto-Bravery"]
        res = self.planner.plan(self.rav, 13, wanted, Options(time_limit=10, alternatives=2), start_slots=start)
        self.assertTrue(res.plans, res.note)
        self.assertEqual(res.start, start)
        for plan in res.plans:
            self.assertLessEqual(len(plan.steps), 2)  # Quick Stagger is the oldest rank 7: one donor pushes it out
            again = trace_sequence(self.db, plan.target, plan.steps, start_slots=start)
            self.assertEqual(again.final, plan.final)
            got = self.listed(plan.final)
            self.assertLessEqual({(a, Lock.YELLOW) for a, lock in RAV_NOW if lock == Lock.YELLOW}, set(got))
            self.assertLessEqual(set(wanted), {a for a, _ in got})
        # from its natural list the same target needs many more infusions
        natural = self.planner.plan(self.rav, 13, wanted, Options(time_limit=10, alternatives=1))
        self.assertTrue(all(len(p.steps) > 2 for p in natural.plans))

    def test_nothing_to_do(self):
        start = self.sim.listed_slots(self.rav, 13, RAV_NOW)
        res = self.planner.plan(self.rav, 13, [a for a, lock in RAV_NOW if lock != Lock.RED],
                                Options(time_limit=5), start_slots=start)
        self.assertEqual([len(p.steps) for p in res.plans], [0])


class PrefsTests(unittest.TestCase):
    def test_load_and_merge(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "p.toml"
            path.write_text('objective = "infusions"\nmax_level = 0\nmin_tame_rate = 5\nallow = ["Fencer"]\n'
                            'exclude = ["Nekton"]\ntime_limit = 12\nhome_areas = ["Oerba"]\ntravel_cost = 3\n',
                            encoding="utf-8")
            prefs = load_prefs(path)
            opts = make_options(prefs, allow=["Xolotl"], time_limit=None, alternatives=2)
            self.assertEqual(opts.objective, "infusions")
            self.assertIsNone(opts.max_donor_level)  # 0 = no limit
            self.assertEqual(opts.min_tame_rate, 5.0)
            self.assertEqual(list(opts.allow), ["Fencer", "Xolotl"])  # flags add to the file's lists
            self.assertEqual(list(opts.exclude), ["Nekton"])
            self.assertEqual(opts.time_limit, 12.0)  # None = flag not given
            self.assertEqual(opts.alternatives, 2)
            self.assertEqual((list(opts.home_areas), opts.travel_cost), (["Oerba"], 3.0))
            path.write_text("max_levle = 50\n", encoding="utf-8")
            with self.assertRaises(PlanningError) as cm:
                load_prefs(path)
            self.assertIn("unknown preference", str(cm.exception))

    def test_project_file_is_valid(self):
        prefs = load_prefs()
        self.assertIn("Fencer", prefs.get("allow", []))
        make_options(prefs)


class CliTests(unittest.TestCase):
    def run_cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = main(list(argv))
        return rc, out.getvalue()

    def test_sources_and_monster(self):
        rc, out = self.run_cli("sources", "attack atb charge ii")
        self.assertEqual(rc, 0)
        self.assertIn("Yeoman", out)
        rc, out = self.run_cli("monster", "Chichu", "--level", "70")
        self.assertEqual(rc, 0)
        self.assertIn("Pack Mentality", out)

    def test_plan_and_trace_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            want = Path(d) / "want.txt"
            want.write_text("01) Attack: ATB Charge II (6)\n02) HP +30% (8)\n", encoding="utf-8")
            rc, out = self.run_cli("plan", "Black Chocobo", "--want-file", str(want), "--time-limit", "5",
                                   "--alternatives", "1", "--no-prefs")
            self.assertEqual(rc, 0, out)
            self.assertIn("Infuse in this order:", out)
            steps = [l.split(") ", 1)[1] for l in out.split("Infuse in this order:")[1].split("Result:")[0].splitlines()
                     if l.strip()]
            path = Path(d) / "steps.txt"
            path.write_text("\n".join(steps) + "\n", encoding="utf-8")
            rc, out = self.run_cli("trace", "Black Chocobo", str(path), "--target-only")
            self.assertEqual(rc, 0, out)
            self.assertIn("Attack: ATB Charge II", out)

    def test_plan_flags(self):
        rc, out = self.run_cli("plan", "Black Chocobo", "--want", "Attack: ATB Charge II", "--time-limit", "3",
                               "--alternatives", "1", "--objective", "infusions", "--no-filters", "--no-prefs")
        self.assertEqual(rc, 0, out)
        self.assertIn("Monster filters: none", out)
        self.assertIn("fewest infusions first", out)
        rc, out = self.run_cli("plan", "Black Chocobo", "--want", "Attack: ATB Charge II", "--time-limit", "3",
                               "--alternatives", "1", "--max-level", "45", "--min-tame", "0", "--exclude", "Fencer",
                               "--no-prefs")
        self.assertEqual(rc, 0, out)
        self.assertIn("Monster filters: donors up to Lv. 45, no time-gated monsters; excluded: Fencer", out)
        self.assertIn("least effort first", out)

    def test_starting_list(self):
        with tempfile.TemporaryDirectory() as d:
            now = Path(d) / "now.txt"  # pasted from a plan or typed from the game, numbering and ranks included
            now.write_text("# RAV Lightning now\n" + "".join(
                f"  {i:02d}) {a} ({'RL' if lock == Lock.RED else 'YL' if lock == Lock.YELLOW else 7})\n"
                for i, (a, lock) in enumerate(RAV_NOW, 1)), encoding="utf-8")
            wanted = [a for a, lock in RAV_NOW if lock == Lock.NONE and a != "Quick Stagger"] + ["Auto-Bravery"]
            rc, out = self.run_cli("plan", "RAV Lightning", "--level", "13", "--start-file", str(now), "--keep-natives",
                                   "--want", *wanted, "--time-limit", "5", "--alternatives", "1", "--no-prefs")
            # --keep-natives keeps the starting list's Quick Stagger: one of the two must go, nothing fits
            self.assertNotEqual(rc, 0)
            rc, out = self.run_cli("plan", "RAV Lightning", "--level", "13", "--start-file", str(now), "--want",
                                   *wanted, "--time-limit", "5", "--alternatives", "1", "--no-prefs")
            self.assertEqual(rc, 0, out)
            self.assertIn("Starts with:\n  01) Attack: ATB Charge II (RL)\n  02) Magic +35% (YL)", out)
            self.assertIn("Auto-Bravery (7)", out.split("Result:")[1])
            steps = Path(d) / "steps.txt"
            steps.write_text("Lv. 19 Mud Frog <-- Lv. 1 Luminous Puma\n", encoding="utf-8")
            rc, out = self.run_cli("trace", "Mud Frog", str(steps), "--level", "19", "--target-only", "--start",
                                   "Quick Stagger", "HP +25% (YL)")
        self.assertEqual(rc, 0, out)
        # the red locks of Lv. 19 are added, in the game's order
        self.assertIn("Start:\n      01) Critical: Haste (RL)\n      02) Critical: Faith (RL)", out)
        self.assertIn("06) HP +25% (YL)\n      07) Quick Stagger (7)", out)
        self.assertIn("HP +25% unlocked", out)
        rc, _ = self.run_cli("plan", "RAV Lightning", "--level", "13", "--start", "Critical: Haste (RL)",
                             "--want", "HP +30%", "--no-prefs")
        self.assertEqual(rc, 2)

    def test_bad_names_are_reported(self):
        rc, _ = self.run_cli("monster", "Lightning")  # COM Lightning or RAV Lightning
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
