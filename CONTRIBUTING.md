# Contributing to FaultSeam

Thank you for your interest in improving **FaultSeam**!

## Design Principles

FaultSeam deliberately stays small, fast, and auditable. When proposing changes, please keep these invariants intact:

1. **Zero Runtime Dependencies**: Core runtime (`faultseam.py`) must use the Python 3.10+ standard library exclusively.
2. **Real Process Termination**: Fault seams must terminate via `os._exit(73)` so Python `finally` blocks and context managers do not mask crash-recovery bugs.
3. **No Real External Mutations**: Built-in demos, tests, and examples must write only to temporary local SQLite ledgers—never external APIs or network endpoints.
4. **TTY + Pipe Ergonomics**: Interactive terminals get clear visual tables and diagnostics (`--pretty`), while non-TTY pipes and `--json` emit clean, backward-compatible JSON.

## Local Development Setup

```bash
# Optional dev tools for linting and static typing
pip install -e ".[dev]"

# Run the standard-library test suite
python -m unittest discover -s tests -v

# Run linting and strict type checks
ruff check .
mypy faultseam.py examples tests
```

## Submitting Pull Requests

- Include a regression test in `tests/test_faultseam.py` for every bug fix or new CLI flag.
- Keep `README.md` and `README_zh-CN.md` synchronized when changing CLI options or JSON report fields.
- Ensure `python faultseam.py demo --mode idempotent` exits `0` and `ruff check .` passes cleanly.
