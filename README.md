[![CI](https://github.com/llwwx/FaultSeam/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/llwwx/FaultSeam/actions/workflows/ci.yml)

<div align="center">

<img src="assets/banner.svg" alt="FaultSeam Banner" width="100%"/>

<br/>

<a href="#quickstart"><img src="assets/badge-python.svg" alt="Python 3.10+" height="20"/></a>
<a href="#quickstart"><img src="assets/badge-deps.svg" alt="Dependencies: 0" height="20"/></a>
<a href="LICENSE"><img src="assets/badge-license.svg" alt="License: 0BSD" height="20"/></a>
<a href="#development--ci"><img src="assets/badge-ruff.svg" alt="Code Style: Ruff" height="20"/></a>
<a href="#development--ci"><img src="assets/badge-typing.svg" alt="Typing: Strict" height="20"/></a>

<br/><br/>

**English** · **[简体中文](README_zh-CN.md)**

[Why FaultSeam?](#why-faultseam) · [Quickstart](#quickstart) · [How It Works](#how-it-works) · [Integrate Your Agent](#integrate-your-agent-harness) · [CLI & JSON Reference](#cli--json-reference) · [Scope & Non-Goals](#scope--non-goals)

</div>

---

**FaultSeam** is a zero-dependency process-crash and restart idempotency probe for local AI agent harnesses. It detects duplicate external side effects at the exact **fault seam** where a worker commits an action—such as charging an invoice, filing a ticket, or sending a message—and abruptly dies (`os._exit(73)`) before persisting its local checkpoint.

<div align="center">
<img src="assets/terminal-demo.svg" alt="FaultSeam CLI Demo Output" width="100%"/>
</div>

## Why FaultSeam?

Most AI agent loops wrap tool calls in retry supervisors or durable step checkpoints. Unit tests with mocked exceptions rarely catch the hardest failure window in agent execution:

1. **The external mutation succeeds** (an API call commits or a tool mutates state).
2. **The worker process terminates abruptly** (`SIGKILL`, OOM kill, container eviction, power loss) *before* writing its step checkpoint.
3. **The supervisor restarts the agent**, sees an incomplete step, and replays the tool call.

If your harness keys mutations by **per-attempt UUID** (or omits idempotency keys altogether), recovery silently triggers **duplicate side effects**. FaultSeam isolates and proves how your local test harness behaves across all three fault seams using real subprocess termination and an atomic SQLite test sink.

## Quickstart

Requires **Python 3.10+** standard library only—no model API keys, external services, or third-party packages.

```bash
# Run the built-in comparison matrix (deliberately exits 1 because 'unsafe' double-writes!)
python faultseam.py demo

# Verify that the idempotent harness passes all 3 crash seams (exits 0)
python faultseam.py demo --mode idempotent

# Run the full test suite
python -m unittest discover -s tests -v
```

Optional editable or local CLI installation:

```bash
pip install .
faultseam demo --mode idempotent
```

> **Tip:** FaultSeam automatically renders a colorized Fault-Seam Matrix on interactive terminals (`TTY`) and emits clean, machine-readable JSON when piped (`faultseam demo | jq`) or invoked with `--json`.

## How It Works

<div align="center">
<img src="assets/crash-window.svg" alt="Worker Execution Lifecycle and Injected Fault Seams" width="100%"/>
</div>

For every trial, `faultseam` creates an isolated temporary SQLite ledger (`FAULTSEAM_LEDGER`) and runs your local worker command **twice**:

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
    crash_at("before_effect")
    ledger.effect(op, idempotent=True)
    crash_at("after_effect")
    ledger.checkpoint(op)
    crash_at("after_checkpoint")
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

## CLI & JSON Reference

### Commands & Flags

| Command / Flag | Description |
| :--- | :--- |
| `faultseam demo` | Run built-in `unsafe` vs. `idempotent` comparison across fault seams. |
| `--mode {unsafe,idempotent,both}` | Filter built-in demo harness mode (default: `both`). |
| `faultseam probe ... -- <cmd>` | Execute a custom local worker command across one or all fault seams. |
| `--stage {all,before_effect,after_effect,after_checkpoint}` | Target fault seam (`all` sweeps every seam in order). |
| `--expect OP_ID` | Expected business operation ID (repeatable for multi-step workflows). |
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

## Development & CI

```bash
pip install -e ".[dev]"
ruff check .
mypy faultseam.py examples tests
pytest
```

## License

Released under the [Zero-Clause BSD (`0BSD`)](LICENSE) license.
