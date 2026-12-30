# Changelog

All notable changes to **FaultSeam** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).


## Unreleased

- Probe a specific operation with --target and crash_at(stage, op). Check its committed effects and checkpoint before recovery, including hooks placed at the wrong boundary.

## [0.2.1] - 2026-12-20

### Fixed
- Use an explicit Windows platform guard for the Windows console API.
- Run strict mypy for both Linux and Windows targets.

## [0.2.0] - 2026-12-19

### Changed
- Renamed project, package, CLI entrypoint, and environment contract to **FaultSeam** (`faultseam`, `FAULTSEAM_LEDGER`, `FAULTSEAM_STAGE`, `FAULTSEAM_INJECTED:<stage>`) to eliminate naming collisions on GitHub and PyPI.
- Upgraded `Ledger` SQLite connection lifecycle with `contextlib.closing` for deterministic file-handle release on Windows.
- Added full PEP 484/585 static type annotations (`mypy --strict` compliant).

### Added
- Zero-dependency ANSI terminal UI (`--format {auto,pretty,json}`, `--pretty`, `--json`, `--no-color`) with Unicode box-drawing tables, ASCII fallback, Windows VT100 support, per-trial timing (`duration_ms`), and failure diagnostics.
- Multi-seam sweep support in `probe` (`faultseam probe --stage all ...`).
- `Ledger.checkpoints()` helper and `seam_at` alias for `crash_at`.
- Multi-step AI agent tool harness example (`examples/agent_tool_harness.py`).
- Bilingual documentation (`README.md` + `README_zh-CN.md`), SVG architecture/terminal diagrams (`assets/`), and GitHub Actions cross-platform CI matrix.

## [0.1.0] - 2026-12-19

### Added
- Initial minimal process-crash/restart probe with SQLite `Ledger`, `before_effect` / `after_effect` / `after_checkpoint` boundaries, `demo` and `probe` subcommands, and unit test suite.
