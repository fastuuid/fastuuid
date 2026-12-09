# https://just.systems/man/en/
#
# Optional shortcuts; CONTRIBUTING.md gives the plain commands they run. Two ways to test:
#   - one Python, quickly: `just pytest ...`, in the project's .venv (`uv run pytest`)
#   - several, as CI does: `just test`, `just test 3.11`, `just qa`, through the sessions in noxfile.py, each version
#     in its own environment under .nox/
# A change to what is checked belongs in noxfile.py; this file follows it.

# cmd.exe starts quickly on Windows; recipe lines therefore stay single commands, without globs.
[windows]
set shell := ["cmd.exe", "/c"]
[unix]
set shell := ["bash", "-c"]

set minimum-version := "1.27.0"  # [group]

# Keep the nox environments between runs (-r); `just reuse="" qa` rebuilds them, `just reuse="-R" test` also skips
# reinstalling into them.
reuse := "-r"
nox := "uv run --only-group nox nox " + reuse

# list recipes
default:
    @just --list

# pytest on one Python in the project's .venv, with any pytest arguments: `just pytest -k pickle`
[group('test')]
pytest *args:
    uv run pytest {{args}}

# the tests on every Python CI tests, or on one (`just test 3.11`, `just test 3.15t`); arguments after it go to pytest
[group('test')]
test py="" *args:
    {{nox}} -s {{ if py != "" { "tests-" + py } else { "tests" } }} {{ if args != "" { "-- " + args } else { "" } }}

# the benchmarks only, on the project's .venv
[group('test')]
bench *args:
    uv run pytest tests/test_benchmarks.py {{args}}

# everything CI checks before building wheels: lint, rust and tests on every Python
[group('qa')]
qa:
    {{nox}}

# ruff, and ty for each Python version
[group('qa')]
lint:
    {{nox}} -s lint

# rustfmt, clippy and the Rust unit tests, with and without the GIL
[group('qa')]
rust:
    {{nox}} -s rust

# fix what ruff can and format Python and Rust (writes files)
[group('qa')]
format:
    uv run ruff check --fix .
    uv run ruff format .
    cargo fmt

# the nox sessions
[group('dev')]
sessions:
    uv run --only-group nox nox --list
