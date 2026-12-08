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
- `uuid6()` and `uuid8()`, as in the `uuid` module from Python 3.14, on every supported Python.
- The rest of the `uuid` module's API: the `clock_seq` and `is_safe` properties, `UUID(..., is_safe=...)`, the
  `NAMESPACE_*`, `NIL` and `MAX` constants, the variant names, `SafeUUID`, and `fastuuid.__version__`.
- `uuid3()` and `uuid5()` take a `str` name (encoded as UTF-8, as the `uuid` module does) or any bytes-like name,
  and a `uuid.UUID` as the namespace.
- `UUID(fields=...)` takes any sequence of six ints, not only a tuple. UUIDs support weak references, and a
  subclass's repr names the subclass.
- Docstrings for every function, and a README covering the API and how fastuuid differs from the `uuid` module.

### Fixed

- `uuid1(node=..., clock_seq=...)` could return the same UUID twice when called from several threads at once.
  Every version 1 UUID (`uuid1()` and `uuid_v1mc()`) now takes its timestamp from one process-wide sequence that
  always moves forward, as in `uuid.uuid1()`, so no two from a process share a timestamp.
- `uuid1()` without `clock_seq` continued a process-wide counter, which a forked child (multiprocessing, gunicorn,
  celery) inherited and repeated. It now picks a random clock sequence for each call, as `uuid.uuid1()` does.
- `UUID(..., version=n)` ignored `version` when given `hex`, `fields` or `int`, and never set the variant. It now
  matches `uuid.UUID` for every form, including its errors: `ValueError` for a version outside 1 to 8, checked
  after the value's form.
- `uuid1()` and `uuid_v1mc()` no longer fail when the system clock reads earlier than 1970.
- `uuid1(node=...)` with a node wider than 48 bits silently dropped the extra bits, returning a UUID with a different
  node. It now raises `ValueError`, as `uuid.uuid1()` does.
- `uuid1()` and `uuid6()` raised `OverflowError` for a `clock_seq` that is negative or above 65535. They now keep its
  low 14 bits, as the `uuid` module does; `uuid6()` likewise keeps the low 48 bits of any node.
- `UUID(int=...)` outside 128 bits, `UUID(fields=...)` with a negative node and `UUID(..., version=...)` with a huge
  version raise the same `ValueError` as `uuid.UUID`, instead of `OverflowError` or a different message.
- `UUID("{...}")` with the 32 digits inside braces but no hyphens is accepted, as `uuid.UUID` accepts it.
- `UUID` objects can be pickled with protocols 0 and 1 too. Pickles made by earlier versions still load, and the
  ones made now load in earlier versions.
- A bulk function asked for more UUIDs than memory can hold crashed the process, or raised `PanicException`, which
  `except Exception` does not catch. It now raises `MemoryError`.
- `uuid4()` and `uuid7()` raised `PanicException` if the OS could not supply random bytes, and `uuid7()` if the clock
  read earlier than 1970. Random failures now raise `OSError`, and `uuid7()` works with any clock.
- A string with a lone surrogate gave `UnicodeEncodeError`; it now gives the usual "badly formed hexadecimal UUID
  string" `ValueError`.
- The PyPI page now shows the README and the BSD-3-Clause licence.
- The type hints (`fastuuid.pyi`) match the module.

### Changed

- A `fastuuid.UUID` now equals, sorts and hashes with a `uuid.UUID` of the same value, so the two mix in sets, dicts
  and sorting. `hash(u)` is now `hash(u.int)`, as for `uuid.UUID`.
- `uuid7()` no longer takes a lock: one atomic holds the millisecond and a 16-bit counter (RFC 9562 section 6.2,
  method 1), and the rest is random from the OS. Threads on free-threaded Python no longer wait on each other, and a
  child forked while another thread was making UUIDs can no longer hang on its first `uuid7()`.
- The bulk functions fetch random bytes from the OS in batches instead of once per UUID: `uuid4_bulk()` is about 40%
  faster with the GIL and 3 times faster on free-threaded Python.
- `uuid1()` without a node reads `uuid.getnode()` once per process instead of on every call, about 4 times faster.
  Patching `uuid.getnode` after the first call no longer affects it.
- Built with PyO3 0.30 and uuid 1.29. The source distribution includes `Cargo.lock`, so building it uses the
  dependency versions that were tested.
