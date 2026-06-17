# CLAUDE.md — flooz

A throwaway Modal cold-start characterization harness (interview talking point).
Read `README.md` for the methodology walkthrough; this file is the build/agent
contract.

## What this is
Empirically reproduce Modal's "How we achieved truly serverless GPUs" (May 2026)
cold-start curves on our own account. Sibling to `guggle` (Lightning storage
probe). Honest about the userspace resolution boundary.

## Layout
```
flooz/
├── timing.py      # wall-clock ctx mgr + in-function timestamps + Stats (mean/stdev/min/max/CV%)
├── functions.py   # the Modal app: measured fns/classes, snapshot on/off, CPU + GPU
├── runner.py      # drives a phase: forces cold, N trials, verifies coldness via boot_id, -> DataPoint
└── report.py      # aggregates results/phase*.json -> RESULTS.md
scripts/run.py     # CLI: phase selection, flags, cost estimate, GPU gate
results/           # gitignored: per-trial JSON + RESULTS.md
```
Orchestrator (runner/report/run.py) is plain Python on the laptop. Only
`functions.py` runs inside Modal containers.

**Phase map** (each phase = one entrypoint + one cold-forcing strategy):

| Phase | Entrypoint in `functions.py` | Runner path | Cold forcing |
| --- | --- | --- | --- |
| 0 | `boot_probe` | `run_ephemeral_cold` | fresh ephemeral app/trial; asserts distinct `boot_id`s |
| 1 | `cold_cpu` (snap OFF) | `run_ephemeral_cold` | fresh ephemeral app/trial |
| 2 | `SnapshotCPU.run` (snap ON) | `run_deployed_cold` | deployed lookup + wait out `scaledown_window` |
| 3 | `cold_cpu` via `.spawn` fan-out | `run_concurrency` | fresh ephemeral app/level |
| 4 | `cold_gpu_off` / `SnapshotGPU.run` | `run_deployed_cold` | deployed; OFF has no warmup, ON does |

**Data flow:** `runner` returns `DataPoint`s → `run.py:write_phase` dumps
`results/phaseN.json` → `report.render` reads `phase*.json` off disk and emits
`RESULTS.md`. Report is fully decoupled from the runner: `run.py --report`
rebuilds `RESULTS.md` from existing JSON without re-running any Modal compute.

## Common commands
Task runner is **just** (`Justfile`); underlying commands shown for clarity.
- `just setup` → `uv sync`. `just lint` → `uv run ruff check .`.
  `just typecheck` → `uv run mypy` (config `files = flooz, scripts, main.py`).
- One-time auth: `modal setup` (interactive — run it yourself via `! modal setup`).
- Deploy before snapshot phases (2 & 4): `modal deploy flooz/functions.py`.
- Drive phases: `uv run python scripts/run.py --phase <list|all> [flags]`.
  Default phase set is `1,2,3` (never GPU). `--dry-run` prints plan + cost only;
  `--phase 4` needs `--gpu` + the confirmation prompt. Run a single phase with
  e.g. `--phase 2`. Full flag table is in `README.md`.

## Modal SDK specifics (verified against installed modal 1.5.0, 2026-06-17)
Do **not** trust training data for these — re-verify if the version changes.
- `@app.function(...)` / `@app.cls(...)` accept `enable_memory_snapshot=True`,
  `experimental_options=`, `scaledown_window=`, `gpu=`.
- `@modal.enter(snap=True)` runs **before** snapshot creation (captured);
  `@modal.enter()` (no args) runs **after** restore (not captured).
- `@modal.method()` for class methods.
- **GPU snapshot needs BOTH** `enable_memory_snapshot=True` **and**
  `experimental_options={"enable_gpu_snapshot": True}`. It is **alpha** — confirm
  it's enabled on the account before relying on Phase 4.
- **Snapshots are deployed-only.** Ephemeral `app.run()` / `modal run` disables
  snapshotting. Snapshot phases require `modal deploy flooz/functions.py`, then
  `modal.Cls.from_name` / `modal.Function.from_name`.
- Snapshots warm up over the first ~6 cold starts (CPU) — do discarded warmup
  starts before measuring snapshot-ON.
- No documented "force cold" knob. We force cold via (a) fresh ephemeral app per
  trial, or (b) deployed + wait out `scaledown_window` (2s min). Always verify
  coldness empirically via the per-container `boot_id`.
- `Image.pip_install(..., index_url=...)` for the CPU-only torch wheel.

## Measurement contract
- **Headline = client wall-clock** around `.remote()`. In-function timestamps
  are coarse decomposition only (`import_seconds`).
- Never claim resolution below import/first-work: no ImageFS/libfuse/gVisor/
  driver timing, and **`restore_seconds` is not directly measurable**.
- For snapshot-ON, in-function timestamps are frozen at snapshot-creation time —
  label them honestly; only wall-clock measures the restored run.
- Every data point: N repeats, report mean/stdev/min/max/CV%.

## Cost rules (prime constraint)
- Default behaviour is CPU-only and effectively free. CPU core $0.0000131/sec.
- GPU is gated behind `--gpu` + printed estimate + confirmation prompt. T4
  $0.000164/sec. Default `--gpu-runs 5`. Full sweep target: well under $1.
- `--dry-run` and the GPU gate are non-negotiable. No account mutations; submit
  compute and read timings only.

## Toolchain
- Python 3.14 (`.python-version`), `uv` for deps. `modal` is the only runtime
  dep; `torch` is installed into the Modal image, not the local venv.
- Lint/type and the phase CLI live under **Common commands** above.
- Examples in README use **fish**.

## Agent etiquette
- This was a CLI pairing session: discuss before scaffolding, don't generate the
  whole repo blind. Keep it small and honest.
- Spawn subagents on cheap models (Haiku/Sonnet), not Opus, to save tokens.
