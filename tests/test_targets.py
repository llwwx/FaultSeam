"""Exercise targeted crash hooks with live processes and the SQLite sink."""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from faultseam import STAGES, main, render_pretty_report, run_trial

OPS = ["charge-invoice-108", "send-receipt-108"]
WORKER = [
    sys.executable,
    str(Path(__file__).resolve().parents[1] / "examples/agent_tool_harness.py"),
]
SETUP = (
    "import os; from faultseam import Ledger, crash_at; db=Ledger(os.environ['FAULTSEAM_LEDGER']); "
)


class TargetedTrial(unittest.TestCase):
    def test_second_operation_across_every_boundary(self) -> None:
        for stage in STAGES:
            with self.subTest(stage=stage):
                row = run_trial(WORKER, stage, OPS, target=OPS[1])
                self.assertTrue(row["passed"], row)
                self.assertTrue(row["window_verified"])
                self.assertEqual(row["before_resume"][OPS[0]], 1)
                self.assertEqual(
                    row["target_before_resume"],
                    {
                        "effects": int(stage != "before_effect"),
                        "checkpoint": stage == "after_checkpoint",
                    },
                )

    def test_replayed_receipt_without_repeated_charge(self) -> None:
        row = run_trial([*WORKER, "--unsafe"], "after_effect", OPS, target=OPS[1])
        self.assertFalse(row["passed"])
        self.assertTrue(row["window_verified"])
        self.assertEqual(row["duplicates"], {OPS[1]: 1})
        self.assertIn("checkpoint=no, window=verified", render_pretty_report([row]))

    def test_misplaced_hook_cannot_pass_on_clean_resume(self) -> None:
        code = SETUP + ("db.effect('x',True); db.checkpoint('x'); crash_at('after_effect','x')")
        row = run_trial([sys.executable, "-c", code], "after_effect", ["x"], target="x")
        self.assertFalse(row["passed"])
        self.assertTrue(row["injected"])
        self.assertFalse(row["window_verified"])
        self.assertEqual(row["resume_exit"], 0)
        self.assertEqual(row["after_resume"], {"x": 1})
        self.assertIn("position of crash_at", render_pretty_report([row]))

    def test_legacy_hook_or_wrong_operation_cannot_trigger_target(self) -> None:
        for hook in ("crash_at('after_effect')", "crash_at('after_effect','y')"):
            row = run_trial([sys.executable, "-c", SETUP + hook], "after_effect", ["x"], target="x")
            self.assertFalse(row["injected"])
            self.assertNotIn("resume_exit", row)

    def test_non_ascii_id_and_resume_environment(self) -> None:
        code = SETUP + (
            "op='回执'; db.effect(op, True); crash_at('after_effect', op); "
            "assert 'FAULTSEAM_TARGET' not in os.environ; db.checkpoint(op)"
        )
        row = run_trial([sys.executable, "-c", code], "after_effect", ["回执"], target="回执")
        self.assertTrue(row["passed"], row)

    def test_inherited_target_does_not_affect_untargeted_probes(self) -> None:
        with patch.dict(os.environ, {"FAULTSEAM_TARGET": "foreign"}):
            row = run_trial(WORKER, "after_effect", OPS)
        self.assertTrue(row["passed"])
        self.assertNotIn("target", row)
        self.assertEqual(row["before_resume"], {OPS[0]: 1})

    def test_invalid_target_rejected_before_launch(self) -> None:
        with patch("faultseam.subprocess.run") as runner:
            for op in ("unknown", ""):
                with self.assertRaisesRegex(ValueError, "target"):
                    run_trial(WORKER, "after_effect", OPS, target=op)
            runner.assert_not_called()

    def test_cli_json(self) -> None:
        with redirect_stdout(io.StringIO()) as out:
            code = main(
                [
                    "probe",
                    "--stage",
                    "after_effect",
                    "--target",
                    OPS[1],
                    "--expect",
                    OPS[0],
                    "--expect",
                    OPS[1],
                    "--json",
                    "--",
                    *WORKER,
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["target"], OPS[1])
