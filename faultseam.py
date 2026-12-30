"""Process-crash and restart idempotency probe for local AI agent harnesses."""

from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

__version__ = "0.2.1"
__all__ = [
    "CRASH",
    "STAGES",
    "Ledger",
    "__version__",
    "crash_at",
    "main",
    "render_pretty_report",
    "run_trial",
    "seam_at",
]

STAGES: tuple[str, ...] = ("before_effect", "after_effect", "after_checkpoint")
CRASH: int = 73


class Ledger:
    """Local durable SQLite test sink; never contacts a real external service."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = str(path)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS effects(
                    n INTEGER PRIMARY KEY,
                    op TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS checkpoints(
                    op TEXT PRIMARY KEY
                );
                """
            )

    def completed(self, op: str) -> bool:
        """Return True if a durable checkpoint exists for ``op``."""
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT 1 FROM checkpoints WHERE op=?", (op,)).fetchone()
            return row is not None

    def effect(self, op: str, idempotent: bool = False) -> None:
        """Record a simulated external side effect for business operation ``op``."""
        with closing(sqlite3.connect(self.path)) as db, db:
            # Serialize existence test + append so two local writers cannot race.
            db.execute("BEGIN IMMEDIATE")
            exists = db.execute("SELECT 1 FROM effects WHERE op=?", (op,)).fetchone()
            if not idempotent or not exists:
                db.execute("INSERT INTO effects(op) VALUES (?)", (op,))

    def checkpoint(self, op: str) -> None:
        """Persist completion state for ``op`` after its side effect commits."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR IGNORE INTO checkpoints(op) VALUES (?)", (op,))

    def counts(self) -> dict[str, int]:
        """Return committed effect counts keyed by business operation ID."""
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT op, count(*) FROM effects GROUP BY op").fetchall()
            return {str(op): int(count) for op, count in rows}

    def checkpoints(self) -> set[str]:
        """Return the set of operation IDs that have saved a checkpoint."""
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT op FROM checkpoints").fetchall()
            return {str(op) for (op,) in rows}


def _marker(stage: str, target: str | None) -> str:
    suffix = "" if target is None else ":" + json.dumps(target, ensure_ascii=True)
    return f"FAULTSEAM_INJECTED:{stage}{suffix}"


def crash_at(stage: str, op: str | None = None) -> None:
    """Exit on the selected seam, optionally restricted to one business operation."""
    if os.environ.get("FAULTSEAM_STAGE") != stage:
        return
    target = os.environ.get("FAULTSEAM_TARGET")
    if target is not None and op != target:
        return
    print(_marker(stage, target), flush=True)
    os._exit(CRASH)


def _check_window(
    stage: str,
    target: str,
    counts: dict[str, int],
    checkpoints: set[str],
) -> dict[str, Any]:
    """Verify that a hook really lies on the requested side of both commits."""
    expected_count = 0 if stage == "before_effect" else 1
    expected_saved = stage == "after_checkpoint"
    count = counts.get(target, 0)
    saved = target in checkpoints
    return {
        "target": target,
        "target_before_resume": {"effects": count, "checkpoint": saved},
        "window_verified": count == expected_count and saved == expected_saved,
    }


seam_at = crash_at


def demo_worker(mode: str) -> None:
    """Built-in reference worker comparing unsafe vs. idempotent retry behavior."""
    db = Ledger(os.environ["FAULTSEAM_LEDGER"])
    op = "send-message-42"
    if db.completed(op):
        return
    crash_at("before_effect")
    db.effect(op, idempotent=(mode == "idempotent"))
    crash_at("after_effect")
    db.checkpoint(op)
    crash_at("after_checkpoint")


def run_trial(
    command: Sequence[str],
    stage: str,
    expected_ops: Sequence[str],
    timeout: float = 15,
    *,
    target: str | None = None,
) -> dict[str, Any]:
    """Run an explicitly provided local worker twice against a fresh simulated ledger.

    The worker reads ``FAULTSEAM_LEDGER``, records simulated writes via ``Ledger.effect``,
    and calls ``crash_at(stage)``. The first process must exit ``73`` with the injected
    marker on stdout. The second process runs with fault injection disabled and must
    converge to exactly one committed effect and a saved checkpoint per expected op.
    With target set, the worker must use crash_at(stage, op). The parent verifies
    the target's ledger state before restarting, even when recovery would pass.
    """
    if (
        stage not in STAGES
        or not expected_ops
        or isinstance(expected_ops, (str, bytes))
        or not all(isinstance(x, str) and x for x in expected_ops)
        or len(set(expected_ops)) != len(expected_ops)
    ):
        raise ValueError("invalid stage or expected operation IDs")
    if target is not None and (
        not isinstance(target, str) or target not in expected_ops or "\x00" in target
    ):
        raise ValueError("target must be an expected operation ID without NUL")
    if isinstance(command, (str, bytes)) or not command or not command[0]:
        raise ValueError("worker command cannot be empty")
    if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and positive")

    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="faultseam-") as tmp:
        sink = Ledger(Path(tmp) / "ledger.sqlite")
        env = dict(os.environ, FAULTSEAM_LEDGER=sink.path, FAULTSEAM_STAGE=stage)
        env.pop("FAULTSEAM_TARGET", None)
        evidence: dict[str, Any] = {}
        if target is not None:
            env["FAULTSEAM_TARGET"] = target
            evidence["target"] = target
        try:
            first = subprocess.run(
                list(command),
                env=env,
                capture_output=True,
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                **evidence,
                "stage": stage,
                "passed": False,
                "error": f"first run: {exc}",
                "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            }

        # The contract marker is ASCII. Worker diagnostic output may contain arbitrary bytes.
        marker = _marker(stage, target).encode("ascii")
        fired = first.returncode == CRASH and marker in first.stdout.splitlines()
        pre = sink.counts()
        if not fired:
            return {
                **evidence,
                "stage": stage,
                "passed": False,
                "injected": False,
                "first_exit": first.returncode,
                "before_resume": pre,
                "error": "injection did not fire at requested point",
                "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            }

        if target is not None:
            evidence.update(_check_window(stage, target, pre, sink.checkpoints()))
        env.pop("FAULTSEAM_STAGE", None)
        env.pop("FAULTSEAM_TARGET", None)
        try:
            second = subprocess.run(
                list(command),
                env=env,
                capture_output=True,
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                **evidence,
                "stage": stage,
                "passed": False,
                "injected": True,
                "error": f"resume: {exc}",
                "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            }

        post = sink.counts()
        expected = {op: 1 for op in expected_ops}
        checkpoints = sink.checkpoints()
        incomplete = [op for op in expected_ops if op not in checkpoints]
        duplicates = {op: count - 1 for op, count in post.items() if count > 1}
        passed = (
            second.returncode == 0
            and post == expected
            and not incomplete
            and evidence.get("window_verified", True)
        )
        return {
            **evidence,
            "stage": stage,
            "passed": passed,
            "injected": True,
            "first_exit": first.returncode,
            "resume_exit": second.returncode,
            "before_resume": pre,
            "after_resume": post,
            "expected": expected,
            "incomplete_checkpoints": incomplete,
            "duplicates": duplicates,
            "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
        }


# ---------------------------------------------------------------------------
# Zero-dependency ANSI terminal UI
# ---------------------------------------------------------------------------


def _cell_width(text: str) -> int:
    """Compute monospace display column width accounting for wide characters."""
    width = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _enable_windows_ansi() -> bool:
    """Enable VT100 escape sequence processing on Windows 10/11 consoles."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_ulong()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        return False


def _supports_color(no_color: bool = False, stream: Any = None) -> bool:
    target = sys.stdout if stream is None else stream
    if no_color or os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    if os.environ.get("TERM") == "dumb":
        return False
    if not hasattr(target, "isatty") or not target.isatty():
        return False
    return _enable_windows_ansi()


def _supports_unicode(stream: Any = None) -> bool:
    target = sys.stdout if stream is None else stream
    encoding = getattr(target, "encoding", None) or "utf-8"
    try:
        "╭─┬╮│├─┼┤╰┴╯✓✗⚡→".encode(encoding)
        return True
    except Exception:
        return False


class _Palette:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.enabled else text

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def green(self, text: str) -> str:
        return self._wrap("1;32", text)

    def red(self, text: str) -> str:
        return self._wrap("1;31", text)

    def yellow(self, text: str) -> str:
        return self._wrap("1;33", text)

    def cyan(self, text: str) -> str:
        return self._wrap("1;36", text)

    def magenta(self, text: str) -> str:
        return self._wrap("1;35", text)


def _format_effect_delta(trial: dict[str, Any], arrow: str) -> str:
    if "after_resume" not in trial:
        pre_total = sum(trial.get("before_resume", {}).values())
        return f"{pre_total} {arrow} ?"
    expected_ops = list(trial.get("expected", {}).keys())
    pre_map = trial.get("before_resume", {})
    post_map = trial.get("after_resume", {})
    if len(expected_ops) == 1:
        op = expected_ops[0]
        pre_n = pre_map.get(op, 0)
        post_n = post_map.get(op, 0)
        dup_n = trial.get("duplicates", {}).get(op, 0)
    else:
        pre_n = sum(pre_map.values())
        post_n = sum(post_map.values())
        dup_n = sum(trial.get("duplicates", {}).values())
    base = f"{pre_n} {arrow} {post_n}"
    if dup_n > 0:
        return f"{base} (+{dup_n} dup)"
    return base


def _diagnose_failure(trial: dict[str, Any]) -> str:
    label = f"{trial.get('mode', 'probe')} @ {trial['stage']}"
    if "target" in trial:
        label += " / " + json.dumps(trial["target"])
    if "error" in trial:
        return f"[{label}] {trial['error']}"
    if trial.get("window_verified") is False:
        return f"[{label}] Check the position of crash_at relative to effect and checkpoint."
    duplicates = trial.get("duplicates") or {}
    if duplicates:
        items = ", ".join(f"'{op}' (+{n} duplicate)" for op, n in duplicates.items())
        return (
            f"[{label}] Ambiguous commit/checkpoint seam triggered duplicate side effect: "
            f"{items}. Guard effects with a stable business operation ID before committing."
        )
    incomplete = trial.get("incomplete_checkpoints") or []
    if incomplete:
        ops = ", ".join(f"'{op}'" for op in incomplete)
        return f"[{label}] Resume finished without saving checkpoint(s) for: {ops}."
    resume_exit = trial.get("resume_exit", 0)
    if resume_exit != 0:
        return f"[{label}] Resume worker exited with non-zero status ({resume_exit})."
    return (
        f"[{label}] Post-resume effect counts {trial.get('after_resume')} "
        f"!= expected {trial.get('expected')}."
    )


def render_pretty_report(
    trials: Sequence[dict[str, Any]],
    *,
    title: str = "Fault-Seam Matrix",
    no_color: bool = False,
    stream: Any = None,
) -> str:
    """Render a zero-dependency Unicode/ASCII box table and diagnostic summary."""
    target = sys.stdout if stream is None else stream
    pal = _Palette(_supports_color(no_color=no_color, stream=target))
    uni = _supports_unicode(stream=target)

    if uni:
        tl, tr, bl, br, hz, vt = "╭", "╮", "╰", "╯", "─", "│"
        tj, bj, lj, rj, cj = "┬", "┴", "├", "┤", "┼"
        tick, cross, bolt, arrow = "✓", "✗", "⚡", "→"
    else:
        tl, tr, bl, br, hz, vt = "+", "+", "+", "+", "-", "|"
        tj, bj, lj, rj, cj = "+", "+", "+", "+", "+"
        tick, cross, bolt, arrow = "OK", "X", "*", "->"

    has_mode = any("mode" in t for t in trials)
    headers: list[str] = []
    if has_mode:
        headers.append("Harness")
    headers.extend(
        ["Fault Seam", f"Exit {arrow} Resume", "Effects", "Checkpoint", "Time", "Verdict"]
    )

    raw_rows: list[list[str]] = []
    styled_rows: list[list[str]] = []

    for trial in trials:
        raw_cells: list[str] = []
        styled_cells: list[str] = []

        if has_mode:
            mode = str(trial.get("mode", "custom"))
            raw_cells.append(mode)
            styled_cells.append(pal.cyan(mode) if mode == "idempotent" else pal.yellow(mode))

        stage = str(trial["stage"])
        stage_disp = f"{stage} [!]" if stage == "after_effect" else stage
        raw_cells.append(stage_disp)
        styled_cells.append(pal.magenta(stage_disp) if stage == "after_effect" else stage_disp)

        first_exit = trial.get("first_exit", "?")
        resume_exit = trial.get("resume_exit", "-")
        exits_raw = f"{first_exit} {arrow} {resume_exit}"
        raw_cells.append(exits_raw)
        styled_cells.append(pal.dim(exits_raw) if trial.get("injected") else pal.red(exits_raw))

        eff_raw = _format_effect_delta(trial, arrow)
        raw_cells.append(eff_raw)
        if trial.get("duplicates"):
            styled_cells.append(pal.red(eff_raw))
        elif trial.get("passed"):
            styled_cells.append(pal.green(eff_raw))
        else:
            styled_cells.append(pal.yellow(eff_raw))

        if not trial.get("injected"):
            ckpt_raw = "- skipped"
            ckpt_styled = pal.dim(ckpt_raw)
        elif not trial.get("incomplete_checkpoints") and "after_resume" in trial:
            ckpt_raw = f"{tick} saved"
            ckpt_styled = pal.green(ckpt_raw)
        else:
            ckpt_raw = f"{cross} missing"
            ckpt_styled = pal.red(ckpt_raw)
        raw_cells.append(ckpt_raw)
        styled_cells.append(ckpt_styled)

        dur_raw = f"{trial.get('duration_ms', 0.0):.1f} ms"
        raw_cells.append(dur_raw)
        styled_cells.append(pal.dim(dur_raw))

        if trial.get("passed"):
            verdict_raw = f"{tick} PASS"
            verdict_styled = pal.green(verdict_raw)
        else:
            verdict_raw = f"{cross} FAIL"
            verdict_styled = pal.red(verdict_raw)
        raw_cells.append(verdict_raw)
        styled_cells.append(verdict_styled)

        raw_rows.append(raw_cells)
        styled_rows.append(styled_cells)

    widths = [_cell_width(h) for h in headers]
    for row in raw_rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], _cell_width(cell))

    def _rule(left: str, mid: str, right: str) -> str:
        return left + mid.join(hz * (w + 2) for w in widths) + right

    lines: list[str] = []
    lines.append(
        f"{pal.bold(f'{bolt} FaultSeam v{__version__}')}  {pal.dim('·')}  {pal.bold(title)}"
    )
    lines.append(_rule(tl, tj, tr))

    hdr_cells = [
        " " + pal.bold(headers[i]) + " " * (widths[i] - _cell_width(headers[i]) + 1)
        for i in range(len(headers))
    ]
    lines.append(vt + vt.join(hdr_cells) + vt)
    lines.append(_rule(lj, cj, rj))

    for r_idx, (raw_r, sty_r) in enumerate(zip(raw_rows, styled_rows, strict=True)):
        padded: list[str] = []
        for i in range(len(headers)):
            pad = " " * (widths[i] - _cell_width(raw_r[i]))
            if headers[i] == "Time":
                padded.append(f" {pad}{sty_r[i]} ")
            else:
                padded.append(f" {sty_r[i]}{pad} ")
        lines.append(vt + vt.join(padded) + vt)
        if has_mode and r_idx + 1 < len(raw_rows) and raw_rows[r_idx][0] != raw_rows[r_idx + 1][0]:
            lines.append(_rule(lj, cj, rj))

    lines.append(_rule(bl, bj, br))

    for trial in trials:
        if "target_before_resume" in trial:
            before = trial["target_before_resume"]
            checkpoint = "yes" if before["checkpoint"] else "no"
            state = "verified" if trial["window_verified"] else "mismatch"
            lines.append(
                f"Target {json.dumps(trial['target'])} @ {trial['stage']}: "
                f"effects={before['effects']}, checkpoint={checkpoint}, window={state}"
            )
    failures = [t for t in trials if not t.get("passed")]
    if failures:
        lines.append("")
        lines.append(pal.red("Diagnostics:"))
        for fail in failures:
            lines.append(f"  {pal.red(cross)} {_diagnose_failure(fail)}")

    passed_n = sum(1 for t in trials if t.get("passed"))
    failed_n = len(trials) - passed_n
    total_ms = sum(float(t.get("duration_ms", 0.0)) for t in trials)
    lines.append("")
    summary_parts = [pal.green(f"{passed_n} passed")]
    if failed_n:
        summary_parts.append(pal.red(f"{failed_n} failed"))
    lines.append(
        f"Summary: {', '.join(summary_parts)} "
        f"{pal.dim(f'({len(trials)} trials in {total_ms:.1f} ms)')}"
    )
    result = "\n".join(lines)
    encoding = getattr(target, "encoding", None)
    # Keep arbitrary operation names and command arguments printable even on ASCII consoles.
    if encoding:
        return result.encode(encoding, errors="backslashreplace").decode(encoding)
    return result


def _add_output_args(parser: argparse.ArgumentParser) -> None:
    fmt_group = parser.add_mutually_exclusive_group()
    fmt_group.add_argument(
        "--format",
        choices=["auto", "pretty", "json"],
        default="auto",
        help="output format: 'pretty' table on TTY, 'json' when piped (default: auto)",
    )
    fmt_group.add_argument(
        "--json",
        dest="format",
        action="store_const",
        const="json",
        help="force machine-readable JSON output",
    )
    fmt_group.add_argument(
        "--pretty",
        dest="format",
        action="store_const",
        const="pretty",
        help="force human-readable table output",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable ANSI colors in pretty output",
    )


def _resolve_format(requested: str, stream: Any = None) -> str:
    if requested in ("pretty", "json"):
        return requested
    target = sys.stdout if stream is None else stream
    return "pretty" if hasattr(target, "isatty") and target.isatty() else "json"


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="faultseam",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  faultseam demo\n"
            "  faultseam demo --mode idempotent --pretty\n"
            "  faultseam probe --stage after_effect --expect ticket-42 -- python worker.py\n"
            "  faultseam probe --stage all --expect ticket-42 -- python worker.py"
        ),
    )
    p.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    d = sub.add_parser("demo", help="compare unsafe vs. idempotent simulated harnesses")
    d.add_argument("--mode", choices=["unsafe", "idempotent", "both"], default="both")
    d.add_argument("--stage", choices=["all", *STAGES], default="all")
    _add_output_args(d)

    r = sub.add_parser("probe", help="test a local worker command against the ledger contract")
    r.add_argument("--stage", choices=["all", *STAGES], required=True)
    r.add_argument("--expect", action="append", required=True, metavar="OP_ID")
    r.add_argument("--timeout", type=float, default=15)
    r.add_argument(
        "--target",
        metavar="OP_ID",
        help="arm only crash_at(stage, OP_ID) and verify its pre-recovery ledger state",
    )
    _add_output_args(r)
    r.add_argument("worker", nargs=argparse.REMAINDER)

    w = sub.add_parser("_worker")
    w.add_argument("mode", choices=["unsafe", "idempotent"])

    args = p.parse_args(argv)
    if args.command == "_worker":
        demo_worker(args.mode)
        return 0

    if args.command == "probe":
        worker = list(args.worker)
        if worker and worker[0] == "--":
            worker = worker[1:]
        if not worker:
            p.error("provide the worker command after --")
        stages = list(STAGES) if args.stage == "all" else [args.stage]
        try:
            probe_results = [
                run_trial(worker, stg, args.expect, args.timeout, target=args.target)
                for stg in stages
            ]
        except ValueError as exc:
            p.error(str(exc))

        fmt = _resolve_format(args.format)
        if fmt == "pretty":
            cmd_label = " ".join(worker)
            if len(cmd_label) > 48:
                cmd_label = cmd_label[:45] + "..."
            print(
                render_pretty_report(
                    probe_results,
                    title=f"Probe: {cmd_label}",
                    no_color=args.no_color,
                )
            )
        else:
            payload: Any = probe_results[0] if args.stage != "all" else probe_results
            print(json.dumps(payload, indent=2))
        return int(not all(x["passed"] for x in probe_results))

    modes = ["unsafe", "idempotent"] if args.mode == "both" else [args.mode]
    stages = list(STAGES) if args.stage == "all" else [args.stage]
    results: list[dict[str, Any]] = []
    script = str(Path(__file__).resolve())
    for mode in modes:
        for stage in stages:
            result = run_trial(
                [sys.executable, script, "_worker", mode],
                stage,
                ["send-message-42"],
            )
            results.append({"mode": mode, **result})

    fmt = _resolve_format(args.format)
    if fmt == "pretty":
        print(
            render_pretty_report(
                results,
                title="Unsafe vs. Idempotent Retry Comparison",
                no_color=args.no_color,
            )
        )
    else:
        print(json.dumps(results, indent=2))
    return int(not all(x["passed"] for x in results))


if __name__ == "__main__":
    raise SystemExit(main())
