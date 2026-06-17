# flooz

A throwaway cold-start characterization harness for [Modal](https://modal.com),
in the spirit of `guggle` (which probed Lightning AI's storage throughput).
Where `guggle` measured the thing Lightning was selling, **`flooz` measures the
thing Modal is selling: cold-start latency and its decomposition.**

We empirically reproduce the curves from Modal's *"How we achieved truly
serverless GPUs"* post (May 2026) on our own account, instead of taking the
blog's word for it. This is a learning artifact and interview talking point, not
production code — small, contained, and honest about what it can and cannot see.

---

# WHAT WE ARE TESTING

**How long does Modal take to start a container from cold — and does its
"memory snapshot" feature actually make that faster?**

That's it. Three questions:

1. **How slow is a cold start?** (no snapshot — the baseline pain)
2. **How much does a snapshot help?** (snapshot on vs. off — the headline claim)
3. **Does it stay fast when lots of cold starts hit at once?** (concurrency — does the cloud buffer hold?)

We check this on **CPU** (free) and on **GPU** (a few cents, gated).

# HOW WE ARE TESTING IT

**Start a stopwatch → call a function on Modal → stop the stopwatch when the
answer comes back.** Repeat 5×. Report the average and the spread.

- The **stopwatch number** (wall-clock, measured on our laptop) is the headline.
  It's what a real customer feels.
- We also grab **a couple of timestamps from inside the container** (when did
  imports finish?) for a rough breakdown. Rough — see the caveats below.
- We make **every run truly cold** (fresh container) and **prove it** by
  checking each container's random ID. Same ID twice = not cold = we retry.
- We run it **with the snapshot off, then on**, and compare.

Each test = one **Phase** (see table below). Run a phase, get a table of numbers.

> **The one caveat that matters:** we can only see the stopwatch and a few
> in-container timestamps. We **cannot** see Modal's internal startup steps
> (filesystem, sandbox, GPU driver, snapshot-restore). We never make up numbers
> for things we can't see. Full caveats are at the bottom.

---

## Quickstart (fish)

```fish
# 0. One-time: authenticate the Modal CLI (interactive — run it yourself)
#    Type this into the Claude Code prompt with a leading ! or run in a terminal:
modal setup

# 1. See the plan + cost for everything, submit nothing
uv run python scripts/run.py --phase all --gpu --dry-run

# 2. Validate cold-start forcing actually lands on fresh containers (≈ free)
uv run python scripts/run.py --phase 0 --runs 5

# 3. The CPU story — Phase 1 (snapshot off) vs Phase 2 (snapshot on). Effectively free.
#    Phase 2 needs a deployed app (snapshots are deployed-only):
modal deploy flooz/functions.py
uv run python scripts/run.py --phase 1,2

# 4. Concurrency fan-out (does the cloud buffer hold?). Effectively free.
uv run python scripts/run.py --phase 3 --concurrency 1 4 8 16

# 5. GPU (budget-gated). Confirm GPU snapshot alpha is enabled on your account first.
uv run python scripts/run.py --phase 4 --gpu --gpu-runs 5

# 6. (Re)build the results table any time
uv run python scripts/run.py --report
```

Results land in `results/` (gitignored): per-phase JSON + an aggregated
`RESULTS.md`.

## Phases

| Phase | What | GPU? | Cost |
| --- | --- | --- | --- |
| 0 | Cold-start **forcing spike** — prove fresh containers per trial | no | ~free |
| 1 | Container cold start, snapshot **OFF** (CPU) — `import torch` + trivial compute | no | ~free |
| 2 | Same workload, snapshot **ON** (CPU) — the host-side speedup | no | ~free |
| 3 | **Concurrency** fan-out (CPU) — latency & CV vs. concurrency | no | ~free |
| 4 | **GPU** cold start ± memory snapshot (T4) — the device-side speedup | **yes** | < $1 |

The default phase set is `1,2,3` — **never GPU by default**.

## CLI

| flag | meaning | default |
| --- | --- | --- |
| `--phase` | comma list or `all` | `1,2,3` |
| `--runs` | cold trials per CPU data point | `5` |
| `--concurrency` | Phase 3 sweep | `1 4 8` |
| `--gpu` | **required** to enable Phase 4 | off |
| `--gpu-runs` | cold trials per GPU data point | `5` |
| `--gpu-type` | `T4` or `A10` | `T4` |
| `--dry-run` | print plan + cost, submit nothing | off |
| `--yes` | skip the GPU confirmation prompt | off |
| `--report` | just rebuild `RESULTS.md` | off |
| `--results-dir` | output directory | `results` |

Every run prints an estimated cost line. The GPU gate and `--dry-run` are
non-negotiable safety rails.

---

## Methodology walkthrough & caveats (read this)

This harness is deliberately honest about the boundary between what it measures
and what it cannot. The whole value of the artifact is *knowing which is which.*

### 1. What we measure

- **Client-side wall-clock is the headline.** We time around the `.remote()`
  call from the orchestrator — start just before invocation, stop when the
  result returns. This is the end-to-end latency a customer actually feels, and
  it's the only thing that captures scheduling, queueing, and cloud-buffer
  behaviour.
- **In-function timestamps give a coarse decomposition only.** Inside the
  container we capture a few epoch timestamps — container entry, post-import,
  first-work — and derive `import_seconds`. That's the finest granularity
  userspace can honestly see.

### 2. The resolution boundary (what we CANNOT see)

Userspace cannot observe ImageFS lazy-load, libfuse, the gVisor `runsc`
boundary, or driver/CUDA init timing. **We do not fabricate decomposition finer
than import / first-work.** Phase boundaries stop there, full stop.

### 3. Snapshot restore time is invisible

This is the subtle one. With memory snapshots, the container's state is
*restored* before any of our Python runs. So:

- We cannot timestamp "restore" from inside the function — it already happened.
- For the snapshot-**ON** class, `t_container_entry` / `t_post_import` are
  captured at **snapshot-creation time** and frozen into the snapshot. On a
  restored cold start they reflect the *original* import, **not** this
  invocation. We surface `import_seconds` for snapshot-ON anyway, but it is
  **not** a measurement of this run — only the **client wall-clock** is.
- The only honest proxy for restore time is
  `wall_clock − first_userspace_timestamp`.

### 4. Forcing "cold" — and proving it

A cold-start number is meaningless if you accidentally hit a warm container, so
we **verify coldness empirically**: every container generates a `boot_id` at
import; a repeated id across trials means it was warm-reused, not cold.

Two forcing strategies:

- **Ephemeral (snapshot-OFF, concurrency):** a fresh `app.run()` per data point.
  A brand-new ephemeral app can't route to a previous app's warm container, so
  the first invocation is cold. App-setup overhead sits *outside* the wall-clock
  window. **Note: ephemeral runs turn snapshotting off** — that's why snapshot
  phases can't use this path.
- **Deployed (snapshot-ON):** snapshots only exist for *deployed* apps, so we
  `modal deploy` and look the function up by name, then force cold between trials
  by waiting out `scaledown_window` (set to its 2s minimum) so the container is
  reclaimed. Coldness is re-checked via `boot_id`, with retries.

Phase 0 exists solely to validate this machinery before we trust any number.

### 5. Snapshots need warming up

Modal generates snapshots over the first handful of cold starts (docs: usually
< 5; CPU functions ~6 across worker types). So Phase 2 / Phase 4-ON do several
**discarded warmup cold starts** before measuring — otherwise snapshot-ON would
look identical to snapshot-OFF.

### 6. The GPU workload is a device-init proxy

Phase 4's default workload is `import torch` + CUDA-context init + a small
matmul. This exercises the device-side cost (CUDA context, kernel load, VRAM
state) that GPU snapshots target, *without* the download time and run-to-run
variance of a full LLM. To match Modal's published Qwen-0.6B benchmark exactly,
swap the workload in `flooz/functions.py` (`_gpu_workload` / `SnapshotGPU`) —
it costs more GPU-seconds and a heavier image build.

### 7. Variance is the signal

Every data point reports mean / stdev / min / max **and CV%**. Run-to-run
variance surfaces shared-tenant noise on Modal exactly like it surfaced fabric
contention on Lightning in `guggle`. In Phase 3, watch whether CV stays flat as
concurrency rises (the buffer absorbed the spike) or climbs (buffer ran dry).

---

## Budget

Pricing re-verified on `modal.com/pricing` (2026-06-17):

- CPU physical core: **$0.0000131 / core / sec** — CPU is effectively free at
  experiment scale.
- GPU T4: **$0.000164 / sec** (≈ $0.59/hr); A10: **$0.000306 / sec**.
- New accounts: **$30 / month** free credits.

A full `--phase all --gpu` sweep estimates to well under **$0.20**. GPU spend is
gated behind `--gpu` + a printed estimate + a confirmation prompt.

## Non-goals

No sub-userspace timing claims. No production hardening, CI, or persistence
beyond local JSON. No GPU spend without an explicit flag and a printed estimate.
No account / billing / sharing mutations — the harness only submits compute and
reads timings.

---

Ian Furst (ian.furst@gmail.com)
