# Changelog

Notable changes in each release, newest first. Releases before 0.15.0 are described on the
[GitHub releases page](https://github.com/fastuuid/fastuuid/releases).

## 0.15.0 (unreleased)

### Breaking

- Requires Python 3.11 or newer: 3.8, 3.9 and 3.10 are past end of life. Older Pythons keep installing 0.14.0.
- Linux musl wheels need musl 1.2 or newer (`musllinux_1_2`); systems with older musl build from source.
- Building from source needs Rust 1.89 or newer.

### Added

- Python 3.15 wheels, and wheels for the free-threaded builds of 3.14 and 3.15. fastuuid runs without the GIL on
  them, so calls on different threads run in parallel.
- Wheels for armv7 Linux and Windows on Arm.
- `UUID(..., version=n)` accepts versions 6, 7 and 8, as `uuid.UUID` does from Python 3.14.
- Docstrings for every function, and a README covering the API and how fastuuid differs from the `uuid` module.

### Fixed

- `uuid1(node=..., clock_seq=...)` could return the same UUID twice when called from several threads at once.
  Timestamps now always move forward, as in `uuid.uuid1()`.
- `UUID(..., version=n)` ignored `version` when given `hex`, `fields` or `int`, and never set the variant. It now
  matches `uuid.UUID` for every form.
- `uuid1(clock_seq=...)` no longer fails when the system clock reads earlier than 1970.
- The PyPI page now shows the README and the BSD-3-Clause licence.
- The type hints (`fastuuid.pyi`) match the module.

### Changed

- `uuid1()` without a node looks up the machine's node once per process instead of on every call: about 5 times
  faster.
- Built with PyO3 0.30 and uuid 1.29. The source distribution includes `Cargo.lock`, so building it uses the
  dependency versions that were tested.
