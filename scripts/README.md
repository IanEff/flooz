# Scripts

## `run.py` — the flooz phase runner CLI

Drives the cold-start measurement phases against Modal. See the top-level
`README.md` for the full walkthrough; quick version:

```fish
# Plan + cost for everything, submit nothing
uv run python scripts/run.py --phase all --gpu --dry-run

# Prove cold-start forcing works (≈ free)
uv run python scripts/run.py --phase 0 --runs 5

# The CPU snapshot story (deploy first for Phase 2)
modal deploy flooz/functions.py
uv run python scripts/run.py --phase 1,2

# Rebuild the results table
uv run python scripts/run.py --report
```

Run `uv run python scripts/run.py --help` for all flags.
