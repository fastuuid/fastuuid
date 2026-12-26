# Changelog

Notable changes in each release, newest first. The entries from 0.8.0 to 0.14.0 are summarised from their
[GitHub release notes](https://github.com/fastuuid/fastuuid/releases); releases before 0.8.0 have only their git tags.

## 0.15.0 (unreleased)

### Breaking

- Requires Python 3.11 or newer: 3.8, 3.9 and 3.10 are past end of life. Older Pythons keep installing 0.14.0.
- Linux musl wheels need musl 1.2 or newer (`musllinux_1_2`); systems with older musl build from source.
- No wheels for 32-bit x86 Linux with glibc (`manylinux_i686`); those systems build from source. Building them
  in the manylinux2014 image (CentOS 7, past end of life) stopped working in CI, and most major distributions no
  longer release for 32-bit x86. 32-bit x86 Alpine (musl) and 32-bit Windows keep their wheels.
- No `universal2` macOS wheels: pip installs the x86_64 or arm64 wheel instead, on any Mac and from any Python,
  universal2 builds of Python included.
- Building from source needs Rust 1.89 or newer.
- `UUID(..., version=n)` gives a different UUID for the same input: 0.14 ignored `version` for `hex`, `fields` and
  `int`, and never set the variant. It now sets both, as `uuid.UUID` does. Code that stored such UUIDs gets new ones.
- `hash(u)` is now `hash(u.int)`, as for `uuid.UUID`, so it differs from 0.14's. Anything that stored or compared
  hashes across versions (sharding, caches keyed by hash) sees new values.
- A `fastuuid.UUID` now equals, sorts and hashes with a `uuid.UUID` of the same value, so the two mix in sets, dicts
  and sorting.
- UUIDs are immutable, so that the `NAMESPACE_*` constants, or a UUID used as a dict key, cannot change value:
  setting or deleting an attribute raises `TypeError` instead of `AttributeError`, and `__setstate__` cannot change
  a UUID's value. This includes instances of subclasses, which 0.14 let you give attributes: `self.name = value` now
  raises `TypeError`, as with `uuid.UUID`. Use `object.__setattr__(self, name, value)`, as subclasses of `uuid.UUID`
  do, or `self.__dict__[name] = value`.
- Subclasses: one whose `__new__` takes other arguments needs `__getnewargs__` to be copied (0.14 returned a plain
  `UUID`); `UUID.__init__` does not call the next class's `__init__`, so list mix-ins before `UUID`; `UUID` cannot be
  mixed with `enum.Enum`, and `__weakref__` cannot be in `__slots__`.
- With the GIL, the bulk functions hold it for the whole call; 0.14 released it while generating. Other threads wait
  until the call returns, so split very large requests where that matters. Free-threaded Python is not affected.
- `u.version` is `None` for a UUID whose variant is not RFC 4122's, `NIL` and `MAX` included, as for `uuid.UUID`;
  0.14 returned the bits as a number ([#60]).
- `copy.copy(u)` and `copy.deepcopy(u)` of a `fastuuid.UUID` return `u` itself, as for `int` and `str`, which makes
  deep-copying one about 10 times faster than a `uuid.UUID`. Subclass instances are still copied.
- `uuid1(node=...)` with a node wider than 48 bits raises `ValueError`, as `uuid.uuid1()` does; 0.14 dropped the
  extra bits.
- `UUID(int=...)` outside 128 bits raises `ValueError`, as `uuid.UUID` does, instead of `OverflowError`.
- `u.__getstate__()` returns None (Python's default), not the 16 bytes, and `UUID.__getnewargs__` is gone: pickles
  no longer use them. Pickles made by 0.14 still load, except those of some subclasses: see Changed below.

### Added

- Python 3.15 wheels, and wheels for the free-threaded builds of 3.14 and 3.15. fastuuid runs without the GIL on
  them, so calls on different threads run in parallel ([#70], [#72]).
- Wheels for armv7 Linux ([#65]) and Windows on Arm ([#63]).
- `uuid6()` and `uuid8()`, and `UUID(..., version=n)` for versions 6 to 8, as in the `uuid` module from Python 3.14,
  on every supported Python. `uuid6()` keeps the low 14 bits of `clock_seq` and the low 48 bits of `node`, as there.
- The rest of the `uuid` module's API, except `getnode()` and the command line: the `clock_seq` and `is_safe`
  properties, `UUID(..., is_safe=...)`, the `NAMESPACE_*`, `NIL` and `MAX` constants, the variant names, `SafeUUID`,
  and `fastuuid.__version__`.
- `uuid3()` and `uuid5()` take a `str` name (encoded as UTF-8, as the `uuid` module does) or any bytes-like name,
  and a `uuid.UUID` or any object with 16 `bytes` as the namespace.
- `UUID(fields=...)` takes any sequence of six ints, not only a tuple.
- `UUID("urn:uuid:" + 32 hex digits)`, without hyphens, as `uuid.UUID` accepts it.
- UUIDs support weak references.
- Better support for subclasses: their `__init__` may call `super().__init__(...)` with the constructor's arguments,
  `repr()` uses the subclass's name, `repr()` and `urn` its `__str__`, and copies and pickles keep the class and the
  instance's attributes. The value is set by `__new__`, so a subclass that takes other arguments, or changes them, must
  override `__new__`; `UUID.__init__` raises `TypeError` for arguments that would give another value. Such a subclass
  gives its arguments with `__getnewargs__` or `__getnewargs_ex__`, as for any object, and passes `is_safe` among them
  if it needs it kept.
- Docstrings for every function and property, in the module and its type hints, and a README covering the API and
  how fastuuid differs from the `uuid` module.

### Fixed

- `uuid1(node=..., clock_seq=...)` could return the same UUID twice when called from several threads at once.
  Every version 1 UUID now takes its timestamp from one process-wide sequence that always moves forward, as in
  `uuid.uuid1()`, so no two from a process share a timestamp.
- `uuid1()` without `clock_seq` continued a process-wide counter, which a forked child (multiprocessing, gunicorn,
  celery) inherited and repeated. It now picks a random clock sequence for each call, as `uuid.uuid1()` does
  when it does not use libuuid.
- Processes forked after a call to `uuid_v1mc()` got the same random nodes. The node now comes from the OS.
- `uuid1()`, `uuid_v1mc()` and `uuid7()` raised `PanicException`, which `except Exception` does not catch, when the
  system clock read earlier than 1970. They now work with any clock.
- `uuid1()` raised `OverflowError` for a `clock_seq` that is negative or above 65535. It now keeps its low 14 bits, as
  the `uuid` module does.
- A node in `UUID(fields=...)` that is negative or wider than 128 bits, and a `version` below 0 or above 255, now raise
  the same `ValueError` as `uuid.UUID`, and the value is checked before the version, as there.
- `UUID("{...}")` with the 32 digits inside braces but no hyphens is accepted, as `uuid.UUID` accepts it.
- `UUID` objects can be pickled with protocols 0 and 1 too.
- A bulk function asked for more UUIDs than memory can hold crashed the process, or raised `PanicException`. It now
  raises `MemoryError`, or `OverflowError` for 2**64 or more (2**32 on 32-bit systems). Ctrl-C now interrupts a long
  bulk call.
- On free-threaded Python, using a UUID from one thread while another called its `__setstate__` raised
  `PanicException` or `RuntimeError`.
- `uuid3()` and `uuid5()` accept any contiguous buffer as the name, such as an `array.array` of ints, and raise
  `TypeError` for anything else, as the `uuid` module does.
- `uuid1(node=..., clock_seq=...)` checks `clock_seq` before `node`, so the error for two bad arguments is the
  `uuid` module's.
- `uuid4()` and `uuid7()` raised `PanicException` if the OS could not supply random bytes; they now raise `OSError`.
- A string with a lone surrogate gave `UnicodeEncodeError`; it now gives the usual "badly formed hexadecimal UUID
  string" `ValueError`.
- `u.variant` is now the `uuid` module's own string, so `u.variant is uuid.RFC_4122` holds, as for `uuid.UUID`.
- The PyPI page now shows the README and the BSD-3-Clause licence.
- The type hints (`fastuuid.pyi`) match the module.

### Changed

- Pickles made by 0.14 or earlier still load: their `__setstate__` call is accepted once, by the object they just
  made. Those of a subclass raise `TypeError` if its `__new__` does not pass its arguments on to `UUID.__new__`
  exactly as it got them (`*args, **kwargs`), unless its own `__getnewargs__` or `__getnewargs_ex__` gave the value,
  or if its `__new__` or `__setstate__` assigns attributes with `self.name = value`. 0.14 did not save a subclass
  instance's attributes, so its pickles lack them. Pickles made now load in 0.14, except those of a UUID with a known
  `is_safe`, of a subclass instance with attributes, and of a subclass whose `__getstate__` returns a state of its
  own, unless its `__setstate__` handles that without calling `UUID`'s.
- A `UUID` takes 64 bytes instead of 40 (`sys.getsizeof`, with the GIL): 8 more for weak references and 16 for the
  garbage collector's header, which PyO3 0.30 gives every class. As in 0.14, the collector does not track a plain
  `UUID`.
- `str(u)`, `u.hex` and `u.urn` are about twice as fast, and `repr(u)` four times: the strings are made without an
  intermediate heap allocation.
- `uuid7()` no longer takes a lock, so threads on free-threaded Python no longer wait on each other, and a child
  forked while another thread was making UUIDs can no longer hang on its first `uuid7()`. Its counter follows
  RFC 9562 section 6.2, method 1.
- The bulk functions fetch random bytes from the OS in batches instead of once per UUID, and `uuid7_bulk()` and
  `uuid7_as_strings_bulk()` read the clock once every 64 UUIDs instead of for each; the timestamps still read the time
  of the call, to the millisecond. How much faster that is depends on the system and the size of the batch: on Linux
  x86-64 with the GIL, `uuid4_as_strings_bulk()` takes about 40% less time than in 0.14, `uuid7_bulk()` a quarter to
  nearly half less and `uuid7_as_strings_bulk()` less than half the time, while `uuid4_bulk()` takes about 20% less
  for a thousand UUIDs and about the same for 100,000 or more.
- `uuid1()` without a node reads `uuid.getnode()` once per process instead of on every call, about 4 times faster.
  Patching `uuid.getnode` after the first call no longer affects it.
- Built with PyO3 0.30 and uuid 1.30. The source distribution still includes `Cargo.lock`, so building it uses the
  dependency versions that were tested.

## 0.14.0 (2025-10-19)

- Supports Python 3.14, with PyO3 0.26 ([#59]).

## 0.13.5 (2025-09-26)

- Packaging only: the version in `Cargo.toml` matches the release.

## 0.13.4 (2025-09-26, not on PyPI)

- The release pipeline publishes the source distribution to PyPI again ([#58]).

## 0.13.1 to 0.13.3 (2025-09-25; 0.13.1 is not on PyPI)

- Packaging fixes to the release pipeline ([#57]); no change to the module.

## 0.13.0 (2025-09-25, not on PyPI)

- Wheels for more architectures, Linux arm64 among them ([#55]).
- The type hints of `uuid3()` and `uuid5()` accept the same `name` types as the functions ([#48]).
- The README lists the supported UUID versions ([#51]), and is cleaned up ([#50]).

## 0.12.0 (2025-01-27)

- Requires Python 3.8 or newer: no more wheels for 3.7 ([#49]).

## 0.11.0 (2024-11-13)

- Supports Python 3.13, with PyO3 0.22 and its declarative modules ([#45]).

## 0.10.0 (2024-09-10, not on PyPI)

- Updated Rust dependencies, PyO3 among them ([#34]).

## 0.9.3 (2024-09-04)

- Wheels for older manylinux platforms ([#32]).

## 0.9.2 (2024-08-29)

- Added `uuid7()`, `uuid7_bulk()` and `uuid7_as_strings_bulk()` ([#24]).
- Wheels for Python 3.12 ([#30]).

## 0.9.1 (2024-08-25)

- Added `uuid1()` and `uuid_v1mc()` ([#26]).
- UUIDs can be pickled ([#22]) and subclassed, for example for `typing.NewType`, and the module has type
  hints ([#23]).
- Built with PyO3 0.17 ([#19]); wheels are built and published by GitHub Actions ([#27]).

## 0.8.0 (2022-03-23)

- Supports Python 3.10; drops 3.6. Built with PyO3 0.16 on stable Rust.

[#19]: https://github.com/thedrow/fastuuid/pull/19
[#22]: https://github.com/thedrow/fastuuid/pull/22
[#23]: https://github.com/thedrow/fastuuid/pull/23
[#24]: https://github.com/thedrow/fastuuid/pull/24
[#26]: https://github.com/thedrow/fastuuid/pull/26
[#27]: https://github.com/thedrow/fastuuid/pull/27
[#30]: https://github.com/thedrow/fastuuid/pull/30
[#32]: https://github.com/fastuuid/fastuuid/pull/32
[#34]: https://github.com/fastuuid/fastuuid/pull/34
[#45]: https://github.com/fastuuid/fastuuid/pull/45
[#48]: https://github.com/fastuuid/fastuuid/pull/48
[#49]: https://github.com/fastuuid/fastuuid/pull/49
[#50]: https://github.com/fastuuid/fastuuid/pull/50
[#51]: https://github.com/fastuuid/fastuuid/pull/51
[#55]: https://github.com/fastuuid/fastuuid/pull/55
[#57]: https://github.com/fastuuid/fastuuid/pull/57
[#58]: https://github.com/fastuuid/fastuuid/pull/58
[#59]: https://github.com/fastuuid/fastuuid/pull/59
[#60]: https://github.com/fastuuid/fastuuid/pull/60
[#63]: https://github.com/fastuuid/fastuuid/pull/63
[#65]: https://github.com/fastuuid/fastuuid/pull/65
[#70]: https://github.com/fastuuid/fastuuid/pull/70
[#72]: https://github.com/fastuuid/fastuuid/pull/72
