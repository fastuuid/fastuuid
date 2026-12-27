# https://just.systems/man/en/
#
# Optional shortcuts; CONTRIBUTING.md gives the plain commands they run. Which Python a recipe runs on:
#   - test, bench: the project's .venv, one Python, quickly (`uv run pytest`)
#   - test-on 3.11, qa 3.11: the named Python, through nox
#   - test-all, qa: every Python CI tests, through nox
#   - lint, rust: always Python 3.14 (rust both with and without the GIL)
# nox keeps each Python's environment under .nox/. A change to what is checked belongs in noxfile.py; this file
# follows it.

# cmd.exe starts quickly on Windows; recipe lines therefore stay single commands, without globs.
set windows-shell := ["cmd.exe", "/c"]
set shell := ["bash", "-c"]

# Needs just 1.27.0 or later, for [group]. Not `set minimum-version`: versions before 1.54.0 reject that setting.

# Keep the nox environments between runs (-r); `just reuse="" qa` rebuilds them, `just reuse="-R" test-on 3.11` also
# skips reinstalling into them.
reuse := "-r"
nox := "uv run --only-group nox nox " + reuse

# list recipes
default:
    @just --list

# Quote an argument with spaces twice, as the shell that runs the recipe splits it again:
# `just test -k "\"pickle or hash\""`
# pytest in the project's .venv (one Python), with any pytest arguments: `just test -k pickle`
[group('test')]
test *args:
    uv run pytest {{args}}

# pytest on one Python, in its own nox environment, benchmarks unmeasured: `just test-on 3.11 -k pickle`
[group('test')]
test-on py *args:
    {{nox}} -s tests-{{py}} {{ if args != "" { "-- " + args } else { "" } }}

# pytest on every Python CI tests, each in its own nox environment, benchmarks unmeasured; arguments go to pytest
[group('test')]
test-all *args:
    {{nox}} -s tests {{ if args != "" { "-- " + args } else { "" } }}

# the benchmarks only, in the project's .venv
[group('test')]
bench *args:
    uv run pytest tests/test_benchmarks.py {{args}}

# everything CI checks before building wheels: lint, rust, and the tests on every Python or on one (`just qa 3.11`)
[group('qa')]
qa py="":
    {{nox}} {{ if py != "" { "-s lint rust tests-" + py } else { "" } }}

# ruff, and ty checking against each supported Python version; runs on Python 3.14
[group('qa')]
lint:
    {{nox}} -s lint

# rustfmt, clippy and the Rust unit tests, built against Python 3.14 with and without the GIL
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
