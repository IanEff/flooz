# Justfile for common tasks


default: run

setup:
	uv sync

run:
	uv run python main.py

notebook:
	uv run jupyter lab

lint:
	uv run ruff check .

typecheck:
	uv run mypy


