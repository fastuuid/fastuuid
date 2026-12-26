"""The checks CI runs, for running them locally on every supported Python: `uv run --only-group nox nox`.

For one Python, `uv run pytest` in the project's `.venv` is quicker; nox is for the whole set, each in its own
environment under `.nox/`, kept between runs with `-r`. CONTRIBUTING.md has the details; `just --list` the shortcuts.

- `tests-3.11` ... `tests-3.15t`: pytest, passing on any arguments after `--` (`nox -s tests-3.11 -- -k pickle`);
  the benchmarks run once each, unmeasured
- `lint`: ruff, and ty for each Python version
- `rust(gil)`, `rust(free-threaded)`: rustfmt, clippy and the Rust unit tests, built against a Python with and one
  without the GIL, as the code differs between them
"""

import nox

# The versions of CI's test matrix
PYTHONS = ["3.11", "3.12", "3.13", "3.14", "3.15", "3.14t", "3.15t"]
LINT_PYTHON = "3.14"

nox.options.default_venv_backend = "uv"
nox.options.sessions = ["lint", "rust", "tests"]


def _uv_python(session: nox.Session, version: str) -> str:
    """Install `version` with uv if it is missing, and return the request that finds exactly it: a plain "3.14" may
    find a free-threaded 3.14, so the standard build is asked for as "3.14+gil" (for which uv never downloads)."""
    session.run_install("uv", "python", "install", "--quiet", version)
    return version if version.endswith("t") else f"{version}+gil"


def _cargo_target(version: str) -> dict[str, str]:
    """A Cargo build directory per Python: PyO3 is compiled for one Python, so a shared one rebuilt on each switch."""
    return {"CARGO_TARGET_DIR": f"target/nox-{version}"}


@nox.session(python=PYTHONS)
def tests(session: nox.Session) -> None:
    version = str(session.python)
    session.env.update(_cargo_target(version))
    # Builds fastuuid from the working tree into the session's environment, with the dev tools as uv.lock pins them.
    # `uv sync` replaces the environment's interpreter if nox made it with another one.
    session.run_install(
        "uv",
        "sync",
        "--locked",
        f"--python={_uv_python(session, version)}",
        env={"UV_PROJECT_ENVIRONMENT": session.virtualenv.location},
    )
    # The benchmarks run once each, as plain tests: their timings are for one Python at a time (`uv run pytest
    # tests/test_benchmarks.py`), and measuring on every Python would take minutes. `-- --benchmark-enable` measures.
    session.run("pytest", "--benchmark-disable", *session.posargs)


@nox.session(python=LINT_PYTHON)
def lint(session: nox.Session) -> None:
    session.env.update(_cargo_target(LINT_PYTHON))
    session.run_install(
        "uv",
        "sync",
        "--locked",
        f"--python={_uv_python(session, LINT_PYTHON)}",
        env={"UV_PROJECT_ENVIRONMENT": session.virtualenv.location},
    )
    # ruff checks against `requires-python`, whichever Python runs it. ty checks against one Python version, by
    # default the environment's, and the standard library differs between versions (uuid.uuid7 from 3.14), so it
    # checks each; the types do not differ without the GIL.
    session.run("ruff", "format", "--check", ".")
    session.run("ruff", "check", ".")
    for version in dict.fromkeys(python.removesuffix("t") for python in PYTHONS):
        session.run("ty", "check", "--python-version", version)


@nox.session(venv_backend="none")
@nox.parametrize("version", [nox.param(LINT_PYTHON, id="gil"), nox.param(f"{LINT_PYTHON}t", id="free-threaded")])
def rust(session: nox.Session, version: str) -> None:
    # PyO3 builds against the Python that PYO3_PYTHON names. One of uv's own, whose libpython the test binary links
    # with: uv would otherwise find the Python of `.venv`, and a system Python may come without that library.
    python = session.run(
        "uv", "python", "find", "--managed-python", _uv_python(session, version), silent=True, external=True
    )
    session.env.update({"PYO3_PYTHON": str(python).strip(), **_cargo_target(version)})
    session.run("cargo", "fmt", "--check", external=True)
    session.run("cargo", "clippy", "--locked", "--all-targets", "--", "-D", "warnings", external=True)
    session.run("cargo", "test", "--locked", external=True)
