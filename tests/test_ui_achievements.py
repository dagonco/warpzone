"""The library UI marks and shows achievements the same whatever their source.

The scripts are plain JavaScript with no test runner, so `ui_achievements_harness.js` loads them
in node against a minimal fake DOM and prints what the tiles, the marks and the game page build
for a game with RetroAchievements, with native trophy sets, and with neither. Skipped where node
is missing.
"""

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "warpzone" / "data" / "ui"
HARNESS = Path(__file__).resolve().parent / "ui_achievements_harness.js"


def run_harness() -> dict[str, Any]:
    node = shutil.which("node")
    assert node is not None
    proc = subprocess.run(
        [node, str(HARNESS), str(UI)], capture_output=True, text=True, timeout=60, check=False
    )
    if proc.returncode != 0:
        raise AssertionError(f"harness failed:\n{proc.stderr}")
    out: dict[str, Any] = json.loads(proc.stdout)
    return out


@unittest.skipUnless(shutil.which("node"), "node is not on PATH, so the scripts are not run")
class UniformAchievementsTest(unittest.TestCase):
    out: dict[str, Any]

    @classmethod
    def setUpClass(cls):
        cls.out = run_harness()

    def test_only_a_game_with_achievements_shows_the_ra_badge(self):
        ra = self.out["raBadges"]
        self.assertEqual(ra["supported"], "Achievements 40")
        for state in ("linked", "not-linked", "no-hash", "no-list"):
            self.assertIsNone(ra[state], state)

    def test_game_badges_are_shown_only_for_games_with_achievements(self):
        b = self.out["badges"]
        self.assertIn("Achievements 40", b["raSupported"])
        for key in ("raLinked", "raNoHash", "none"):
            self.assertEqual([x for x in b[key] if "RA" in x or "Achiev" in x], [], key)
        self.assertIn("Achievements 1/46", b["trophies"])
        self.assertEqual([x for x in b["trophies"] if "RA" in x or "Troph" in x], [])

    def test_the_game_page_badge_has_one_wording_for_every_source(self):
        b = self.out["achBadges"]
        self.assertEqual(
            b["ra"],
            [{"tag": "a", "text": "Achievements 40", "href": "https://example.invalid/game/1"}],
        )
        self.assertEqual([x["text"] for x in b["raProgress"]], ["Achievements 1/2"])
        self.assertEqual(
            b["trophies"], [{"tag": "button", "text": "Achievements 1/46", "href": None}]
        )

    def test_a_tile_marks_achievements_with_the_trophy_alone(self):
        t = self.out["tiles"]
        mark = {"cls": "b-ach", "text": "Has achievements", "title": "Has achievements"}
        self.assertEqual(t["withAchievements"], [mark])
        self.assertEqual(t["raOnlyField"], [])
        self.assertEqual(t["none"], [])

    def test_the_list_field_or_the_detail_says_a_game_has_achievements(self):
        self.assertEqual(
            self.out["has"],
            {
                "listYes": True,
                "listNo": False,
                "detailRa": True,
                "detailTrophies": True,
                "detailNone": False,
            },
        )

    def test_the_hero_and_a_search_row_use_the_same_mark(self):
        m = self.out["marks"]
        hero = {"cls": "badge ach-badge", "text": "Has achievements", "title": "Has achievements"}
        self.assertEqual(m["hero"], hero)
        self.assertEqual(m["heroRa"], hero)
        self.assertIsNone(m["heroNone"])
        self.assertEqual(m["row"], {**hero, "cls": "b-ach"})

    def test_both_sources_use_one_panel_design_and_one_wording(self):
        ra, trophies, dlc = self.out["panels"]
        self.assertEqual(ra["heading"], "AchievementsRetroAchievements")
        self.assertEqual(trophies["heading"], "AchievementsPS3 trophies: Example Game")
        self.assertEqual(dlc["heading"], "AchievementsPS3 trophies: Example DLC")
        for panel in (ra, trophies):
            self.assertIn("/ 2 earned", panel["summary"])
            self.assertEqual(panel["tabs"], ["All 2", "Earned 1", "Locked 1"])
            self.assertTrue(panel["statuses"][0].startswith("Earned"), panel["statuses"])
            self.assertEqual(panel["statuses"][1], "Locked")
        self.assertEqual(trophies["id"], "game-trophies")
        self.assertIsNone(ra["id"])
        self.assertIsNone(dlc["id"])

    def test_a_single_set_has_no_set_title_in_its_subtitle(self):
        self.assertEqual(self.out["singleSet"], ["AchievementsPS3 trophies"])


class NoRaMarkTest(unittest.TestCase):
    def test_no_script_marks_a_game_with_the_text_ra(self):
        for path in sorted(UI.glob("*.js")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertIsNone(re.search(r"['\"]RA ?['\"]", text))
                self.assertNotIn("with RetroAchievements'", text)
                self.assertNotIn("g.ra === 'supported'", text)


if __name__ == "__main__":
    unittest.main()
