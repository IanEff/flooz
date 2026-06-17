"""Aggregate per-phase trial JSON into a human-readable RESULTS.md.

Tables produced (only for phases that have data on disk):

* Phase 1 vs Phase 2 — snapshot OFF/ON wall-clock + in-function import_seconds.
* Phase 3 — CV-vs-concurrency (does the cloud buffer hold?).
* Phase 4 — GPU snapshot OFF/ON.

Plus a short "observed vs. blog claims" paragraph, filled with the numbers we
actually measured.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from .timing import Stats


def load_results(results_dir: Path) -> dict[int, dict]:
    """Read results/phase*.json -> {phase_number: payload}."""
    out: dict[int, dict] = {}
    for p in sorted(results_dir.glob("phase*.json")):
        try:
            data = json.loads(p.read_text())
            out[int(data["phase"])] = data
        except (ValueError, KeyError):
            continue
    return out


def _cold_trials(point: dict) -> list[dict]:
    return [t for t in point["trials"] if t.get("cold") and t.get("error") is None]


def _wall_stats(point: dict | None) -> Stats:
    if not point:
        return Stats.from_samples([])
    return Stats.from_samples([t["wall_clock_seconds"] for t in _cold_trials(point)])


def _import_stats(point: dict | None) -> Stats:
    if not point:
        return Stats.from_samples([])
    return Stats.from_samples(
        [t["derived"]["import_seconds"] for t in _cold_trials(point) if "derived" in t]
    )


def _fmt(x: float) -> str:
    return "—" if x is None or math.isnan(x) else f"{x:.3f}"


def _first_point(data: dict) -> dict | None:
    pts = data.get("points") or []
    return pts[0] if pts else None


def _oracle_evidence(point: dict | None) -> tuple[int, int, int]:
    """For a snapshot point: (cold n, distinct restore_ids, distinct boot_ids).

    The gap between the last two is the whole story: boot_id is frozen into the
    snapshot (few distinct values across many cold restores), while restore_id is
    minted post-restore (one per genuine cold start). Keying coldness on boot_id
    silently under-counts cold restores — and on GPU collapsed Phase 4 to n=0.
    """
    if not point:
        return (0, 0, 0)
    cold = _cold_trials(point)
    rids = {(t.get("timestamps") or {}).get("restore_id") for t in cold}
    bids = {(t.get("timestamps") or {}).get("boot_id") for t in cold}
    return (len(cold), len(rids), len(bids))


def _headline(results: dict[int, dict]) -> list[str]:
    """Lead with the methodological finding that makes this re-run worth reading."""
    lines = [
        "## Headline: the coldness oracle was the bug",
        "",
        "The previous run reported GPU snapshot-ON as `n=0` — read as 'no data'. It was",
        "not: every restored container reported an identical `boot_id`, so the coldness",
        "check flagged all of them warm. Reason: `boot_id` is a module global, set at",
        "import time, which for a snapshot happens **once at snapshot-creation** — so it",
        "is captured *into* the memory image and every restore returns the frozen value.",
        "The fix is an identity minted in the **post-restore** hook (`restore_id`), which",
        "runs after each restore and is not snapshotted. Evidence from this run:",
        "",
    ]
    if 2 in results:
        n, r, b = _oracle_evidence(_first_point(results[2]))
        if n:
            lines.append(
                f"- **CPU snapshot-ON:** {n} cold restores → {r} distinct `restore_id`s but "
                f"only {b} distinct `boot_id`s. The old oracle would have mislabeled "
                f"{n - b} of {n} as warm."
            )
    on_pt = next((p for p in results.get(4, {}).get("points", [])
                  if p["label"].upper().endswith("ON")), None)
    if on_pt:
        n, r, b = _oracle_evidence(on_pt)
        lines.append(
            f"- **GPU snapshot-ON ({on_pt['label']}):** recovered from n=0 to **{n}** cold "
            f"restores → {r} distinct `restore_id`s vs {b} distinct `boot_id`s."
        )
    lines += [
        "",
        "Two supporting fixes: exponential backoff on Modal's app-creation rate limit",
        "(previously dropped ~1 trial/phase silently), and median reporting + larger N so",
        "a single first-image-pull outlier can't drive the headline.",
        "",
    ]
    return lines


def _snapshot_table(results: dict[int, dict]) -> list[str]:
    rows = [
        "## Phase 1 vs Phase 2 — CPU cold start, snapshot OFF vs ON",
        "",
        "Wall-clock is the headline (client-side, around `.remote()`). `import_seconds`",
        "is in-function. **Caveat:** under snapshot-ON the in-function timestamps are",
        "frozen at snapshot-creation time, so `import_seconds` there reflects the original",
        "import, not this restored invocation — only wall-clock is meaningful for ON.",
        "",
        "| config | n | wall mean (s) | median | stdev | min | max | CV% | import mean (s) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    labels = {1: "snapshot OFF", 2: "snapshot ON"}
    for phase, label in labels.items():
        if phase not in results:
            continue
        pt = _first_point(results[phase])
        if not pt:
            continue
        w = _wall_stats(pt)
        imp = _import_stats(pt)
        rows.append(
            f"| {label} | {w.n} | {_fmt(w.mean)} | {_fmt(w.median)} | {_fmt(w.stdev)} | "
            f"{_fmt(w.min)} | {_fmt(w.max)} | {_fmt(w.cv_percent)} | {_fmt(imp.mean)} |"
        )
    rows.append("")
    if 1 in results and 2 in results:
        off = _wall_stats(_first_point(results[1]))
        on = _wall_stats(_first_point(results[2]))
        # Median is robust to the one-off first-image-pull outlier the mean is
        # sensitive to, so we headline the median speedup.
        if off.median and on.median and not math.isnan(off.median) and not math.isnan(on.median):
            rows.append(f"**Observed CPU snapshot speedup: {off.median / on.median:.1f}x** "
                        f"(wall-clock median, OFF/ON; mean ratio "
                        f"{off.mean / on.mean:.1f}x).")
            rows.append("")
    return rows


def _concurrency_table(results: dict[int, dict]) -> list[str]:
    if 3 not in results:
        return []
    rows = [
        "## Phase 3 — Concurrency fan-out (CPU): does the buffer hold?",
        "",
        "Flat mean + CV as concurrency rises ⇒ the cloud buffer absorbed the spike.",
        "Rising mean/CV ⇒ buffer ran dry / queueing. Wall stats are over **cold-only**",
        "trials so warm hits don't dilute the degradation; `cold%` (over all trials) is",
        "the buffer-health signal — the fraction that landed on a *fresh* container.",
        "",
        "| concurrency | cold n | wall mean (s) | median | stdev | CV% | cold% |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for pt in results[3].get("points", []):
        trials = [t for t in pt["trials"] if t.get("error") is None]
        w = _wall_stats(pt)  # cold-only
        cold_pct = (100.0 * sum(1 for t in trials if t.get("cold")) / len(trials)) if trials else math.nan
        rows.append(
            f"| {pt['label']} | {w.n} | {_fmt(w.mean)} | {_fmt(w.median)} | {_fmt(w.stdev)} | "
            f"{_fmt(w.cv_percent)} | {_fmt(cold_pct)} |"
        )
    rows.append("")
    return rows


def _gpu_table(results: dict[int, dict]) -> list[str]:
    if 4 not in results:
        return []
    rows = [
        "## Phase 4 — GPU cold start, snapshot OFF vs ON",
        "",
        "Workload = load Qwen2.5-0.5B to GPU + a short generation. Snapshot-ON captures",
        "CUDA context + model weights in VRAM. Restore time itself is below userspace —",
        "wall-clock is the proxy.",
        "",
        "| config | n | wall mean (s) | median | stdev | min | max | CV% |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    points = results[4].get("points", [])
    for pt in points:
        w = _wall_stats(pt)
        rows.append(
            f"| {pt['label']} | {w.n} | {_fmt(w.mean)} | {_fmt(w.median)} | {_fmt(w.stdev)} | "
            f"{_fmt(w.min)} | {_fmt(w.max)} | {_fmt(w.cv_percent)} |"
        )
    rows.append("")
    # Per-GPU-type OFF→ON speedup (labels look like "T4 OFF" / "T4 ON").
    by_type = _gpu_speedups(points)
    for gpu_type, (off, on) in by_type.items():
        if off.median and on.median and not math.isnan(off.median) and not math.isnan(on.median):
            rows.append(
                f"**{gpu_type} GPU snapshot speedup: {off.median / on.median:.1f}x** "
                f"(wall-clock median, OFF/ON; n_on={on.n})."
            )
    rows.append("")
    return rows


def _gpu_speedups(points: list[dict]) -> dict[str, tuple[Stats, Stats]]:
    """Group Phase-4 points into {gpu_type: (off_stats, on_stats)} by label prefix."""
    out: dict[str, tuple[Stats, Stats]] = {}
    by_type: dict[str, dict[str, dict]] = {}
    for pt in points:
        parts = pt["label"].split()
        if len(parts) != 2:
            continue
        gpu_type, mode = parts[0], parts[1].upper()
        by_type.setdefault(gpu_type, {})[mode] = pt
    for gpu_type, modes in by_type.items():
        if "OFF" in modes and "ON" in modes:
            out[gpu_type] = (_wall_stats(modes["OFF"]), _wall_stats(modes["ON"]))
    return out


def _summary(results: dict[int, dict]) -> list[str]:
    lines = [
        "## What we observed vs. what the blog claims",
        "",
    ]
    if 1 in results and 2 in results:
        off = _wall_stats(_first_point(results[1])).median
        on = _wall_stats(_first_point(results[2])).median
        if off and on and not math.isnan(off) and not math.isnan(on):
            lines.append(
                f"- CPU snapshot (Phase 1→2): blog claims ~10x host-side; we measured "
                f"**{off / on:.1f}x** on wall-clock median ({off:.2f}s → {on:.2f}s)."
            )
    if 3 in results:
        lines.append(
            "- Concurrency (Phase 3): see whether mean/CV stayed flat (buffer held) or "
            "rose (buffer ran dry) in the table above."
        )
    if 4 in results:
        for gpu_type, (off_s, on_s) in _gpu_speedups(results[4].get("points", [])).items():
            a, b = off_s.median, on_s.median
            if a and b and not math.isnan(a) and not math.isnan(b):
                lines.append(
                    f"- GPU snapshot (Phase 4, {gpu_type}): blog claims 4-10x device-side; "
                    f"we measured **{a / b:.1f}x** ({a:.2f}s OFF → {b:.2f}s ON median, "
                    f"n_on={on_s.n})."
                )
    lines += [
        "",
        "_Resolution caveat: numbers above are client wall-clock + coarse in-function_",
        "_timestamps only. We cannot see ImageFS/gVisor/driver init or snapshot-restore_",
        "_time from userspace, so no finer decomposition is claimed._",
        "",
    ]
    return lines


def render(results_dir: Path) -> str:
    results = load_results(results_dir)
    out = ["# flooz — RESULTS", "",
           "Reproducing Modal's cold-start curves on our own account. "
           "Headline = client wall-clock; in-function timestamps are coarse only.", ""]
    if not results:
        out.append("_No phase results found. Run a phase first._")
        return "\n".join(out)
    out += _headline(results)
    out += _snapshot_table(results)
    out += _concurrency_table(results)
    out += _gpu_table(results)
    out += _summary(results)
    return "\n".join(out)


def write_report(results_dir: Path) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    target = results_dir / "RESULTS.md"
    target.write_text(render(results_dir))
    return target
