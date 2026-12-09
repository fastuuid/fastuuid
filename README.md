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

**`UUID(hex=None, bytes=None, bytes_le=None, fields=None, int=None, version=None, *, is_safe=SafeUUID.unknown)`**
As `uuid.UUID`: exactly one of `hex`, `bytes`, `bytes_le`, `fields` or `int`; `version` (1 to 8) overwrites the
version bits. Properties `hex`, `int`, `bytes`, `bytes_le`, `urn`, `fields`, `time_low`, `time_mid`,
`time_hi_version`, `clock_seq_hi_variant`, `clock_seq_low`, `clock_seq`, `time`, `node`, `variant`, `version` and
`is_safe`. Hashable, orderable, copyable, picklable and weakly referenceable. It equals, sorts and hashes with a
`uuid.UUID` of the same value, so the two mix in comparisons, sets and dicts.

Immutable, as `uuid.UUID` is: setting or deleting an attribute raises `TypeError`, and a copy of a `fastuuid.UUID`
is the UUID itself. It can be subclassed: the object is made by `__new__`, and `__init__` accepts the same arguments
and does nothing, so a subclass's `__init__` can call `super().__init__(...)`. Copies and pickles of a subclass
instance keep its class and attributes without calling its `__init__`. A subclass whose `__new__` takes other
arguments gives them with `__getnewargs__` or `__getnewargs_ex__`, as with `uuid.UUID`, and must include `is_safe`
among them to keep it. On Python 3.11, a subclass's `__init__` cannot use `object.__setattr__(self, name, value)`
(3.11 refuses it for any type that, like `UUID`, has its own `__setattr__` in C); `self.__dict__[name] = value`, or
a slot's `type(self).name.__set__(self, value)`, works on every Python.

`time` follows Python 3.14 on every Python: for version 6 the 60-bit timestamp, for version 7 Unix milliseconds.
Before 3.14, `uuid.UUID` reads both as if they were version 1.

**`uuid1(node=None, clock_seq=None)`**
Version 1: timestamp, clock sequence and node. Without `node`, the node is `uuid.getnode()`, normally this machine's
MAC address, so anyone who sees the UUID can identify the machine; use `uuid_v1mc()` to avoid that. Without
`clock_seq`, a random one.

**`uuid_v1mc()`**
Version 1 with a random node (multicast bit set), like Postgres' `uuid_generate_v1mc()`: time-based, without
exposing the MAC address.

**`uuid3(namespace, name)`, `uuid5(namespace, name)`**
Name-based versions 3 (MD5) and 5 (SHA-1). `namespace` is a `fastuuid.UUID`, a `uuid.UUID`, or any object whose
`bytes` are 16 bytes; `name` is `str` (encoded as UTF-8) or bytes-like. The same namespace and name give the same
UUID as the `uuid` module.

**`uuid4()`, `uuid4_bulk(n)`, `uuid4_as_strings_bulk(n)`**
Random. The bulk functions return a list of `n`, as `UUID` objects or as 32-character lowercase hex strings without
hyphens.

**`uuid6(node=None, clock_seq=None)`**
Version 6: version 1's fields with the timestamp's most significant bits first, so UUIDs sort by creation time.
Defaults as `uuid1()`, as `uuid.uuid6()` does: RFC 9562 prefers a random node, but allows the MAC address. For new
designs RFC 9562 recommends version 7.

**`uuid7()`, `uuid7_bulk(n)`, `uuid7_as_strings_bulk(n)`**
Unix-time ordered, as in RFC 9562: 48 bits of milliseconds, a 16-bit counter that starts each millisecond at a
random value (RFC 9562's method 1), and 58 random bits. UUIDs from one process increase in creation order, across
all threads. The counter holds at least 32,768 UUIDs a millisecond; past that, the timestamp runs a millisecond
ahead to keep the order.

**`uuid8(a=None, b=None, c=None)`**
Version 8, RFC 9562's custom format, as `uuid.uuid8()`: `a` fills the first 48 bits, `b` the next 12 and `c` the
last 62, each masked to its width. A block not given is random.

**Constants** `NAMESPACE_DNS`, `NAMESPACE_URL`, `NAMESPACE_OID`, `NAMESPACE_X500`, `NIL`, `MAX`, the variant names
`RESERVED_NCS`, `RFC_4122`, `RESERVED_MICROSOFT`, `RESERVED_FUTURE`, `SafeUUID` (the `uuid` module's) and
`__version__`.

Version 1 and 6 UUIDs from one process never repeat. Several processes on one machine calling `uuid1()` or
`uuid6()` without a node can, rarely, make the same UUID (`uuid.uuid1()` can avoid that through the system's
libuuid, which fastuuid does not use). Where several processes make UUIDs, prefer `uuid4()`, `uuid7()` or
`uuid_v1mc()`.

Pickles made by fastuuid 0.14 load in 0.15. Pickles made by 0.15 load in 0.14, except those of a UUID made with a
known `is_safe` and those of a subclass instance with attributes.

## Differences from the uuid module

- **Not a subclass of `uuid.UUID`.** `isinstance(u, uuid.UUID)` is `False`, though the two compare equal, as `1`
  and `1.0` do. Libraries that check for `uuid.UUID`, such as Django's `UUIDField` and SQLAlchemy's `Uuid`, reject
  it. Convert where needed with `uuid.UUID(int=u.int)`.
- Stricter hex strings: any string fastuuid reads, `uuid.UUID` reads as the same UUID, but not the other way
  round. The only extra fastuuid takes is an upper-case `URN:UUID:` prefix. It rejects hyphens anywhere but the
  standard places (`uuid.UUID` drops hyphens wherever they are), `urn:uuid:` combined with braces, `urn:` or `uuid:`
  alone as a prefix, a brace at one end only or doubled braces, and what `uuid.UUID` lets through from `int()`,
  such as surrounding spaces, a sign, underscores and non-ASCII digits.
- `uuid1()` and `uuid6()` read `uuid.getnode()` once per process, so patching `uuid.getnode` after the first call
  has no effect on them.
- `uuid6()`, `uuid8()` and `version=` values 6 to 8 work on every supported Python; the `uuid` module has them only
  from Python 3.14.
- `UUID(int=...)`, `version`, the fields and `uuid1()`'s node also accept objects with `__index__` (numpy
  integers), which the `uuid` module rejects; `is_safe` must be a `SafeUUID` member or value, where `uuid.UUID`
  stores anything.
- Arguments of the wrong type raise `TypeError`, where the `uuid` module may raise `AttributeError` or
  `AssertionError` (`UUID(123)`, `UUID(bytes=bytearray(16))`) or accept them (`UUID(int=1.0)`).
- Random values come from the operating system, so `random.seed()` does not make `uuid8()` or the random
  `clock_seq` of `uuid1()` and `uuid6()` repeatable, as it does with the `uuid` module.
- `uuid3()` and `uuid5()` take `bytes` names on Python 3.11 too, where `uuid.uuid3()` and `uuid.uuid5()` take only
  `str` before Python 3.12.
- `is_safe` is always `SafeUUID.unknown` for UUIDs fastuuid makes; see version 1 above.
- `copy.copy(u)` and `copy.deepcopy(u)` of a `fastuuid.UUID` return `u` itself, where `uuid.UUID` makes a new, equal
  object.
- `__setstate__` only completes a pickle made by fastuuid 0.14 or earlier, or gives a subclass instance its
  attributes; it cannot change the value of a UUID, which `uuid.UUID.__setstate__` can. A subclass instance's
  `__slots__` values are restored past any `__setattr__` of the subclass's own, as UUID's own refuses.
- Not provided: `getnode()` (use `uuid.getnode()`).

## Threads and free-threaded Python

All functions are safe to call from many threads at once, and a `UUID` can be shared between them. On the
free-threaded builds (`python3.14t`, `python3.15t`) fastuuid runs without the GIL, so calls on different threads run
in parallel. The bulk functions fetch random bytes from the OS a chunk of 1024 UUIDs at a time, and respond to Ctrl-C
between chunks. Asked for more UUIDs than memory holds, they raise `MemoryError`.

Random values come from the operating system, so a process forked by `multiprocessing`, gunicorn or celery does not
repeat its parent's UUIDs.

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
