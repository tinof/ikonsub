# CI calls uv directly, not this Makefile. Keep .github/workflows/ci.yml in sync.

.DEFAULT_GOAL := default

# Use only the checked-in uv.toml, so user or system uv settings never reach uv.lock.
# A one-off override still works: UV_EXCLUDE_NEWER="30 days" make upgrade
UV_CONFIG_FILE := $(CURDIR)/uv.toml
export UV_CONFIG_FILE

# instructions/ is left out: it holds Finnish and Greek text, and its wording is part of the prompt.
CODESPELL_PATHS := PySubtrans scripts tools tests docs readme.md CLAUDE.md CHANGELOG.md ROADMAP.md

.PHONY: default install fmt check lint lint-check typecheck test test-one upgrade build clean

default: install fmt check

install:
	uv sync --all-extras --all-groups

# Format and auto-fix. Changes files.
fmt:
	uv run codespell --write-changes $(CODESPELL_PATHS)
	uv run ruff check --fix
	uv run ruff format

# The full gate, the same as CI. Never changes files.
check: lint-check
	uv run --locked pytest

# The gate without the tests. Never changes files, including uv.lock.
lint-check:
	uv lock --check
	uv run --locked codespell $(CODESPELL_PATHS)
	uv run --locked ruff check
	uv run --locked ruff format --check
	uv run --locked basedpyright

typecheck:
	uv run basedpyright

lint: fmt typecheck

test:
	uv run pytest

# Run the tests that match a name: make test-one PATTERN=merge
# The pattern goes through the environment, so make and the shell never run it as code.
unexport PATTERN
test-one: export TEST_PATTERN := $(value PATTERN)
test-one:
	@test -n "$$TEST_PATTERN" || { echo "usage: make test-one PATTERN=<name>" >&2; exit 2; }
	uv run pytest -k "$$TEST_PATTERN"

# Upgrade the dependencies, within the 14-day wait of uv.toml.
upgrade:
	uv sync --upgrade --all-extras --all-groups

build: install
	uv build --no-build-isolation

clean:
	rm -rf dist .pytest_cache .ruff_cache .venv
	find . -type d -name "__pycache__" -exec rm -rf {} +
