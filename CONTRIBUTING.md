# Contributing to fastuuid

Every pull request is tested on Linux, macOS and Windows, and the wheels are built for every platform. PRs are
welcome.

Development needs Rust and [uv](https://docs.astral.sh/uv/). `uv run` builds the extension, rebuilding when the Rust
sources change, and installs the development tools:

```bash
uv run pytest                              # all tests, including benchmarks
uv run pytest --benchmark-disable          # skip the benchmark timing
uv run --python 3.15t pytest               # another Python: 3.11 to 3.15, or 3.14t/3.15t free-threaded
uv run ruff format . && uv run ruff check .
uv run ty check                            # type-checks the tests against fastuuid.pyi
cargo fmt && cargo clippy --all-targets -- -D warnings
cargo test                                 # the Rust unit tests; PYO3_PYTHON=path/to/python picks the Python
```

To test every supported Python, as CI does, install them, then give each its own environment so switching does not
rebuild one shared `.venv` each time. `+gil` asks for the standard build, as a plain `3.14` may find a
free-threaded one; uv does not download for `+gil`, hence the install:

```bash
uv python install 3.11 3.12 3.13 3.14 3.14t 3.15 3.15t
for v in 3.11+gil 3.12+gil 3.13+gil 3.14+gil 3.14t 3.15+gil 3.15t; do
    UV_PROJECT_ENVIRONMENT=.venv-$v uv run --python $v pytest --benchmark-disable || break
done
```

The property-based tests run 2,000 examples each by default (the `ci` Hypothesis profile). Set
`HYPOTHESIS_PROFILE=dev` for 100 while iterating. The fork tests run only where `os.fork` exists, so not on
Windows.

The Rust code is in `src/lib.rs`; `fastuuid.pyi` holds the type hints and must be kept in step with it. `build.rs`
exposes PyO3's `Py_GIL_DISABLED` setting to the code, for the parts that differ on free-threaded Python.

## Releasing

1. Update dependencies if due: `cargo update` and `uv lock --upgrade`, then run the checks above.
2. Set the new version in `Cargo.toml` (the package takes its version from there), give its `CHANGELOG.md` section
   the release date, and merge to `master`. Note changes in `CHANGELOG.md` as they are merged, under the next
   version.
3. Tag the merge commit with the bare version number, for example `0.15.0`, and push the tag. CI builds every wheel
   and the sdist, and publishes them to PyPI once all of them have built.
4. Create the GitHub release for the tag, with that version's `CHANGELOG.md` section as its notes.
