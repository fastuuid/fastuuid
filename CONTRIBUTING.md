# Contributing to fastuuid

Every pull request is tested on Linux, macOS and Windows, and the wheels are built for every platform. PRs are
welcome.

To keep pull request runs quick, they build the wheels for Python 3.11, 3.15 and 3.15t only. Pushes to `master` and
release tags build them for every Python; to do the same for a branch, which never publishes anything, run
`gh workflow run ci-cd.yml --ref <branch>` or use "Run workflow" on the repository's Actions tab.

Development needs Rust and [uv](https://docs.astral.sh/uv/). [just](https://just.systems/) is optional: its recipes
are shortcuts for the commands below (`just --list`).

### One Python, while working

`uv run` builds the extension into the project's `.venv`, rebuilding it when the Rust sources change, and installs
the development tools:

```bash
uv run pytest                                # all tests, benchmarks included  (just test)
uv run pytest --benchmark-disable -k pickle  # any pytest arguments            (just test ...)
uv run ruff format . && uv run ruff check .  # (just format writes the fixes)
uv run ty check                              # type-checks the tests against fastuuid.pyi
cargo fmt && cargo clippy --all-targets -- -D warnings
uv run --managed-python cargo test           # Rust unit tests; PYO3_PYTHON=path/to/python picks the Python
```

The Rust unit tests link with libpython, which uv's own Pythons ship and a system Python may not: hence
`--managed-python`, which replaces a `.venv` made from a system Python.

### Every Python, as CI does

[nox](https://nox.thea.codes/) runs the sessions in `noxfile.py`, which cover what CI checks: the tests on each
supported Python (3.11 to 3.15, and 3.14t and 3.15t without the GIL), ruff, ty for each Python version, and the Rust
checks built with and without the GIL (CI runs these without nox, and the Rust unit tests with the GIL only). The
benchmarks run there once each as plain tests, without timing them: pass `-- --benchmark-enable` to measure. Each Python
gets its own environment under `.nox/`, so switching between them rebuilds nothing; uv installs any Python that is
missing. nox comes from its own dependency group, so running it does not build fastuuid into `.venv`:

```bash
uv run --only-group nox nox -r                          # everything                      (just qa)
uv run --only-group nox nox -r -s lint rust tests-3.11  # all, but tests on one Python    (just qa 3.11)
uv run --only-group nox nox -r -s tests                 # the tests on every Python       (just test-all)
uv run --only-group nox nox -r -s tests-3.11 -- -x      # one Python, arguments to pytest (just test-on 3.11 -x)
uv run --only-group nox nox -r -s lint rust             # ruff, ty and the Rust checks    (just lint, just rust)
uv run --only-group nox nox --list                      # the sessions                    (just sessions)
```

`-r` keeps the environments between runs, reinstalling fastuuid into them when the sources change.

The property-based tests run 2,000 examples each by default (the `ci` Hypothesis profile). Set
`HYPOTHESIS_PROFILE=dev` for 100 while iterating. The fork tests run only where `os.fork` exists, so not on
Windows.

The Rust code is in `src/lib.rs`; `fastuuid.pyi` holds the type hints and must be kept in step with it. `build.rs`
exposes PyO3's `Py_GIL_DISABLED` setting to the code, for the parts that differ on free-threaded Python.

## Releasing

1. Update dependencies if due: `cargo update` and `uv lock --upgrade`, then run every check (`just qa`).
2. Set the new version in `Cargo.toml` (the package takes its version from there), run `cargo update -p fastuuid` and
   commit `Cargo.lock` with it (it records the version too, and CI builds with `--locked`), give the version's
   `CHANGELOG.md` section the release date, and merge to `master`. Note changes in `CHANGELOG.md` as they are merged,
   under the next version.
3. Tag the merge commit with the bare version number, for example `0.15.0`, and push the tag. CI builds every wheel
   and the sdist, and publishes them to PyPI once all of them have built; it refuses to if the tag differs from the
   version in `Cargo.toml`. If the upload stops partway, use "Re-run failed jobs", never "Re-run all jobs": rebuilt
   wheels have other hashes, and uv stops at the first one that differs from the file on PyPI.
4. Create the GitHub release for the tag, with that version's `CHANGELOG.md` section as its notes.
