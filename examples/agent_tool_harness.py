"""Example multi-step AI agent tool harness adapted to the FaultSeam contract.

Demonstrates how an agent loop executing multiple side-effecting tool calls
(e.g., charging an invoice and dispatching a confirmation email) survives hard
process crashes (`os._exit(73)`) at every commit/checkpoint seam without
duplicate writes when keyed by deterministic business operation IDs.

Run all three fault seams at once:
    python faultseam.py probe --stage all \
        --expect charge-invoice-108 \
        --expect send-receipt-108 \
        -- python examples/agent_tool_harness.py
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from faultseam import Ledger, crash_at  # noqa: E402


@dataclass(frozen=True)
class ToolCall:
    step_name: str
    workflow_id: str

    def idempotency_key(self, *, broken_attempt_key: bool = False) -> str:
        if broken_attempt_key:
            # Anti-pattern: per-attempt random UUID defeats deduplication on restart.
            return f"{self.step_name}-{uuid.uuid4().hex[:8]}"
        # Correct pattern: deterministic key derived from workflow + logical step.
        return f"{self.step_name}-{self.workflow_id}"


def run_agent_turn(ledger: Ledger, *, unsafe: bool = False) -> None:
    plan = [
        ToolCall(step_name="charge-invoice", workflow_id="108"),
        ToolCall(step_name="send-receipt", workflow_id="108"),
    ]
    # Untargeted probes keep the original first-write / final-checkpoint demo.
    targeted = "FAULTSEAM_TARGET" in os.environ
    for idx, call in enumerate(plan):
        stable_op = call.idempotency_key(broken_attempt_key=False)
        if ledger.completed(stable_op):
            continue

        # Fault seam 1: worker dies before calling external tool.
        if targeted or idx == 0:
            crash_at("before_effect", stable_op)

        # Execute simulated external tool mutation.
        ledger.effect(stable_op, idempotent=not unsafe)

        # Fault seam 2: tool committed, but worker dies before checkpointing!
        if targeted or idx == 0:
            crash_at("after_effect", stable_op)

        ledger.checkpoint(stable_op)

        # Fault seam 3: checkpoint saved, worker dies before clean shutdown.
        if targeted or idx == len(plan) - 1:
            crash_at("after_checkpoint", stable_op)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--unsafe",
        action="store_true",
        help="disable idempotency guard to reproduce duplicate tool execution",
    )
    args = parser.parse_args()
    ledger = Ledger(os.environ["FAULTSEAM_LEDGER"])
    run_agent_turn(ledger, unsafe=args.unsafe)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
