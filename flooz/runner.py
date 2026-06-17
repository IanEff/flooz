"""Drives a phase: forces cold starts, runs N trials, verifies coldness, JSON.

Two cold-forcing strategies, both verified empirically by the per-container
``boot_id`` (a repeated id means the container was warm-reused, not cold):

* **Ephemeral** (snapshot-OFF, concurrency): a fresh ``app.run()`` per data
  point. A brand-new ephemeral app cannot route to a previous app's warm
  container, so the first invocation is guaranteed cold. App-setup overhead sits
  *outside* the wall-clock window, which wraps only ``.remote()``.

* **Deployed** (snapshot-ON): snapshots only exist for deployed apps, so we look
  the function up with ``from_name`` (requires ``modal deploy`` first), do a few
  discarded warmup cold starts so Modal actually generates the snapshots, then
  force cold between measured trials by waiting out ``scaledown_window`` so the
  container is reclaimed. Coldness is re-checked via ``boot_id``.

Nothing here mutates account state; it only submits compute and reads timings.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, TypeVar

import modal

from . import functions as fns
from .timing import InFunctionTimestamps, Trial, wall_clock

# How long to wait for a deployed container to scale to zero before we trust the
# next invocation to be cold. scaledown_window + generous margin for reclaim.
COLD_WAIT_SECONDS = fns.SCALEDOWN + 25
# Default discarded cold starts to let Modal build snapshots (docs: usually <5;
# CPU functions ~6 across worker types).
DEFAULT_SNAPSHOT_WARMUP = 6


def _timestamps(payload: dict) -> InFunctionTimestamps:
    return InFunctionTimestamps(
        boot_id=payload["boot_id"],
        boot_ts=payload["boot_ts"],
        t_container_entry=payload["t_container_entry"],
        t_post_import=payload["t_post_import"],
        t_first_work=payload["t_first_work"],
        snapshot_restored=payload.get("snapshot_restored", False),
        restore_id=payload.get("restore_id"),
    )


def _ident(payload: dict) -> str:
    """Coldness oracle for a returned payload.

    Prefer ``restore_id`` (minted post-restore, so it is NOT frozen into a
    memory snapshot). Falls back to module-global ``boot_id`` for plain
    (snapshot-OFF) functions, where a fresh import per cold start makes boot_id
    reliable. Using boot_id for snapshot-ON would be wrong: it is captured in the
    snapshot, so every restore reports an identical value and looks 'warm'.
    """
    return str(payload.get("restore_id") or payload["boot_id"])


# Modal app-creation is rate-limited; a fresh ephemeral app per trial can trip
# it. Retry with exponential backoff so we stop silently dropping samples.
_RATE_LIMIT_MARKERS = ("rate limit", "ratelimit", "resource exhausted")
_BACKOFF_SECONDS = (2.0, 4.0, 8.0)
_INTER_TRIAL_SLEEP = 1.5  # small gap between trials to stay under the limit

T = TypeVar("T")


def _is_rate_limit(exc: Exception) -> bool:
    return any(m in repr(exc).lower() for m in _RATE_LIMIT_MARKERS)


def _retry_on_rate_limit(fn: Callable[[], T]) -> T:
    """Run ``fn``; on a rate-limit error back off and retry, else re-raise."""
    last: Exception | None = None
    for delay in (0.0, *_BACKOFF_SECONDS):
        if delay:
            time.sleep(delay)
        try:
            return fn()
        except Exception as e:  # classify, then retry or re-raise
            if not _is_rate_limit(e):
                raise
            last = e
    assert last is not None
    raise last


@dataclass
class DataPoint:
    """All trials for one labelled configuration (e.g. 'phase1' or 'conc=8')."""

    label: str
    trials: list[Trial] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"label": self.label, "trials": [t.to_dict() for t in self.trials]}


# --- Ephemeral path (snapshot OFF) ------------------------------------------
def run_ephemeral_cold(remote_call: Callable[[], dict], runs: int) -> DataPoint:
    """One cold trial per fresh ephemeral app. ``remote_call`` invokes the fn."""
    dp = DataPoint(label="ephemeral")
    seen: set[str] = set()
    for i in range(runs):
        if i:
            time.sleep(_INTER_TRIAL_SLEEP)

        def _one_trial() -> tuple[float, dict]:
            with fns.app.run():
                with wall_clock() as t:
                    payload = remote_call()
            return t.seconds, payload

        try:
            seconds, payload = _retry_on_rate_limit(_one_trial)
            ts = _timestamps(payload)
            ident = _ident(payload)
            cold = ident not in seen
            seen.add(ident)
            dp.trials.append(
                Trial(wall_clock_seconds=seconds, cold=cold, timestamps=ts)
            )
        except Exception as e:  # keep going; a failed trial is data too
            dp.trials.append(Trial(wall_clock_seconds=float("nan"), cold=False, error=repr(e)))
    return dp


# --- Concurrency fan-out (snapshot OFF) -------------------------------------
def run_concurrency(levels: list[int], runs: int) -> list[DataPoint]:
    """For each concurrency level, fan out N cold starts at once via ``.spawn``.

    Per-call wall-clock = time from (near-simultaneous) submit to that call's
    result. Distinct boot_ids per level tells us how many *truly concurrent
    cold containers* Modal actually gave us — the empirical 'did the buffer
    hold?' signal.
    """
    points: list[DataPoint] = []
    for level in levels:
        dp = DataPoint(label=f"concurrency={level}")
        for r in range(runs):
            if r:
                time.sleep(_INTER_TRIAL_SLEEP)

            def _one_fanout() -> list[tuple[float, dict]]:
                out: list[tuple[float, dict]] = []
                with fns.app.run():
                    submit = time.perf_counter()
                    handles = [fns.cold_cpu.spawn() for _ in range(level)]
                    for h in handles:
                        payload = h.get()
                        out.append((time.perf_counter() - submit, payload))
                return out

            try:
                results = _retry_on_rate_limit(_one_fanout)
                seen: set[str] = set()
                for elapsed, payload in results:
                    ts = _timestamps(payload)
                    ident = _ident(payload)
                    cold = ident not in seen
                    seen.add(ident)
                    dp.trials.append(
                        Trial(wall_clock_seconds=elapsed, cold=cold, timestamps=ts)
                    )
            except Exception as e:
                dp.trials.append(
                    Trial(wall_clock_seconds=float("nan"), cold=False, error=repr(e))
                )
        points.append(dp)
    return points


# --- Deployed path (snapshot ON) --------------------------------------------
def _force_cold_then_call(remote_call: Callable[[], dict], last_ident: str | None,
                          max_retries: int = 3) -> tuple[float, dict]:
    """Wait for scale-to-zero, then invoke; retry if we still hit a warm box.

    Coldness is judged by ``_ident`` (restore_id for snapshot-ON, boot_id
    otherwise), not raw boot_id — see :func:`_ident`.
    """
    for attempt in range(max_retries):
        if attempt == 0 and last_ident is not None:
            time.sleep(COLD_WAIT_SECONDS)
        with wall_clock() as t:
            payload = remote_call()
        if _ident(payload) != last_ident:
            return t.seconds, payload
        time.sleep(COLD_WAIT_SECONDS)  # was warm; wait longer and retry
    return t.seconds, payload  # give up; caller will see cold=False


def run_deployed_cold(
    remote_call: Callable[[], dict], runs: int, warmup: int = DEFAULT_SNAPSHOT_WARMUP
) -> DataPoint:
    """Measure cold starts against a deployed (snapshot-capable) function.

    Does ``warmup`` discarded cold starts first so Modal generates snapshots,
    then ``runs`` measured cold trials.
    """
    dp = DataPoint(label="deployed")
    last_ident: str | None = None

    # Warmup: trigger snapshot creation; discard timings.
    for _ in range(warmup):
        try:
            _, payload = _force_cold_then_call(remote_call, last_ident)
            last_ident = _ident(payload)
        except Exception:
            break

    for _ in range(runs):
        try:
            seconds, payload = _force_cold_then_call(remote_call, last_ident)
            ts = _timestamps(payload)
            cold = _ident(payload) != last_ident
            last_ident = _ident(payload)
            dp.trials.append(Trial(wall_clock_seconds=seconds, cold=cold, timestamps=ts))
        except Exception as e:
            dp.trials.append(
                Trial(wall_clock_seconds=float("nan"), cold=False, error=repr(e))
            )
    return dp


# --- Deployed lookups (used by snapshot-ON phases) --------------------------
def deployed_cpu_call() -> dict:
    """Invoke the deployed snapshot-ON CPU class method."""
    Klass = modal.Cls.from_name(fns.APP_NAME, "SnapshotCPU")
    return Klass().run.remote()  # type: ignore[no-any-return]


def deployed_gpu_off_call(gpu_type: str = "T4") -> dict:
    """Invoke deployed snapshot-OFF GPU fn, overriding the accelerator at call time."""
    fn = modal.Function.from_name(fns.APP_NAME, "cold_gpu_off").with_options(gpu=gpu_type)
    return fn.remote()  # type: ignore[no-any-return]


def deployed_gpu_on_call(gpu_type: str = "T4") -> dict:
    """Invoke deployed snapshot-ON GPU class, overriding the accelerator at call time."""
    Klass = modal.Cls.from_name(fns.APP_NAME, "SnapshotGPU").with_options(gpu=gpu_type)
    return Klass().run.remote()  # type: ignore[no-any-return]
