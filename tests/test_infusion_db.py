"""Sanity tests for the database. Run from the project folder after `python build_db.py`:

    python -m unittest discover tests
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from infusion_db import (connect, donor_passives, find_monster, loss_risk, monsters_with_ability,  # noqa: E402
                         passives_at_level, sources_with_context)


class InfusionDbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.con = connect()

    def names(self, monster, level=None):
        return [p["ability"] for p in passives_at_level(self.con, monster, level)]

    def test_row_counts(self):
        queries = ("SELECT COUNT(*) FROM abilities", "SELECT COUNT(*) FROM monsters",
                   "SELECT COUNT(*) FROM monster_passives")
        self.assertEqual(tuple(self.con.execute(q).fetchone()[0] for q in queries), (152, 164, 934))

    def test_guide_example_donors(self):
        """Levels and abilities used by the guide's Chichu / Mud Frog example (section 09)."""
        expected = {
            ("Tonberry", 24): {"Strength +35%", "Magic +35%"},
            ("Green Chocobo", 48): {"Resist Physical +36%"},
            ("Mewmao", 23): {"Resist Magic +36%", "HP +25%"},
            ("Frag Leech", 30): {"Role Resonance"},
            ("Forked Cat", 54): {"HP +30%"},
            ("Fencer", 18): {"Siphon Boost II"},
            ("Pink Lily", 30): {"Chain Bonus Boost II"},
        }
        for (monster, level), abilities in expected.items():
            self.assertTrue(abilities <= set(self.names(monster, level)), (monster, level))
        self.assertEqual(set(self.names("Chichu", 70)) & {"Strength +25%", "Pack Mentality", "Feral Speed II"},
                         {"Strength +25%", "Pack Mentality", "Feral Speed II"})

    def test_same_type_upgrade_replaces_earlier(self):
        held = self.names("Forked Cat", 54)
        self.assertIn("HP +30%", held)
        for old in ("HP +10%", "HP +16%", "HP +25%"):
            self.assertNotIn(old, held)
        self.assertIn("HP +25%", self.names("Forked Cat", 44))      # not yet upgraded at Lv. 44

    def test_mud_frog_filter_monster(self):
        held = passives_at_level(self.con, "Mud Frog")
        self.assertEqual(len(held), 5)
        self.assertTrue(all(p["is_red_locked"] for p in held))
        self.assertEqual(donor_passives(self.con, "Mud Frog"), [])

    def test_ability_sources_and_context(self):
        src = {s["monster"]: s for s in sources_with_context(self.con, "Role Resonance")}
        self.assertEqual(src["Frag Leech"]["learn_level"], 30)
        self.assertEqual(src["Frag Leech"]["companions"][0]["ability"], "Gilfinder II")   # its red lock

    def test_unique_and_limited_flags(self):
        for name in ("Leyak", "Rangda", "Silver Chocobo", "Golden Chocobo", "Cactuarama", "Cactuarina",
                     "Nanochu", "Chichu", "Gigantuar", "Twilight Odin"):
            self.assertTrue(loss_risk(self.con, name).startswith("UNIQUE - re-obtainable only"), name)
        self.assertTrue(loss_risk(self.con, "Red Chocobo").startswith("LIMITED"))
        self.assertEqual(loss_risk(self.con, "Mewmao"), "farmable")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM monsters WHERE is_unique = 1").fetchone()[0], 12)

    def test_valfodr_drops_are_exactly_the_special_monsters(self):
        drops = {r[0] for r in self.con.execute("SELECT monster_id FROM valfodr_drops")}
        specials = {r[0] for r in self.con.execute("SELECT monster_id FROM monsters WHERE unique_basis LIKE 'guide section 08%'")}
        self.assertEqual(drops, specials)

    def test_lightning_names(self):
        """The guide has two entries called 'Lightning'; they are stored as 'COM Lightning' and 'RAV Lightning'."""
        with self.assertRaises(LookupError):
            find_monster(self.con, "Lightning")
        self.assertEqual(find_monster(self.con, "COM Lightning")[0], 157)
        self.assertEqual(find_monster(self.con, "rav lightning")[0], 158)
        names = [r[0] for r in self.con.execute("SELECT name FROM monsters")]
        self.assertEqual(len(names), len(set(names)))

    def test_same_type_passives_always_learned_in_increasing_rank(self):
        """The data property that justifies 'a later same-type ability replaces the earlier one'."""
        rows = self.con.execute(
            "SELECT monster_id, type_group, rank_normal FROM v_monster_passives "
            "WHERE rank_normal IS NOT NULL ORDER BY monster_id, learn_level, learn_order").fetchall()
        last = {}
        for mid, group, rank in rows:
            self.assertGreater(rank, last.get((mid, group), 0), (mid, group))
            last[(mid, group)] = rank

    def test_monsters_with_ability_query(self):
        hp30 = monsters_with_ability(self.con, "HP +30%")
        self.assertIn("Forked Cat", [m["monster"] for m in hp30])
        self.assertEqual([m["learn_level"] for m in hp30], sorted(m["learn_level"] for m in hp30))


if __name__ == "__main__":
    unittest.main()
