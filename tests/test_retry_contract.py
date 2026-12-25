"""Exercise the recovery contract independently of wall-clock variation."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from faultseam import run_trial

ROOT = Path(__file__).resolve().parents[1]


class RecoveryContract(unittest.TestCase):
    def test_all_six_trials_match_published_example(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-m", "faultseam", "demo", "--json"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 1, proc.stderr)
        actual = json.loads(proc.stdout)
        expected = json.loads((ROOT / "examples/comparison.json").read_text(encoding="utf-8"))
        for rows in (actual, expected):
            for row in rows:
                self.assertGreaterEqual(row.pop("duration_ms"), 0)
        self.assertEqual(actual, expected)

    def test_unexpected_effect_fails_despite_saved_checkpoint(self) -> None:
        code = (
            "import os; from faultseam import Ledger,crash_at; "
            "db=Ledger(os.environ['FAULTSEAM_LEDGER']); "
            "db.effect('ok',True); db.checkpoint('ok'); "
            "crash_at('after_checkpoint'); db.effect('unplanned')"
        )
        trial = run_trial([sys.executable, "-c", code], "after_checkpoint", ["ok"])
        self.assertFalse(trial["passed"])
        self.assertEqual(trial["incomplete_checkpoints"], [])
        self.assertEqual(trial["after_resume"], {"ok": 1, "unplanned": 1})

    def test_no_marker_spoof_by_substring(self) -> None:
        trial = run_trial(
            [sys.executable, "-c", "print('prefix FAULTSEAM_INJECTED:after_effect'); exit(73)"],
            "after_effect",
            ["x"],
        )
        self.assertFalse(trial["injected"])
        self.assertNotIn("resume_exit", trial)

    def test_invalid_input_rejected_before_launch(self) -> None:
        for ops in ([], ["x", "x"], [""], "op"):
            with self.subTest(ops=ops), self.assertRaises(ValueError):
                run_trial(["unused"], "after_effect", ops)
        for timeout in (False, True, 0, -1, float("nan"), float("inf")):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                run_trial(["unused"], "after_effect", ["x"], timeout)
