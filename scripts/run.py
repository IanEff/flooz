#!/usr/bin/env python3
"""flooz CLI — drive cold-start measurement phases against Modal.

Cost is the prime constraint. Default behaviour is CPU-only and effectively
free. GPU (Phase 4) is gated behind --gpu, prints an estimate, and asks for
confirmation before submitting anything. --dry-run submits nothing.

Examples (fish shell):
    uv run python scripts/run.py --phase 1,2,3
    uv run python scripts/run.py --phase all --gpu --dry-run
    uv run python scripts/run.py --phase 4 --gpu --gpu-runs 5
    uv run python scripts/run.py --report
"""

from __future__ import annotations

import argparse
import json
import sys
from functools import partial
from pathlib import Path

# Make the `flooz` package importable when run as a script.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flooz import functions as fns
from flooz import report, runner

# --- Cost model (re-verified 2026-06-17 on modal.com/pricing) ----------------
# CPU physical core: $0.0000131 / core / sec. T4 GPU: $0.000164 / sec.
CPU_CORE_PER_SEC = 0.0000131
GPU_PER_SEC = {"T4": 0.000164, "A10": 0.000306}
# Rough cold-start durations used ONLY for the pre-flight estimate.
EST_CPU_COLD_S = 30.0
EST_GPU_COLD_S = 50.0


def estimate_cost(args) -> tuple[float, list[str]]:
    """Return (total_usd, human-readable per-phase lines). Deliberately rough."""
    lines: list[str] = []
    total = 0.0
    phases = args.phases
    if 0 in phases:
        c = args.runs * 5.0 * CPU_CORE_PER_SEC  # trivial probe, ~5s
        total += c
        lines.append(f"  Phase 0 (cold-forcing spike): {args.runs} probes ≈ ${c:.4f}")
    if 1 in phases:
        c = args.runs * EST_CPU_COLD_S * CPU_CORE_PER_SEC
        total += c
        lines.append(f"  Phase 1 (CPU snap OFF): {args.runs} runs ≈ ${c:.4f}")
    if 2 in phases:
        n = args.runs + runner.DEFAULT_SNAPSHOT_WARMUP
        c = n * EST_CPU_COLD_S * CPU_CORE_PER_SEC
        total += c
        lines.append(f"  Phase 2 (CPU snap ON):  {n} starts (incl warmup) ≈ ${c:.4f}")
    if 3 in phases:
        starts = sum(args.concurrency) * args.runs
        c = starts * EST_CPU_COLD_S * CPU_CORE_PER_SEC
        total += c
        lines.append(f"  Phase 3 (concurrency):  {starts} starts ≈ ${c:.4f}")
    if 4 in phases:
        off = args.gpu_runs
        on = args.gpu_runs + runner.DEFAULT_SNAPSHOT_WARMUP
        for gpu_type in args.gpu_type:
            rate = GPU_PER_SEC.get(gpu_type, GPU_PER_SEC["T4"])
            c = (off + on) * EST_GPU_COLD_S * rate
            total += c
            lines.append(
                f"  Phase 4 (GPU {gpu_type}):   {off + on} starts (off+on+warmup) ≈ ${c:.4f}"
            )
    return total, lines


def parse_phases(spec: str) -> list[int]:
    if spec.strip().lower() == "all":
        return [1, 2, 3, 4]
    return sorted({int(x) for x in spec.split(",") if x.strip()})


def write_phase(results_dir: Path, phase: int, config: dict, points: list) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    payload = {"phase": phase, "config": config, "points": [p.to_dict() for p in points]}
    target = results_dir / f"phase{phase}.json"
    target.write_text(json.dumps(payload, indent=2))
    return target


def _confirm(prompt: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    try:
        return input(f"{prompt} [y/N] ").strip().lower() in {"y", "yes"}
    except EOFError:
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description="flooz — Modal cold-start harness")
    ap.add_argument("--phase", default="1,2,3", help="comma list or 'all' (default 1,2,3)")
    ap.add_argument("--runs", type=int, default=5, help="cold trials per CPU data point")
    ap.add_argument("--concurrency", type=int, nargs="+", default=[1, 4, 8],
                    help="Phase 3 sweep (default: 1 4 8)")
    ap.add_argument("--gpu", action="store_true", help="REQUIRED to enable Phase 4")
    ap.add_argument("--gpu-runs", type=int, default=5, help="cold trials per GPU data point")
    ap.add_argument("--gpu-warmup", type=int, default=runner.DEFAULT_SNAPSHOT_WARMUP,
                    help="discarded snapshot-warmup starts for GPU ON (default 6)")
    ap.add_argument("--gpu-type", nargs="+", default=["T4"], choices=sorted(GPU_PER_SEC),
                    help="GPU type(s) to sweep in Phase 4 (e.g. --gpu-type T4 A10)")
    ap.add_argument("--dry-run", action="store_true", help="print plan + cost, submit nothing")
    ap.add_argument("--yes", action="store_true", help="skip the GPU confirmation prompt")
    ap.add_argument("--results-dir", default="results", type=Path)
    ap.add_argument("--report", action="store_true", help="just (re)build RESULTS.md and exit")
    args = ap.parse_args()

    if args.report:
        target = report.write_report(args.results_dir)
        print(f"Wrote {target}")
        return 0

    args.phases = parse_phases(args.phase)

    # GPU gate: drop Phase 4 unless explicitly enabled.
    if 4 in args.phases and not args.gpu:
        print("Phase 4 (GPU) skipped: pass --gpu to enable it.")
        args.phases = [p for p in args.phases if p != 4]

    total, lines = estimate_cost(args)
    print("Planned phases:", args.phases or "(none)")
    print("Estimated cost (rough):")
    for ln in lines:
        print(ln)
    print(f"  TOTAL ≈ ${total:.4f}")

    if args.dry_run:
        print("\n--dry-run: nothing submitted.")
        return 0
    if not args.phases:
        return 0

    if 4 in args.phases:
        print("\n[GPU] Phase 4 uses real GPU time and requires a deployed app.")
        print("[GPU] Confirm GPU memory snapshot (alpha) is enabled on your account,")
        print("[GPU] and that you have run: modal deploy flooz/functions.py")
        if not _confirm("Proceed with GPU phase?", args.yes):
            print("Aborted GPU phase.")
            args.phases = [p for p in args.phases if p != 4]

    deployed_needed = {2, 4} & set(args.phases)
    if deployed_needed:
        print(f"\nNote: phases {sorted(deployed_needed)} require a deployed app.")
        print("If they error on lookup, run: modal deploy flooz/functions.py\n")

    # --- Dispatch -----------------------------------------------------------
    if 0 in args.phases:
        print(f"Running Phase 0 (cold-forcing spike, {args.runs} probes)...")
        dp = runner.run_ephemeral_cold(lambda: fns.boot_probe.remote(), args.runs)
        ids = [t.timestamps.boot_id for t in dp.trials if t.timestamps]
        distinct = len(set(ids))
        print(f"  boot_ids: {ids}")
        print(f"  distinct: {distinct}/{len(ids)} "
              f"=> cold-forcing {'WORKS' if distinct == len(ids) and ids else 'SUSPECT'}")
        write_phase(args.results_dir, 0, {"runs": args.runs}, [dp])

    if 1 in args.phases:
        print("Running Phase 1 (CPU snapshot OFF, ephemeral cold)...")
        dp = runner.run_ephemeral_cold(lambda: fns.cold_cpu.remote(), args.runs)
        write_phase(args.results_dir, 1, {"runs": args.runs}, [dp])

    if 2 in args.phases:
        print("Running Phase 2 (CPU snapshot ON, deployed cold)...")
        dp = runner.run_deployed_cold(runner.deployed_cpu_call, args.runs)
        write_phase(args.results_dir, 2, {"runs": args.runs}, [dp])

    if 3 in args.phases:
        print(f"Running Phase 3 (concurrency {args.concurrency})...")
        pts = runner.run_concurrency(args.concurrency, args.runs)
        write_phase(args.results_dir, 3, {"concurrency": args.concurrency, "runs": args.runs}, pts)

    if 4 in args.phases:
        print(f"Running Phase 4 (GPU {args.gpu_type} snapshot OFF then ON)...")
        gpu_points: list = []
        gpu_cfg = {"gpu_runs": args.gpu_runs, "gpu_warmup": args.gpu_warmup,
                   "gpu_type": args.gpu_type}
        for gpu_type in args.gpu_type:
            print(f"  -- {gpu_type} --")
            off = runner.run_deployed_cold(
                partial(runner.deployed_gpu_off_call, gpu_type), args.gpu_runs, warmup=0
            )
            off.label = f"{gpu_type} OFF"
            gpu_points.append(off)
            write_phase(args.results_dir, 4, gpu_cfg, gpu_points)  # checkpoint
            on = runner.run_deployed_cold(
                partial(runner.deployed_gpu_on_call, gpu_type), args.gpu_runs,
                warmup=args.gpu_warmup,
            )
            on.label = f"{gpu_type} ON"
            gpu_points.append(on)
            write_phase(args.results_dir, 4, gpu_cfg, gpu_points)  # checkpoint

    target = report.write_report(args.results_dir)
    print(f"\nDone. Wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
