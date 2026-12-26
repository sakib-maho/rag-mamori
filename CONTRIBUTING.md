# Contributing

## Setup

```sh
python -m venv .venv && . .venv/bin/activate
python -m pip install -e . -r constraints/dev.txt -r constraints/qdrant.txt
```

On Python 3.11 use `constraints/python-3.11.txt` instead of `qdrant.txt`.

The Qdrant tests need a running local Docker daemon and the pinned image:

```sh
docker pull "$(python -c 'from mamori.integrations.qdrant_server import IMAGE; print(IMAGE)')"
```

If LlamaIndex runs report `unexpected-error (LookupError)`, check whether your Python packages are in a
directory that other accounts can write to, as on GitHub's Ubuntu runners. NLTK then refuses the data
bundled with LlamaIndex. Use a virtual environment.

## Before you open a pull request

```sh
ruff format --check . && ruff check .
mypy
pytest
```

Tests for a library that is not installed, or for Qdrant without Docker, are skipped. Use `pytest -rs`
to see which ones. Set `MAMORI_REQUIRE_QDRANT=1` to make missing Qdrant prerequisites fail instead.

## Ground rules

- **Write the failing test first.** For a new check, add a defect to the reference adapter and show
  that the check catches it while the healthy reference still passes.
- **Never turn missing evidence into a pass.** If something was not observed, report it as incomplete.
- **Use the real library in an integration.** Subclass and delegate. Do not reimplement upstream
  behaviour, and do not declare a capability the library lacks.
- **Do not wait with sleeps.** Use a fault boundary.
- **Prove ownership.** An adapter for a server must create it, implement `verify_ownership()`, register
  its credentials with `env.secrets.add()`, and remove only what it created.
- **Read back independently.** Do not check a write through the client that made it.
- **Use synthetic data only.** Never add company documents, customer data or credentials.
- **Describe upstream behaviour carefully.** Give the version, link the report if there is one, and
  separate a documented guarantee from an expectation.

## Adding a library version

Run the integration tests against it. If they pass, add the version to `VERIFIED_VERSIONS` in the
adapter and update `constraints/` and `docs/findings.md`. If results changed, update the expected
values and explain the change in the pull request.

To move to a new Qdrant release, change `VERSION` and `DIGEST` together in `qdrant_server.py`.

## Releasing

1. Update the version in `pyproject.toml` and `src/mamori/__init__.py`, `CHANGELOG.md`, and the versions
   in the READMEs. Add `docs/release-notes/vX.Y.Z.md`.
2. When CI is green on `main`, push the tag `vX.Y.Z`. The release workflow publishes to PyPI through
   trusted publishing, then creates the GitHub release.

## Scope

Dashboards, hosted services, LLM evaluation and production scanning are out of scope.
