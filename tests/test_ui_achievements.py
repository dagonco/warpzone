"""The library UI's game page treats achievements the same whatever their source.

The scripts are plain JavaScript with no test runner, so `ui_achievements_harness.js` loads them
in node against a minimal fake DOM and prints what the game page builds for a game with
RetroAchievements, with native trophy sets, and with neither. Skipped where node is missing.
"""

import json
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
        self.assertEqual(ra["supported"], "RA 40 achievements, 400 points")
        for state in ("linked", "not-linked", "no-hash", "no-list"):
            self.assertIsNone(ra[state], state)

    def test_game_badges_are_shown_only_for_games_with_achievements(self):
        b = self.out["badges"]
        self.assertIn("RA 40 achievements, 400 points", b["raSupported"])
        for key in ("raLinked", "raNoHash", "none"):
            self.assertEqual([x for x in b[key] if "RA" in x or "Troph" in x], [], key)
        self.assertIn("Trophies 1/46", b["trophies"])
        self.assertEqual([x for x in b["trophies"] if "RA" in x], [])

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


if __name__ == "__main__":
    unittest.main()
