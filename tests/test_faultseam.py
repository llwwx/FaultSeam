from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from faultseam import STAGES, Ledger, __version__, render_pretty_report, run_trial, seam_at

ROOT = Path(__file__).resolve().parents[1]


class FaultSeamTests(unittest.TestCase):
    def run_case(self, mode: str, stage: str) -> dict[str, Any]:
        return run_trial(
            [sys.executable, str(ROOT / "faultseam.py"), "_worker", mode],
            stage,
            ["send-message-42"],
        )

    def test_idempotent_all_real_subprocess_interruptions(self) -> None:
        self.assertIsNotNone(seam_at)
        for stage in STAGES:
            with self.subTest(stage=stage):
                r = self.run_case("idempotent", stage)
                self.assertTrue(r["passed"], r)
                self.assertTrue(r["injected"])
                self.assertEqual(r["after_resume"], {"send-message-42": 1})
                self.assertGreaterEqual(r["duration_ms"], 0.0)

    def test_unsafe_commit_before_checkpoint(self) -> None:
        r = self.run_case("unsafe", "after_effect")
        self.assertFalse(r["passed"])
        self.assertEqual(r["before_resume"], {"send-message-42": 1})
        self.assertEqual(r["after_resume"], {"send-message-42": 2})
        self.assertEqual(r["duplicates"], {"send-message-42": 1})

    def test_unsafe_controls(self) -> None:
        for stage in ("before_effect", "after_checkpoint"):
            self.assertTrue(self.run_case("unsafe", stage)["passed"])

    def test_missing_injection_fails(self) -> None:
        r = run_trial([sys.executable, "-c", "pass"], "after_effect", ["x"])
        self.assertFalse(r["passed"])
        self.assertFalse(r["injected"])

    def test_timeout_fails(self) -> None:
        r = run_trial(
            [sys.executable, "-c", "import time; time.sleep(2)"],
            "after_effect",
            ["x"],
            timeout=0.2,
        )
        self.assertFalse(r["passed"])

    def test_incomplete_checkpoint_fails(self) -> None:
        worker_code = (
            "import os; from faultseam import Ledger, crash_at; "
            "db = Ledger(os.environ['FAULTSEAM_LEDGER']); "
            "db.effect('op-1', idempotent=True); "
            "crash_at('after_effect')"
        )
        r = run_trial([sys.executable, "-c", worker_code], "after_effect", ["op-1"])
        self.assertFalse(r["passed"])
        self.assertTrue(r["injected"])
        self.assertEqual(r["incomplete_checkpoints"], ["op-1"])

    def test_idempotent_distinct_ops_and_checkpoints(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            sink = Ledger(Path(d) / "db")
            for op in ["x", "x", "y"]:
                sink.effect(op, True)
            sink.checkpoint("x")
            self.assertEqual(sink.counts(), {"x": 1, "y": 1})
            self.assertEqual(sink.checkpoints(), {"x"})
            self.assertTrue(sink.completed("x"))
            self.assertFalse(sink.completed("y"))

    def test_cli_json_default_when_piped(self) -> None:
        for mode, expected in [("unsafe", 1), ("idempotent", 0)]:
            p = subprocess.run(
                [sys.executable, "faultseam.py", "demo", "--mode", mode],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p.returncode, expected, p.stderr)
            self.assertEqual(len(json.loads(p.stdout)), 3)

    def test_cli_pretty_and_version(self) -> None:
        ver = subprocess.run(
            [sys.executable, "faultseam.py", "--version"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(ver.returncode, 0)
        self.assertIn(__version__, ver.stdout)

        pretty = subprocess.run(
            [sys.executable, "faultseam.py", "demo", "--pretty", "--no-color"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(pretty.returncode, 1)
        self.assertIn("FaultSeam", pretty.stdout)
        self.assertIn("Diagnostics:", pretty.stdout)
        self.assertIn("(+1 dup)", pretty.stdout)
        self.assertIn("Summary: 5 passed, 1 failed", pretty.stdout)

    def test_ascii_fallback_renderer(self) -> None:
        class AsciiStream(io.StringIO):
            encoding = "ascii"

        sample = [self.run_case("unsafe", "after_effect")]
        rendered = render_pretty_report(sample, no_color=True, stream=AsciiStream())
        self.assertIn("+--", rendered)
        self.assertIn("X FAIL", rendered)

    def test_worker_binary_diagnostics_do_not_break_marker(self) -> None:
        worker = (
            "import os; from faultseam import Ledger, crash_at; "
            "os.write(1, bytes([255, 254, 10])); "
            "os.write(2, bytes([255, 254])); "
            "db = Ledger(os.environ['FAULTSEAM_LEDGER']); "
            "db.effect('op', idempotent=True); "
            "crash_at('after_effect'); db.checkpoint('op')"
        )
        r = run_trial([sys.executable, "-c", worker], "after_effect", ["op"])
        self.assertTrue(r["passed"], r)

    def test_pretty_cli_with_ascii_encoding(self) -> None:
        p = subprocess.run(
            [sys.executable, "faultseam.py", "demo", "--pretty", "--no-color"],
            cwd=ROOT,
            env=dict(os.environ, PYTHONIOENCODING="ascii"),
            capture_output=True,
            text=True,
            encoding="ascii",
        )
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("Summary: 5 passed, 1 failed", p.stdout)
        self.assertNotIn("Traceback", p.stderr)

    def test_empty_worker_command_is_invalid(self) -> None:
        with self.assertRaisesRegex(ValueError, "worker command"):
            run_trial([], "after_effect", ["op"])

    def test_probe_single_and_all_stages_with_example_harness(self) -> None:
        harness = str(ROOT / "examples" / "agent_tool_harness.py")
        single = subprocess.run(
            [
                sys.executable,
                "faultseam.py",
                "probe",
                "--stage",
                "after_effect",
                "--expect",
                "charge-invoice-108",
                "--expect",
                "send-receipt-108",
                "--",
                sys.executable,
                harness,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(single.returncode, 0, single.stderr)
        payload = json.loads(single.stdout)
        self.assertIsInstance(payload, dict)
        self.assertTrue(payload["passed"])

        sweep = subprocess.run(
            [
                sys.executable,
                "faultseam.py",
                "probe",
                "--stage",
                "all",
                "--expect",
                "charge-invoice-108",
                "--expect",
                "send-receipt-108",
                "--",
                sys.executable,
                harness,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(sweep.returncode, 0, sweep.stderr)
        sweep_payload = json.loads(sweep.stdout)
        self.assertEqual(len(sweep_payload), 3)
        self.assertTrue(all(item["passed"] for item in sweep_payload))


if __name__ == "__main__":
    unittest.main()
