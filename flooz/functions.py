"""The measured Modal app: cold-start workloads, snapshot on/off, CPU and GPU.

Decorator surface verified against modal 1.5.0 docs (2026-06-17):

* ``@app.function(enable_memory_snapshot=True)`` / ``@app.cls(enable_memory_snapshot=True)``
* ``@modal.enter(snap=True)``  -> runs *before* the snapshot is taken (captured).
* ``@modal.enter()`` (no args) -> runs *after* restore (NOT captured).
* GPU snapshots need BOTH ``enable_memory_snapshot=True`` AND
  ``experimental_options={"enable_gpu_snapshot": True}`` (alpha — must be enabled
  on the account).

Two hard truths baked into the design:

1. **Snapshots are a deployed-app feature.** Ephemeral ``app.run()`` turns
   snapshotting off, so the snapshot-ON entrypoints below are only meaningful
   after ``modal deploy``. The runner handles that split.
2. **Restore time is invisible to userspace.** For the snapshot-ON class, the
   ``t_container_entry`` / ``t_post_import`` timestamps are captured at
   *snapshot-creation* time and frozen into the snapshot, so on a restored cold
   start they do NOT reflect this invocation. Only client wall-clock does.
   We surface the in-function numbers anyway and label them honestly.
"""

from __future__ import annotations

import time
import uuid

import modal

# --- Per-container identity -------------------------------------------------
# Set once when this module is first imported *inside a container*. If two
# trials return the same BOOT_ID, they shared a (warm) container => not cold.
# For a snapshot-restored container these values are restored from the snapshot,
# which is exactly why we ALSO trust client wall-clock and not these alone.
BOOT_ID = uuid.uuid4().hex[:12]
BOOT_TS = time.time()

APP_NAME = "flooz"
app = modal.App(APP_NAME)

# Heavy-import images. `torch` is the blog's canonical "import torch" workload.
# CPU image pulls the smaller CPU-only wheel so image build/lazy-load is honest
# about library init rather than dominated by an enormous CUDA wheel.
cpu_image = modal.Image.debian_slim(python_version="3.12").pip_install(
    "torch", index_url="https://download.pytorch.org/whl/cpu"
)

# GPU workload is the blog's canonical benchmark: load a real small LLM onto the
# device. We BAKE the weights into the image at build time so a cold start
# measures load-to-GPU + CUDA-context init — not a multi-GB network download
# (which would swamp the snapshot-OFF baseline with variance).
MODEL_ID = "Qwen/Qwen2.5-0.5B"
gpu_image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install("torch", "transformers", "huggingface_hub")
    .run_commands(
        "python -c \"from huggingface_hub import snapshot_download; "
        f"snapshot_download('{MODEL_ID}')\""
    )
)

# Minimum allowed scaledown so deployed containers are reclaimed quickly,
# keeping the runner's "wait for scale-to-zero" cold-forcing loop short.
SCALEDOWN = 2


def _payload(
    t_entry: float,
    t_post: float,
    t_work: float,
    *,
    snapshot_restored: bool,
    restore_id: str | None = None,
) -> dict:
    """Uniform return shape consumed by the runner -> InFunctionTimestamps.

    ``restore_id`` is minted in the post-restore lifecycle hook (not captured in
    the snapshot) and is the coldness oracle for snapshot-ON containers; plain
    functions leave it ``None`` and the runner falls back to ``boot_id``.
    """
    return {
        "boot_id": BOOT_ID,
        "boot_ts": BOOT_TS,
        "t_container_entry": t_entry,
        "t_post_import": t_post,
        "t_first_work": t_work,
        "snapshot_restored": snapshot_restored,
        "restore_id": restore_id,
    }


def _cpu_workload(snapshot_restored: bool) -> dict:
    """Heavy import + trivial compute. Shared by the snapshot-off entrypoints."""
    t_entry = time.time()
    import torch  # type: ignore[import-not-found]  # the cost we characterize

    t_post = time.time()
    t_work = time.time()  # just before first real op
    _ = (torch.ones(8) * 2).sum().item()
    return _payload(t_entry, t_post, t_work, snapshot_restored=snapshot_restored)


# --- Phase 1 / Phase 3: snapshot OFF (CPU) ----------------------------------
@app.function(image=cpu_image, scaledown_window=SCALEDOWN)
def cold_cpu() -> dict:
    """Snapshot-OFF cold start: ``import torch`` happens on every boot.

    Used by Phase 1 (single) and Phase 3 (concurrency fan-out, via ``.map``).
    Cold is forced by running each trial in a fresh ephemeral app.
    """
    return _cpu_workload(snapshot_restored=False)


# --- Phase 2: snapshot ON (CPU) ---------------------------------------------
@app.cls(image=cpu_image, enable_memory_snapshot=True, scaledown_window=SCALEDOWN)
class SnapshotCPU:
    """Snapshot-ON: the heavy import is captured in the snapshot.

    ``load`` (snap=True) runs at snapshot-creation time, so its timestamps are
    frozen into the snapshot. ``after_restore`` (snap=False) runs after each
    restore. Deployed-only — meaningless under ephemeral ``app.run()``.
    """

    @modal.enter(snap=True)
    def load(self):
        self._t_entry = time.time()
        import torch  # type: ignore[import-not-found]

        self._torch = torch
        self._t_post = time.time()

    @modal.enter()
    def after_restore(self):
        # Runs post-restore (and once at creation), NOT captured in the snapshot.
        # The fresh uuid per restore is our coldness oracle: a warm-reused
        # container keeps the same id (this hook didn't re-run), a cold restore
        # gets a new one. Module-global BOOT_ID can't do this — it's frozen into
        # the snapshot, so every restore would report an identical value.
        self._restore_id = uuid.uuid4().hex[:12]

    @modal.method()
    def run(self) -> dict:
        t_work = time.time()
        _ = (self._torch.ones(8) * 2).sum().item()
        return _payload(
            self._t_entry,
            self._t_post,
            t_work,
            snapshot_restored=True,
            restore_id=getattr(self, "_restore_id", None),
        )


# --- Phase 4: GPU cold start, snapshot OFF and ON (BUDGET-GATED) -------------
# Workload = Modal's published benchmark: load Qwen2.5-0.5B onto the GPU and run
# a short generation. Weights are baked into `gpu_image`, so this measures
# load-to-GPU + CUDA-context init, not a network download. Snapshot-ON captures
# the loaded model in VRAM + CUDA context — the cost the blog claims to skip.
# GPU type (T4/A10) is overridden per-trial via `.with_options(gpu=...)`.
def _load_qwen(torch, dev):  # torch typed dynamically inside the container
    from transformers import (  # type: ignore[import-not-found]
        AutoModelForCausalLM,
        AutoTokenizer,
    )

    dtype = torch.float16 if dev == "cuda" else torch.float32
    tok = AutoTokenizer.from_pretrained(MODEL_ID)
    model = AutoModelForCausalLM.from_pretrained(MODEL_ID, torch_dtype=dtype).to(dev)
    return tok, model


def _qwen_generate(torch, tok, model, dev) -> None:
    ids = tok("Hello, world.", return_tensors="pt").to(dev)
    with torch.no_grad():
        _ = model.generate(**ids, max_new_tokens=8, do_sample=False)
    if dev == "cuda":
        torch.cuda.synchronize()


def _gpu_workload(snapshot_restored: bool) -> dict:
    t_entry = time.time()
    import torch  # type: ignore[import-not-found]

    t_post = time.time()  # after the heavy library import
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    tok, model = _load_qwen(torch, dev)
    t_work = time.time()  # after weights are resident on the device
    _qwen_generate(torch, tok, model, dev)
    return _payload(t_entry, t_post, t_work, snapshot_restored=snapshot_restored)


@app.function(image=gpu_image, gpu="T4", scaledown_window=SCALEDOWN)
def cold_gpu_off() -> dict:
    """GPU cold start, snapshot OFF: load Qwen to GPU on every boot."""
    return _gpu_workload(snapshot_restored=False)


@app.cls(
    image=gpu_image,
    gpu="T4",
    enable_memory_snapshot=True,
    experimental_options={"enable_gpu_snapshot": True},  # alpha
    scaledown_window=SCALEDOWN,
)
class SnapshotGPU:
    """GPU cold start, snapshot ON (CPU + GPU memory captured). Deployed-only."""

    @modal.enter(snap=True)
    def load(self):
        self._t_entry = time.time()
        import torch  # type: ignore[import-not-found]

        self._torch = torch
        dev = "cuda" if torch.cuda.is_available() else "cpu"
        # Load the model onto the device INSIDE the snapshot so the weights +
        # CUDA context land in the captured VRAM/memory image.
        self._tok, self._model = _load_qwen(torch, dev)
        self._dev = dev
        self._t_post = time.time()

    @modal.enter()
    def after_restore(self):
        # Post-restore identity (see SnapshotCPU.after_restore): the coldness
        # oracle that survives being snapshotted.
        self._restore_id = uuid.uuid4().hex[:12]

    @modal.method()
    def run(self) -> dict:
        t_work = time.time()
        _qwen_generate(self._torch, self._tok, self._model, self._dev)
        return _payload(
            self._t_entry,
            self._t_post,
            t_work,
            snapshot_restored=True,
            restore_id=getattr(self, "_restore_id", None),
        )


# --- Phase 0: cold-start forcing spike --------------------------------------
@app.function(scaledown_window=SCALEDOWN)
def boot_probe() -> dict:
    """Trivial, dependency-free probe: just reports container identity.

    The runner calls this repeatedly; distinct BOOT_IDs across trials prove the
    cold-forcing mechanism actually lands on fresh containers.
    """
    now = time.time()
    return _payload(now, now, now, snapshot_restored=False)
