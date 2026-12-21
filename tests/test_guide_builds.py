"""Validate the infusion simulator against the guide.

    python -m pytest tests            (or: python -m unittest discover tests)

1. The section 09 walkthrough (Chichu + Mud Frog filter): the guide prints the ordered passive lists at three points.
2. The 48 recommended builds (tests/guide_builds.json, made by tools/extract_builds.py): replaying the "Infuse in this
   order" steps must give the guide's set of abilities. The guide prints base ranks even where an ability is
   yellow-locked, so lock marks are not compared. Builds with "Remaining N Slots" only need to contain the guide's list.
3. The yellow-lock rule table (same-type infusions: held lock, ranks, result).
4. Results checked in game (ordered lists with their locks).
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ffxiii_infusion import Database, Infusion, Instance, Lock, Simulator, trace_sequence  # noqa: E402

BUILDS = json.loads((Path(__file__).parent / "guide_builds.json").read_text(encoding="utf-8"))

# Builds whose printed result cannot be reached under the guide's own rules (not simulator errors).
GUIDE_ERRORS = {
    "[TTBLD11]": "Flanitor: the guide lists a red-locked Ally KO: Power Surge II, but no donor of the process carries it "
                 "(Lv. 22 Tonberry has the rank-5 Ally KO: Power Surge; Tonberry learns II at Lv. 30), so Flanitor's "
                 "red-locked Ally KO: Power Surge cannot be upgraded.",
}


def variants(build):
    """Every way to read a build: one per 'only for X build' variant, times one per alternative donor of each step."""
    names = sorted({s["only_for"] for s in build["steps"] if s.get("only_for")}) or [None]
    for v in names:
        steps = [s for s in build["steps"] if s.get("only_for") in (None, v)]
        base = [s["donors"][0] for s in steps]
        yield v, base
        for i, s in enumerate(steps):  # alternatives, one step at a time
            for alt in s["donors"][1:]:
                yield v, base[:i] + [alt] + base[i + 1:]


def expected(build, variant):
    out = []
    for p in build["final"]:
        if "options" in p:
            out.append(next(o for o in p["options"] if variant and o.startswith(variant)))
        else:
            out.append(p["ability"])
    return out


class GuideBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = Database()
        cls.sim = Simulator(cls.db)

    def names(self, slots):
        return [self.db.abilities[s.ability].name for s in slots]

    # ------------------------------------------------------------------ 1. section 09 walkthrough
    def test_chichu_walkthrough_ordered_lists(self):
        chichu, frog = Instance("Chichu", 70), Instance("Mud Frog", 19)
        steps = [Infusion(Instance(n, l), frog) for n, l in
                 [("Tonberry", 24), ("Green Chocobo", 48), ("Mewmao", 23), ("Frag Leech", 30), ("Forked Cat", 54)]]
        steps += [Infusion(frog, chichu), Infusion(Instance("Fencer", 18), chichu), Infusion(Instance("Pink Lily", 30), chichu)]
        t = trace_sequence(self.db, chichu, steps, sim=self.sim)
        reds = ["Perpetual Poison", "Critical: Tetradefense", "Critical: Bravery", "Critical: Faith", "Critical: Haste"]
        self.assertEqual(set(self.names(t.steps[2].after[:5])), set(reds))
        self.assertEqual(self.names(t.steps[2].after[5:]),
                         ["Resist Magic +36%", "HP +25%", "Resist Physical +36%", "Strength +35%", "Magic +35%"])
        self.assertEqual(self.names(t.steps[4].after[5:]),
                         ["HP +30%", "Role Resonance", "Resist Magic +36%", "Resist Physical +36%", "Strength +35%"])
        self.assertEqual(t.steps[4].after[5].lock, Lock.YELLOW)  # HP +30% over HP +25%: fundamental rule
        self.assertEqual(self.names(t.steps[5].after),
                         ["HP +30%", "Strength +35%", "Role Resonance", "Resist Magic +36%", "Resist Physical +36%",
                          "Attack: ATB Charge II", "Feral Speed II", "Pack Mentality"])
        self.assertEqual([s.lock for s in t.steps[5].after[:2]], [Lock.YELLOW, Lock.YELLOW])  # YL carried over (A2)
        self.assertEqual(self.names(t.final),
                         ["HP +30%", "Strength +35%", "Role Resonance", "Resist Magic +36%", "Resist Physical +36%",
                          "Chain Bonus Boost II", "Siphon Boost II", "Attack: ATB Charge II", "Feral Speed II",
                          "Pack Mentality"])
        self.assertEqual(t.final[1].lock, Lock.NONE)  # Fencer's Strength +20% unlocked Strength +35%

    # ------------------------------------------------------------------ 2. all recommended builds
    def test_guide_builds(self):
        checked = 0
        for b in BUILDS:
            for variant, donors in variants(b):
                with self.subTest(build=b["tag"], header=b["header"], variant=variant,
                                  donors=[f"{d['level']} {d['name']}" for d in donors]):
                    steps = [s for s in b["steps"] if s.get("only_for") in (None, variant)]
                    seq = [Infusion(Instance(d["name"], d["level"]), Instance(s["recipient"]["name"], s["recipient"]["level"]))
                           for s, d in zip(steps, donors)]
                    target = Instance(b["target"]["name"], b["target"]["level"])
                    t = trace_sequence(self.db, target, seq, sim=self.sim)
                    self.assertEqual(t.leftovers, [])
                    got = set(self.names(t.final))
                    want = set(expected(b, variant))
                    if b["tag"] in GUIDE_ERRORS:
                        self.assertNotEqual(got & want, want, "known guide error now reproduced: remove it from GUIDE_ERRORS")
                        continue
                    if b["has_remaining_slots"]:
                        self.assertLessEqual(want, got)
                    else:
                        self.assertEqual(got, want)
                    checked += 1
        self.assertGreaterEqual(checked, 47)

    # ------------------------------------------------------------------ 3. yellow-lock rule table
    def infuse_one(self, held, lock, donor):
        state = self.sim.make_state([(held, lock)])
        payload = self.sim.make_state([(donor, Lock.NONE)])
        out = self.sim.infuse(state, payload)
        return [(self.db.abilities[s.ability].name, Lock(s.lock)) for s in out]

    def test_rule_table(self):
        N, Y, R = Lock.NONE, Lock.YELLOW, Lock.RED
        cases = [
            (("HP +10%", N, "HP +10%"), [("HP +10%", Y)]),      # fundamental, equal rank
            (("HP +10%", N, "HP +25%"), [("HP +25%", Y)]),      # fundamental, higher rank
            (("HP +25%", N, "HP +10%"), [("HP +25%", N)]),      # disregard
            (("HP +10%", Y, "HP +25%"), [("HP +25%", Y)]),      # yellow upgrade
            (("HP +25%", Y, "HP +10%"), [("HP +25%", N)]),      # yellow unlock
            (("HP +25%", Y, "HP +25%"), [("HP +25%", N)]),      # yellow unlock, equal rank
            (("HP +10%", R, "HP +25%"), [("HP +25%", R)]),      # red upgrade
            (("HP +25%", R, "HP +10%"), [("HP +25%", R)]),      # red, lower rank vanishes
            (("HP +25%", R, "HP +25%"), [("HP +25%", R)]),      # red, equal rank vanishes
        ]
        for (held, lock, donor), want in cases:
            with self.subTest(held=held, lock=lock, donor=donor):
                self.assertEqual(self.infuse_one(held, lock, donor), want)

    def test_yellow_donor_into_empty_type_keeps_lock(self):
        state = self.sim.make_state([("Pack Mentality", Lock.NONE)])
        out = self.sim.infuse(state, self.sim.make_state([("HP +30%", Lock.YELLOW)]))
        self.assertIn(("HP +30%", Lock.YELLOW), [(self.db.abilities[s.ability].name, s.lock) for s in out])

    def test_overflow_drops_lowest_and_oldest(self):
        # ten rank-6 abilities, then one more rank-6: the oldest one is dropped
        six = ["Resist Deprotect +66%", "Resist Deshell +66%", "Resist Slow +66%", "Resist Poison +66%",
               "Resist Imperil +66%", "Resist Curse +66%", "Resist Pain +66%", "Resist Fog +66%", "Resist Dispel +66%",
               "Gilfinder II"]
        state = self.sim.make_state([(a, Lock.NONE) for a in six])
        out = self.sim.infuse(state, self.sim.make_state([("Item Collector", Lock.NONE)]))
        names = self.names(out)
        self.assertEqual(len(names), 10)
        self.assertNotIn("Resist Deprotect +66%", names)
        self.assertEqual(names[0], "Item Collector")

    # ------------------------------------------------------------------ 4. checked in game
    def test_equal_yellow_locks_in_lock_order(self):
        # A planner recipe played in game. Chain Bonus Boost II, Siphon Boost II and Feral Speed II (all rank 6) are
        # yellow-locked at steps 2, 3 and 5; the game lists them in that order, the newest lock last.
        T, frog, I = Instance("RAV Lightning", 13), Instance("Mud Frog", 1), Instance
        donors_t = [I("Blue Chocobo", 10), I("Pink Lily", 30), I("Chunerpeton", 45), I("Gancanagh", 1, "1"),
                    I("Gancanagh", 1, "2"), I("Forked Cat", 54)]
        donors_f = [I("Tonberry", 22), I("Don Tonberry", 26), I("Mewmao", 23), I("Green Chocobo", 48), I("Frag Leech", 30)]
        steps = [Infusion(d, T) for d in donors_t] + [Infusion(d, frog) for d in donors_f] + [Infusion(frog, T)]
        final = trace_sequence(self.db, T, steps, sim=self.sim).final
        Y, N, R = "YL", "", "RL"
        mark = {Lock.NONE: N, Lock.YELLOW: Y, Lock.RED: R}
        self.assertEqual([(self.db.abilities[s.ability].name, mark[s.lock]) for s in final], [
            ("Attack: ATB Charge II", R), ("Magic +35%", Y), ("Chain Bonus Boost II", Y), ("Siphon Boost II", Y),
            ("Feral Speed II", Y), ("HP +30%", N), ("Role Resonance", N), ("Resist Physical +36%", N),
            ("Resist Magic +36%", N), ("Quick Stagger", N)])


if __name__ == "__main__":
    unittest.main()
