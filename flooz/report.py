"""Aggregate per-phase trial JSON into a human-readable RESULTS.md.

Tables produced (only for phases that have data on disk):

* Phase 1 vs Phase 2 — snapshot OFF/ON wall-clock + in-function import_seconds.
* Phase 3 — CV-vs-concurrency (does the cloud buffer hold?).
* Phase 4 — GPU snapshot OFF/ON.

Plus a short, honest "observed vs. blog claims" paragraph — the interview
talking point — filled with the numbers we actually measured.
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


def _snapshot_table(results: dict[int, dict]) -> list[str]:
    rows = [
        "## Phase 1 vs Phase 2 — CPU cold start, snapshot OFF vs ON",
        "",
        "Wall-clock is the headline (client-side, around `.remote()`). `import_seconds`",
        "is in-function. **Caveat:** under snapshot-ON the in-function timestamps are",
        "frozen at snapshot-creation time, so `import_seconds` there reflects the original",
        "import, not this restored invocation — only wall-clock is meaningful for ON.",
        "",
        "| config | n | wall mean (s) | stdev | min | max | CV% | import mean (s) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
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
            f"| {label} | {w.n} | {_fmt(w.mean)} | {_fmt(w.stdev)} | {_fmt(w.min)} | "
            f"{_fmt(w.max)} | {_fmt(w.cv_percent)} | {_fmt(imp.mean)} |"
        )
    rows.append("")
    if 1 in results and 2 in results:
        off = _wall_stats(_first_point(results[1]))
        on = _wall_stats(_first_point(results[2]))
        if off.mean and on.mean and not math.isnan(off.mean) and not math.isnan(on.mean):
            rows.append(f"**Observed CPU snapshot speedup: {off.mean / on.mean:.1f}x** "
                        f"(wall-clock mean, OFF/ON).")
            rows.append("")
    return rows


def _concurrency_table(results: dict[int, dict]) -> list[str]:
    if 3 not in results:
        return []
    rows = [
        "## Phase 3 — Concurrency fan-out (CPU): does the buffer hold?",
        "",
        "Flat mean + CV as concurrency rises ⇒ the cloud buffer absorbed the spike.",
        "Rising mean/CV ⇒ buffer ran dry / queueing. `cold%` is the fraction of",
        "invocations that landed on a *fresh* container (verified by boot id).",
        "",
        "| concurrency | n | wall mean (s) | stdev | CV% | cold% |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for pt in results[3].get("points", []):
        trials = [t for t in pt["trials"] if t.get("error") is None]
        w = Stats.from_samples([t["wall_clock_seconds"] for t in trials])
        cold_pct = (100.0 * sum(1 for t in trials if t.get("cold")) / len(trials)) if trials else math.nan
        rows.append(
            f"| {pt['label']} | {w.n} | {_fmt(w.mean)} | {_fmt(w.stdev)} | "
            f"{_fmt(w.cv_percent)} | {_fmt(cold_pct)} |"
        )
    rows.append("")
    return rows


def _gpu_table(results: dict[int, dict]) -> list[str]:
    if 4 not in results:
        return []
    rows = [
        "## Phase 4 — GPU cold start (T4), snapshot OFF vs ON",
        "",
        "The headline device-side number. Snapshot-ON captures CUDA context + VRAM",
        "state. Restore time itself is below userspace — wall-clock is the proxy.",
        "",
        "| config | n | wall mean (s) | stdev | min | max | CV% |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for pt in results[4].get("points", []):
        w = _wall_stats(pt)
        rows.append(
            f"| {pt['label']} | {w.n} | {_fmt(w.mean)} | {_fmt(w.stdev)} | "
            f"{_fmt(w.min)} | {_fmt(w.max)} | {_fmt(w.cv_percent)} |"
        )
    rows.append("")
    return rows


def _talking_point(results: dict[int, dict]) -> list[str]:
    lines = [
        "## What we observed vs. what the blog claims",
        "",
    ]
    if 1 in results and 2 in results:
        off = _wall_stats(_first_point(results[1])).mean
        on = _wall_stats(_first_point(results[2])).mean
        if off and on and not math.isnan(off) and not math.isnan(on):
            lines.append(
                f"- CPU snapshot (Phase 1→2): blog claims ~10x host-side; we measured "
                f"**{off / on:.1f}x** on wall-clock ({off:.2f}s → {on:.2f}s mean)."
            )
    if 3 in results:
        lines.append(
            "- Concurrency (Phase 3): see whether mean/CV stayed flat (buffer held) or "
            "rose (buffer ran dry) in the table above."
        )
    if 4 in results:
        g = results[4].get("points", [])
        if len(g) == 2:
            a = _wall_stats(g[0]).mean
            b = _wall_stats(g[1]).mean
            if a and b and not math.isnan(a) and not math.isnan(b):
                hi, lo = max(a, b), min(a, b)
                lines.append(
                    f"- GPU snapshot (Phase 4): blog claims 4-10x device-side; we measured "
                    f"**{hi / lo:.1f}x** ({hi:.2f}s → {lo:.2f}s mean)."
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
    out += _snapshot_table(results)
    out += _concurrency_table(results)
    out += _gpu_table(results)
    out += _talking_point(results)
    return "\n".join(out)


def write_report(results_dir: Path) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    target = results_dir / "RESULTS.md"
    target.write_text(render(results_dir))
    return target
