# Contributing

Bug reports and pull requests are welcome.

## Setup

The project uses [uv](https://docs.astral.sh/uv/).

```console
uv sync                          # create .venv with the package and dev tools
uv run pre-commit install        # optional: run ruff and mypy on every commit
```

## Checks

CI runs these, and a pull request needs all of them to pass:

```console
uv run ruff check .              # lint
uv run ruff format --check .     # formatting
uv run mypy                      # types
uv run pytest                    # the whole suite
uv run pytest --cov --cov-report=term   # coverage, 95% minimum
```

Ruff does both lint and formatting. Don't add black or isort.

The suite has two parts:

- In-process tests drive Django's real WSGI and ASGI handlers. Run only these
  with `uv run pytest -m "not process"`.
- Tests marked `process` start real Gunicorn, Daphne and Celery processes.
  They listen on loopback only, on ports chosen at runtime, and need Linux.

To test against another supported Django or Gunicorn version:

```console
uv pip install "django~=5.2.0" "gunicorn~=23.0.0"
uv run --no-sync pytest
```

After a change to the request path, run the benchmark and compare with the
numbers in the README:

```console
uv run python benchmarks/overhead.py in-process
uv run python benchmarks/overhead.py server
```

## Code conventions

- Imports are absolute and at the top of the module. Ruff enforces this. The
  one exception is importing `_errors`, which needs the optional sentry-sdk;
  it carries `# noqa: PLC0415` and a comment saying so.
- Public modules (see "Public API" in the README) list their names in
  `__all__`. Everything else is in a module whose name starts with an
  underscore. All of `src/` is fully typed; mypy rejects an unannotated
  function.
- A change to a public name, a metric, a label, a setting key or a system
  check ID needs a CHANGELOG entry and follows the deprecation policy in the
  README.
- Tests use the real thing where they can: real handlers, real servers, the
  real SDK up to its transport. A mock stands in only where the real thing
  would be unsafe, such as binding a non-loopback address.
- Read metric values through the registry, as a scrape would, and assert on
  the change a request made. The default registry is shared by the whole test
  process.
- Made-up credentials for tests live in `tests/fakes.py`, assembled from parts
  so that no secret scanner flags the repository.
- Comments explain why, or what a future change could break by accident, not
  what the next line does.
- Nothing in code, tests or docs names a real service, host or customer.

## Changes

- Add a line to the `Unreleased` section of [CHANGELOG.md](CHANGELOG.md) for
  anything a user would notice.
- Keep a pull request to one change, and say in it how you tested it.
