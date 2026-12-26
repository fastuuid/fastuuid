# fastuuid

[![FastUUID CI/CD](https://github.com/fastuuid/fastuuid/actions/workflows/ci-cd.yml/badge.svg)](https://github.com/fastuuid/fastuuid/actions/workflows/ci-cd.yml)

fastuuid is a fast replacement for most of Python's `uuid` module, written in Rust on top of the
[uuid](https://crates.io/crates/uuid) crate. It makes and parses UUIDs of versions 1 to 8, typically 4-20 times
faster than the standard library, and adds bulk functions for making many at once.

Its `UUID` class has the same constructor, properties and comparisons as `uuid.UUID`, but it is a separate class,
not a subclass: see [Differences from the uuid module](#differences-from-the-uuid-module) before swapping it in.

Supported on CPython 3.11 to 3.15, including the free-threaded builds of 3.14 and 3.15.

## Install

```bash
pip install fastuuid
```

Wheels are published for Linux (x86-64, aarch64 and armv7 with glibc or musl 1.2+, and 32-bit x86 with musl), macOS
(Intel and Apple silicon) and Windows (x64, x86 and Arm64). Elsewhere pip builds from source, which needs
Rust 1.89 or newer; [open an issue](https://github.com/fastuuid/fastuuid/issues) to ask for wheels for another
platform.

conda users can install it from conda-forge, `conda install -c conda-forge fastuuid`. That package is maintained by
the conda-forge community in its own [feedstock](https://github.com/conda-forge/fastuuid-feedstock), not by this
project, and may arrive some time after a release on PyPI.

## Usage

```python
from fastuuid import NAMESPACE_DNS, UUID, uuid4, uuid5, uuid7

u = uuid4()
str(u)  # '9b1c6e0a-...'
u.hex, u.int, u.bytes, u.version

UUID("12345678-1234-5678-1234-567812345678")
UUID(int=0x12345678123456781234567812345678)

uuid7()  # time-ordered: sorts by creation time
uuid5(NAMESPACE_DNS, "example.org")  # the same UUID as uuid.uuid5() gives

# Many at once, in a list
from fastuuid import uuid4_bulk, uuid4_as_strings_bulk

uuid4_bulk(10_000)  # list of UUID
uuid4_as_strings_bulk(10_000)  # list of 32-character hex strings, no hyphens
```

## API

fastuuid has the same names as the [`uuid` module](https://docs.python.org/3/library/uuid.html), and they take the
same arguments and give the same results: see its documentation for what each one does. fastuuid follows the
`uuid` module of Python 3.14 on every Python it supports, so `uuid6()`, `uuid7()` and `uuid8()` are there on 3.11
too. Where fastuuid behaves differently, [Differences from the uuid module](#differences-from-the-uuid-module) says
how.

- **`UUID`**, the class. A `fastuuid.UUID` and a `uuid.UUID` with the same value are equal, hash the same and sort
  together, so the two can be mixed in sets, dicts and sorted lists.
- **Functions** `uuid1()`, `uuid3()`, `uuid4()`, `uuid5()`, `uuid6()`, `uuid7()` and `uuid8()`.
- **Constants** `NAMESPACE_DNS`, `NAMESPACE_URL`, `NAMESPACE_OID`, `NAMESPACE_X500`, `NIL`, `MAX`,
  `RESERVED_NCS`, `RFC_4122`, `RESERVED_MICROSOFT`, `RESERVED_FUTURE` and `SafeUUID`.

fastuuid adds:

- **`uuid_v1mc()`**: a version 1 UUID with a random node in place of the machine's MAC address, like Postgres's
  `uuid_generate_v1mc()`. `uuid1()` and `uuid6()` put the MAC address in every UUID, where anyone who sees the UUID
  can read it.
- **`uuid4_bulk(n)`** and **`uuid7_bulk(n)`**: a list of `n` new UUIDs, much faster than calling `uuid4()` or
  `uuid7()` `n` times.
- **`uuid4_as_strings_bulk(n)`** and **`uuid7_as_strings_bulk(n)`**: the same, as 32-character hex strings without
  hyphens.
- **`__version__`**: the installed version of fastuuid.

### Uniqueness and order

UUIDs from `uuid7()` and `uuid7_bulk()` increase in the order they are made, across all the threads of a process.

UUIDs from `uuid1()` and `uuid6()` never repeat within one process. Two processes with the same node, which
`uuid.getnode()` gives them when it finds the machine's MAC address, can make the same UUID: only a random 14-bit
number tells apart two made in the same 100 nanoseconds. That is rare for an occasional UUID, but two such processes
that each make a million at the same moment share some. `uuid.uuid1()` can prevent that through the system's libuuid,
which fastuuid does not use. Where several processes make UUIDs, use `uuid4()`, `uuid7()` or `uuid_v1mc()`.

### Subclasses and pickles

`UUID` can be subclassed, and copies and pickles of a subclass instance keep its class and attributes. The value is
set by `__new__`, not by `__init__` as in `uuid.UUID`, so a subclass that takes other arguments, or changes them,
must override `__new__`:

```python
import fastuuid


class Tagged(fastuuid.UUID):
    def __new__(cls, value, tag):
        return super().__new__(cls, hex=value)

    def __init__(self, value, tag):
        self.__dict__["tag"] = tag
```

`UUID.__init__` raises `TypeError` for arguments that would give another value. To be copied or pickled, such a class
also needs a `__getnewargs__` that returns the arguments, here `(str(self), self.tag)`. As with `uuid.UUID`,
`self.tag = tag` raises `TypeError`; `object.__setattr__(self, "tag", tag)` works too.

Pickles made by fastuuid 0.14 load in 0.15, but 0.14 did not save a subclass instance's attributes. 0.14 pickles
of a subclass raise `TypeError` if its `__new__` does not pass its arguments on to `UUID.__new__` exactly as it got
them (`*args, **kwargs`), unless its own `__getnewargs__` or `__getnewargs_ex__` gave the value, or if its `__new__` or
`__setstate__` assigns attributes with `self.name = value`. Pickles made by 0.15 load in 0.14, except those of a UUID
with a known `is_safe`, of a subclass instance with attributes, and of a subclass whose `__getstate__` returns a state
of its own, unless its `__setstate__` handles that without calling `UUID`'s.

## Differences from the uuid module

- **Not a subclass of `uuid.UUID`.** `isinstance(u, uuid.UUID)` is `False`, though the two compare equal, as `1`
  and `1.0` do. Code that checks for `uuid.UUID`, such as Django's model `UUIDField`, rejects it. Convert where
  needed with `uuid.UUID(int=u.int)`. PyO3, which fastuuid is built on, cannot make a subclass of a class written in
  Python, and `uuid.UUID` keeps its value in a Python `int`, so a subclass would give up most of the speed.
- Stricter hex strings: any string fastuuid reads, `uuid.UUID` reads as the same UUID, but not the other way
  round. The only extra fastuuid takes is a `urn:uuid:` prefix in upper or mixed case, which RFC 8141 makes equal to
  the lower-case one. It rejects hyphens anywhere but the standard places (`uuid.UUID` drops hyphens wherever they
  are), `urn:uuid:` combined with braces, `urn:` or `uuid:` alone as a prefix, a brace at one end only or doubled
  braces, and what `uuid.UUID` lets through from `int()`, such as surrounding spaces, a sign, underscores and
  non-ASCII digits. `uuid.UUID` takes these by accident, not by design: it strips the prefixes, braces and
  hyphens with plain string replacement, then hands the rest to `int(text, 16)`.
- `uuid1()` and `uuid6()` read `uuid.getnode()` once per process, so patching `uuid.getnode` after the first call
  has no effect on them. Calling into Python for the node on every UUID would cost more than making the UUID, and
  the node does not change while the process runs (`uuid.getnode()` caches it too).
- `uuid6()`, `uuid8()` and `version=` values 6 to 8 work on every supported Python; the `uuid` module has them only
  from Python 3.14.
- `UUID(int=...)`, `version`, the fields and `uuid1()`'s node also accept objects with `__index__` (numpy
  integers). The `uuid` module raises an error for them, with two exceptions: it keeps a numpy integer given as `int`
  as it is, so `u.int` is a numpy integer and `u.bytes` fails, and numpy fields can give a wrong value. `is_safe`
  must be a `SafeUUID` member or value, or it raises `ValueError`, where `uuid.UUID` stores anything.
- Arguments of the wrong type raise `TypeError`, where the `uuid` module may raise `AttributeError` or
  `AssertionError` (`UUID(123)`, `UUID(bytes=bytearray(16))`) or accept them (`UUID(int=1.0)`).
- Random values come from the operating system, so `random.seed()` does not make `uuid8()` or the random
  `clock_seq` of `uuid1()` and `uuid6()` repeatable, as it does with the `uuid` module. The `random` module's
  generator is not meant for values that must be unpredictable.
- `uuid3()` and `uuid5()` take `bytes` names on Python 3.11 too, where `uuid.uuid3()` and `uuid.uuid5()` take only
  `str` before Python 3.12. A namespace that is not a UUID must have a `bytes` of exactly 16 bytes, where the `uuid`
  module takes any length.
- `is_safe` is always `SafeUUID.unknown` for UUIDs fastuuid makes. `is_safe` says whether a version 1 UUID is
  known to be unique across processes: `uuid.uuid1()` gets `safe` or `unsafe` from the system's libuuid, which
  coordinates processes on one machine. fastuuid does not use libuuid, so it cannot say; see
  [Uniqueness and order](#uniqueness-and-order).
- `copy.copy(u)` and `copy.deepcopy(u)` of a `fastuuid.UUID` return `u` itself, where `uuid.UUID` makes a new, equal
  object. A UUID cannot change, so a copy could never differ from the original; `int`, `str` and `tuple` do the same.
- A subclass that takes other arguments, or changes them, must override `__new__`, where `uuid.UUID` needs only
  `__init__`: see [Subclasses and pickles](#subclasses-and-pickles).
- `str()`, `int()`, comparisons and `hash()` read the stored value, not a subclass's overridden `hex`, `int` or
  `bytes`. `uuid.UUID` reads `int` for the last three, and from Python 3.14 `hex` for `str()`.
- In a subclass, `super().__getstate__()` returns `None` or the instance's attributes, where `uuid.UUID`'s returns a
  dict with the value under `"int"`.
- `__setstate__` only completes a pickle made by fastuuid 0.14 or earlier, or gives a subclass instance its
  attributes; it cannot change the value of a UUID, which `uuid.UUID.__setstate__` can. Otherwise anyone could change
  a UUID in place by calling `u.__setstate__(...)`, including one already used as a dict key. The one exception is a
  UUID made by exactly the call those old pickles make, `UUID(None, None, None, None, 0, None)`: its value can be set
  once, before it is first hashed. A subclass instance's `__slots__` values are restored without calling the
  subclass's `__setattr__`, since `UUID.__setattr__` refuses every assignment.
- Not provided: `getnode()` (use `uuid.getnode()`) and the command line (`main()`, `python -m uuid`).

## Threads and free-threaded Python

All functions are safe to call from many threads at once, and a `UUID` can be shared between them. On the
free-threaded builds (`python3.14t`, `python3.15t`) fastuuid runs without the GIL, so calls on different threads run
in parallel. The bulk functions fetch random bytes from the OS a chunk of 1024 UUIDs at a time, and respond to Ctrl-C
between chunks. With the GIL, a bulk call holds it until it returns, so other threads wait. Asked for more UUIDs than
memory holds, the bulk functions raise `MemoryError`; for a negative number, or one of 2**64 or more (2**32 on 32-bit
systems), they raise `OverflowError`.

Random values come from the operating system, so a process forked by `multiprocessing`, gunicorn or celery does not
repeat its parent's UUIDs.

Subinterpreters are not supported: `import fastuuid` raises `ImportError` in any interpreter but the first to import
it.

## Performance

Time per call, CPython 3.15.2 on Windows x86-64, standard library `uuid` against fastuuid 0.15.0:

| Operation          | uuid    | fastuuid | Speed-up |
|--------------------|--------:|---------:|---------:|
| `uuid4()`          |  605 ns |    87 ns |     7.0x |
| `uuid7()`          | 1068 ns |   114 ns |     9.4x |
| `uuid1()`          | 1635 ns |   111 ns |      15x |
| `uuid5(ns, name)`  | 1603 ns |   144 ns |      11x |
| `UUID(hex_string)` |  707 ns |    82 ns |     8.6x |
| `str(u)`           |  364 ns |    48 ns |     7.6x |
| `repr(u)`          |  537 ns |    60 ns |     9.0x |
| `u.time`           |  530 ns |    33 ns |      16x |
| `hash(u)`          |   82 ns |    29 ns |     2.8x |
| `u.int`            |    9 ns |    33 ns |     0.3x |

Per UUID, for 100,000 at once (the standard library in a loop):

| Operation                  | uuid    | fastuuid | Speed-up |
|----------------------------|--------:|---------:|---------:|
| `uuid4_bulk(n)`            |  633 ns |    51 ns |      12x |
| `uuid7_bulk(n)`            | 1134 ns |    59 ns |      19x |
| `uuid4_as_strings_bulk(n)` |  763 ns |    43 ns |      18x |

`u.int` is the one slower operation: `uuid.UUID` stores the int, fastuuid makes it when asked. On free-threaded
3.15 the bulk functions are faster still (29 ns per UUID for `uuid4_bulk`).

The benchmark suite compares the two on your machine: `uv run pytest tests/test_benchmarks.py`, with the setup in
[CONTRIBUTING.md](https://github.com/fastuuid/fastuuid/blob/master/CONTRIBUTING.md).

## Contributing

Pull requests are welcome. [CONTRIBUTING.md](https://github.com/fastuuid/fastuuid/blob/master/CONTRIBUTING.md)
explains how to build and test fastuuid, and how releases are made.
