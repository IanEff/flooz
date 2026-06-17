"""Timing primitives and summary statistics.

Two layers of timing:

1. **Client-side wall-clock** (the headline number): measured around the
   ``.remote()`` call from the orchestrator. This is what a customer actually
   feels and it captures scheduling / queue / buffer behaviour that in-function
   timing cannot see.

2. **In-function timestamps** (coarse decomposition only): a few epoch
   timestamps captured from *inside* the container and returned alongside the
   result. We can see import / first-work granularity and nothing finer.

Hard resolution limit: userspace cannot observe ImageFS lazy-load, libfuse,
gVisor ``runsc``, driver init, or — critically — memory-snapshot *restore*
time. ``restore_seconds`` is therefore NOT directly measurable; the only proxy
is ``wall_clock - first_userspace_timestamp``. We never fabricate it.
"""

from __future__ import annotations

import math
import statistics
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from typing import Iterator


@dataclass
class InFunctionTimestamps:
    """Coarse phase boundaries captured inside the container (epoch seconds).

    All fields are absolute ``time.time()`` values so the orchestrator can also
    relate them to its own clock if needed. Derived durations live in
    :meth:`derive`.
    """

    boot_id: str  # per-container identity; stable for a container's lifetime
    boot_ts: float  # when this container's process first imported our module
    t_container_entry: float  # first line of the measured body / lifecycle hook
    t_post_import: float  # after the heavy imports complete
    t_first_work: float  # just before the first real operation
    snapshot_restored: bool = False  # True if this run came back from a snapshot
    # Identity minted in the POST-restore hook, so it is NOT captured in the
    # snapshot. Unlike boot_id (a module global that gets frozen into the memory
    # image — every restore reports the same value), this is unique per restore,
    # making it the only reliable coldness oracle for snapshot-ON containers.
    restore_id: str | None = None

    def derive(self) -> dict[str, float]:
        """Durations we can honestly compute from the timestamps above."""
        return {
            "import_seconds": self.t_post_import - self.t_container_entry,
            "first_work_seconds": self.t_first_work - self.t_post_import,
            # Time from this container's first breath to entering the measured
            # body. Near-zero for snapshot-off cold starts; for snapshot-on it
            # is meaningless because import happened at snapshot-creation time.
            "entry_lag_seconds": self.t_container_entry - self.boot_ts,
        }


@dataclass
class Trial:
    """One measured cold (or warm) invocation."""

    wall_clock_seconds: float
    cold: bool  # did this land on a fresh container? (verified via boot_id)
    timestamps: InFunctionTimestamps | None = None
    error: str | None = None

    def to_dict(self) -> dict:
        d: dict[str, object] = {
            "wall_clock_seconds": self.wall_clock_seconds,
            "cold": self.cold,
            "error": self.error,
        }
        if self.timestamps is not None:
            d["timestamps"] = asdict(self.timestamps)
            d["derived"] = self.timestamps.derive()
        return d


@dataclass
class Stats:
    """mean / stdev / min / max / coefficient-of-variation for a sample."""

    n: int
    mean: float
    median: float  # robust to the first-image-pull outlier the mean is sensitive to
    stdev: float
    min: float
    max: float
    cv_percent: float  # 100 * stdev / mean — the run-to-run variance signal

    @classmethod
    def from_samples(cls, samples: list[float]) -> "Stats":
        clean = [s for s in samples if s is not None and not math.isnan(s)]
        if not clean:
            return cls(0, math.nan, math.nan, math.nan, math.nan, math.nan, math.nan)
        mean = statistics.fmean(clean)
        stdev = statistics.stdev(clean) if len(clean) > 1 else 0.0
        cv = (100.0 * stdev / mean) if mean else math.nan
        return cls(
            n=len(clean),
            mean=mean,
            median=statistics.median(clean),
            stdev=stdev,
            min=min(clean),
            max=max(clean),
            cv_percent=cv,
        )

    def to_dict(self) -> dict:
        return asdict(self)


@contextmanager
def wall_clock() -> Iterator["_Elapsed"]:
    """Measure wall-clock seconds around a block.

    Usage::

        with wall_clock() as t:
            result = fn.remote()
        print(t.seconds)
    """
    holder = _Elapsed()
    start = time.perf_counter()
    try:
        yield holder
    finally:
        holder.seconds = time.perf_counter() - start


@dataclass
class _Elapsed:
    seconds: float = field(default=0.0)
