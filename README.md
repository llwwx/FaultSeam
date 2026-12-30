<div align="center">

**English** · [简体中文](README.zh-CN.md) · [CI](https://github.com/llwwx/FaultSeam/actions/workflows/ci.yml) · [License](LICENSE)

</div>

<p align="center"><img src="assets/banner.svg" alt="An unsafe retry can send a second receipt for the same charge." width="960"></p>

<h1 align="center">FaultSeam</h1>

<p align="center"><strong>Count the writes left behind when a local worker crashes and retries.</strong></p>

**One minute from a checkout** · Simulate a crash after the receipt was sent but before the worker saved its checkpoint. Python 3.10+ runs the example against a disposable SQLite ledger. Find this line below the table.

```bash
python faultseam.py probe --stage after_effect --target send-receipt-108 --expect charge-invoice-108 --expect send-receipt-108 --pretty --no-color -- python examples/agent_tool_harness.py
```

```text
Target "send-receipt-108" @ after_effect: effects=1, checkpoint=no, window=verified
```

Exit `0` means recovery left exactly one charge and one receipt. Use trusted local workers with fake sinks only. Add `--unsafe` at the end to reproduce a duplicate receipt and exit `1`.

<p align="center"><img src="assets/badges.svg" width="635" alt="FaultSeam 0.2.1 · Python · stdlib · Ruff"></p>

[Why FaultSeam?](#why-faultseam) · [Quick start](#quick-start) · [Reading the result](#reading-the-result) · [Input, output and exit codes](#input-output-and-exit-codes) · [Release checks](#release-checks)

## Why FaultSeam?

Most AI agent loops wrap tool calls in retry supervisors or durable step checkpoints. A mocked exception caught by `try/except` can miss this failure window.

1. **The external mutation succeeds** (an API call commits or a tool mutates state).
2. **The worker process terminates abruptly** (`SIGKILL`, OOM kill, container eviction, power loss) *before* writing its step checkpoint.
3. **The supervisor restarts the agent**, sees an incomplete step, and replays the tool call.

If your harness keys mutations by **per-attempt UUID** (or omits idempotency keys altogether), recovery silently triggers **duplicate side effects**. FaultSeam isolates and proves how your local test harness behaves across all three fault seams using real subprocess termination and an atomic SQLite test sink.

<p align="center">
  <img src="assets/concept.svg" width="960" alt="In the send-message-42 demo, only the unsafe mode duplicates the simulated message.">
</p>

## Quick start

Requires **Python 3.10+** and Git. Run from the checkout directly, without installation or API keys.

```bash
git clone https://github.com/llwwx/FaultSeam.git
cd FaultSeam
python faultseam.py demo --mode idempotent --pretty --no-color
```

The terminal reports three passed seams (timing varies by machine):

```text
Summary: 3 passed (3 trials ...)
```

Now run the positive and negative controls together:

```bash
python faultseam.py demo --pretty --no-color
```

Expected exit code **1**, with `5 passed, 1 failed`: the unsafe `after_effect` seam yields one duplicate effect. This negative control is intentional, not an installation failure.

To install the CLI (optional):

```bash
python -m pip install .
faultseam demo --mode idempotent
```

Interactive terminals show a matrix; redirected output or `--json` returns structured JSON. CI can gate on the exit code.

<p align="center">
  <img src="assets/demo.svg" width="960" alt="The comparison finds one duplicate. The idempotent run passes on its own.">
</p>

The figure selects the `after_effect` trials. The full demo also covers `before_effect` and `after_checkpoint`.

## Reading the result

Follow `send-message-42` across both processes. The unsafe worker exits cleanly on retry and still writes twice. Probe the two-step example with its own operation IDs.

```python
import sys
from faultseam import run_trial

trial = run_trial(
    [sys.executable, "examples/agent_tool_harness.py"],
    "after_effect",
    ["charge-invoice-108", "send-receipt-108"],
    target="send-receipt-108",
)
assert trial["passed"] and trial["window_verified"], trial
```

After installing the package, this command can gate a CI job.

```bash
python faultseam.py demo --mode idempotent --json
```

## Input, output and exit codes

| Item | Contract |
| --- | --- |
| `--expect` | Repeat for each distinct, nonempty business ID. |
| `--timeout` | Finite positive seconds per process. |
| `--json` | A single-stage probe returns an object. A sweep or demo returns an array. |

`0` all trials passed · `1` at least one failure · `2` invalid arguments.

## How It Works

For every trial, `faultseam` creates an isolated temporary SQLite ledger (`FAULTSEAM_LEDGER`) and starts the fault-injected worker. After a confirmed injection it runs the worker again for recovery.

| Phase | Environment | Verification Contract |
| :--- | :--- | :--- |
| **1. Fault-Injected Run** | `FAULTSEAM_STAGE=<seam>` | Worker must hit the requested `crash_at(seam)` hook, print `FAULTSEAM_INJECTED:<seam>`, and terminate immediately via `os._exit(73)` without Python `finally` cleanup. |
| **2. Clean Recovery Run** | `FAULTSEAM_STAGE` unset | A fresh worker subprocess starts against the *same* SQLite ledger with fault injection disabled and must exit `0`. |
| **3. Post-Recovery Audit** | Parent probe | Every expected business operation ID must have **count == 1** in `effects` (zero duplicates) and a persisted record in `checkpoints`. |

## Integrate Your Agent Harness

### 1. Write a Local Test Worker

Replace real external API calls in your test harness with `Ledger.effect(...)` and place `crash_at(...)` hooks around the commit and checkpoint boundaries. Save as `worker.py`:

```python
import os
from faultseam import Ledger, crash_at

ledger = Ledger(os.environ["FAULTSEAM_LEDGER"])
op = "ticket-42"  # Deterministic business operation ID (NOT a random attempt UUID!)

if not ledger.completed(op):
    crash_at("before_effect", op)
    ledger.effect(op, idempotent=True)
    crash_at("after_effect", op)
    ledger.checkpoint(op)
    crash_at("after_checkpoint", op)
```

### 2. Sweep Single or All Fault Seams

```bash
# Test the critical post-effect / pre-checkpoint seam
python faultseam.py probe --stage after_effect --expect ticket-42 -- python worker.py

# Sweep all 3 fault seams in a single matrix run
python faultseam.py probe --stage all --expect ticket-42 -- python worker.py
```

### 3. Multi-Step Agent Tool Loop Example

See [`examples/agent_tool_harness.py`](examples/agent_tool_harness.py) for a complete multi-tool agent turn (`charge-invoice-108` → `send-receipt-108`):

```bash
# Passes all 3 crash seams (0 duplicates across both tool steps)
python faultseam.py probe --stage all \
  --expect charge-invoice-108 \
  --expect send-receipt-108 \
  -- python examples/agent_tool_harness.py

# Reproduce duplicate billing by passing --unsafe to the worker
python faultseam.py probe --stage all \
  --expect charge-invoice-108 \
  --expect send-receipt-108 \
  -- python examples/agent_tool_harness.py --unsafe
```

### Verify a later operation

Pass `--target OP_ID` (Python API `run_trial(..., target=op)`) with one of the `--expect` IDs. Put `crash_at("before_effect", op)`, `crash_at("after_effect", op)` and `crash_at("after_checkpoint", op)` around each operation. Without a target, the first hook for that stage still fires. With one, only its matching hook fires. An unlabelled hook cannot satisfy this check.

The first process receives `FAULTSEAM_TARGET`. The marker appends the JSON-quoted ID. The probe reads the ledger **before** launching recovery and records `target`, `target_before_resume` and `window_verified` after a confirmed injection. For the three stages in order, expected (effects, checkpoint) pairs are `(0, false)`, `(1, false)`, `(1, true)`. A misplaced hook fails even if the final counts are correct. Recovery runs with both injection variables removed. Each target needs a separate trial. The check covers the named operation and the final ledger, without tracing intermediate ordering of other operations.

## CLI & JSON Reference

### Commands & Flags

| Command / Flag | Description |
| :--- | :--- |
| `faultseam demo` | Run built-in `unsafe` vs. `idempotent` comparison across fault seams. |
| `--mode {unsafe,idempotent,both}` | Filter built-in demo harness mode (default: `both`). |
| `faultseam probe ... -- <cmd>` | Execute a custom local worker command across one or all fault seams. |
| `--stage {all,before_effect,after_effect,after_checkpoint}` | Target fault seam (`all` sweeps every seam in order). |
| `--expect OP_ID` | Expected business operation ID (repeatable for multi-step workflows). |
| `--target OP_ID` | Select one expected operation and verify its crash window before recovery. |
| `--timeout SECONDS` | Per-subprocess execution timeout in seconds (default: `15`). |
| `--format {auto,pretty,json}` | Output format; `--pretty` and `--json` are shorthand aliases. |
| `--no-color` | Disable ANSI escape codes (also respects `NO_COLOR=1`). |

### JSON Report Schema

When piped to CI tools or run with `--json`, FaultSeam outputs structured trial evidence (see [`examples/comparison.json`](examples/comparison.json)):

```json
{
  "mode": "unsafe",
  "stage": "after_effect",
  "passed": false,
  "injected": true,
  "first_exit": 73,
  "resume_exit": 0,
  "before_resume": { "send-message-42": 1 },
  "after_resume": { "send-message-42": 2 },
  "expected": { "send-message-42": 1 },
  "incomplete_checkpoints": [],
  "duplicates": { "send-message-42": 1 },
  "duration_ms": 15.1
}
```

## Scope & Non-Goals

FaultSeam is intentionally small, explicit, and honest about what it verifies:

| Covered by FaultSeam | Outside FaultSeam's Scope |
| :--- | :--- |
| Real abrupt worker death (`os._exit(73)`) bypassing Python `finally` / context managers | Intercepting unmodified production SDKs without an explicit test adapter |
| Isolating the ambiguous commit-before-checkpoint retry window | Guaranteeing distributed consensus or end-to-end network exactly-once semantics |
| Serialized local SQLite sink (`BEGIN IMMEDIATE`) for deterministic test fakes | Validating a third-party SaaS API's server-side idempotency implementation |
| Multi-step sequential operation & checkpoint convergence checks | OS kernel/filesystem power-loss simulation or arbitrary thread-race fuzzing |

> **Safety Note:** Always run FaultSeam against trusted local test commands wired to fake sinks (`Ledger`), never against live production payment, messaging, or database endpoints.

## Troubleshooting

- **Exit 1:** inspect JSON fields `duplicates`, `incomplete_checkpoints` or `error`. The unsafe demo is supposed to fail.
- **Injection did not fire:** read `FAULTSEAM_LEDGER` in the worker. Use `crash_at(stage, op)` with the exact `--target` ID. A bare `crash_at(stage)` works only when `--target` is omitted.
- **Timeout:** the default is 15 seconds per process; use `--timeout` and diagnose any worker blockage.
- **Non-UTF-8 worker output:** the probe recognizes its ASCII injection marker independently of diagnostic encoding. Use `--json` for CI.

## Development & CI

```bash
python -m pip install -e ".[dev]"
ruff check .
mypy faultseam.py examples tests/test_faultseam.py
pytest
```

See [Contributing](CONTRIBUTING.md) and [Changelog](CHANGELOG.md). Bug reports are most useful with a minimal local worker and failing seam.

## Release checks

Run from a fresh checkout in an isolated environment. See the [workflow](.github/workflows/ci.yml) for the full platform matrix.

```bash
python -m pip install ".[dev]" build "ruff==0.17.8" "mypy==2.5.0"
ruff check .
ruff format --check .
python -m unittest discover -s tests -v
python -m build
python tools/check_release.py dist
```

## License

Released under the [Zero-Clause BSD (`0BSD`)](LICENSE) license.
