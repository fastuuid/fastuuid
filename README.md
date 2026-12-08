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

Wheels are published for Linux (x86-64, i686, aarch64 and armv7; glibc and musl 1.2+), macOS (Intel, Apple silicon
and universal2) and Windows (x64, x86 and Arm64). Elsewhere pip builds from source, which needs Rust 1.89 or newer.

## Usage

```python
from fastuuid import UUID, uuid4, uuid7, uuid5

u = uuid4()
str(u)  # '9b1c6e0a-...'
u.hex, u.int, u.bytes, u.version

UUID("12345678-1234-5678-1234-567812345678")
UUID(int=0x12345678123456781234567812345678)

uuid7()  # time-ordered: sorts by creation time
uuid5(UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8"), b"example.org")  # name as bytes

# Many at once: generated without holding the GIL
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
Name-based versions 3 (MD5) and 5 (SHA-1). `namespace` is a `fastuuid.UUID` or a `uuid.UUID`; `name` is `str`
(encoded as UTF-8) or bytes-like.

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
all threads; past 32,768 in one millisecond, the timestamp runs a millisecond ahead to keep that order.

**`uuid8(a=None, b=None, c=None)`**
Version 8, RFC 9562's custom format, as `uuid.uuid8()`: `a` fills the first 48 bits, `b` the next 12 and `c` the
last 62, each masked to its width. A block not given is random.

**Constants** `NAMESPACE_DNS`, `NAMESPACE_URL`, `NAMESPACE_OID`, `NAMESPACE_X500`, `NIL`, `MAX`, the variant names
`RESERVED_NCS`, `RFC_4122`, `RESERVED_MICROSOFT`, `RESERVED_FUTURE`, `SafeUUID` (the `uuid` module's) and
`__version__`.

All version 1 and 6 UUIDs from a process take their timestamps from one sequence that always moves forward, so no
two share a timestamp. That holds within a process only. Several processes on one machine calling `uuid1()` or
`uuid6()` without a node share the MAC address, so two of their UUIDs made in the same 100 nanoseconds differ only
in the 14-bit random clock sequence: a 1 in 16,384 chance of being equal. That is inherent to version 1, and true of
`uuid.uuid1()` too. Where several processes make UUIDs, prefer `uuid4()`, `uuid7()` or `uuid_v1mc()`.

## Differences from the uuid module

- **Not a subclass of `uuid.UUID`.** `isinstance(u, uuid.UUID)` is `False`, though the two compare equal, as `1`
  and `1.0` do. Libraries that check for `uuid.UUID`, such as Django's `UUIDField` and SQLAlchemy's `Uuid`, reject
  it. Convert where needed with `uuid.UUID(int=u.int)`.
- Hex strings must have hyphens in the standard places or none: `uuid.UUID` drops hyphens wherever they are. Also
  rejected: `urn:uuid:` combined with braces, and what `uuid.UUID` lets through from `int()`, such as surrounding
  spaces, a sign, underscores and non-ASCII digits. Upper-case `URN:UUID:` prefixes are accepted, which `uuid.UUID`
  rejects. Any string fastuuid reads, `uuid.UUID` reads as the same UUID.
- `uuid1()` and `uuid6()` read `uuid.getnode()` once per process, so patching `uuid.getnode` after the first call
  has no effect on them.
- `uuid6()`, `uuid8()` and `version=` values 6 to 8 work on every supported Python; the `uuid` module has them only
  from Python 3.14.
- `UUID(int=...)`, `version`, a node and the fields also accept objects with `__index__` (numpy integers), which
  `uuid.UUID` rejects; `is_safe` must be a `SafeUUID` member or value, where `uuid.UUID` stores anything.
- Not provided: `getnode()` (use `uuid.getnode()`).

## Threads and free-threaded Python

All functions are safe to call from many threads at once. On the free-threaded builds (`python3.14t`,
`python3.15t`) fastuuid runs without the GIL, so calls on different threads run in parallel. The bulk functions
release the GIL on the standard builds while they generate.

Random values come from the operating system, so a process forked by `multiprocessing`, gunicorn or celery does not
repeat its parent's UUIDs.

## Performance

Time per call, CPython 3.15.2 on Windows x86-64, standard library `uuid` against fastuuid 0.15.0:

| Operation          | uuid    | fastuuid | Speed-up |
|--------------------|--------:|---------:|---------:|
| `uuid4()`          |  597 ns |    77 ns |     7.7x |
| `uuid7()`          | 1067 ns |   120 ns |     8.9x |
| `uuid1()`          | 1634 ns |   108 ns |      15x |
| `uuid6()`          | 1069 ns |   108 ns |     9.9x |
| `uuid5(ns, name)`  | 1550 ns |   139 ns |      11x |
| `UUID(hex_string)` |  700 ns |    68 ns |      10x |
| `str(u)`           |  354 ns |    82 ns |     4.3x |
| `u.bytes`          |   63 ns |    29 ns |     2.2x |

The benchmark suite compares the two on your machine: `uv run pytest tests/test_benchmarks.py` (see below).

## Contributing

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
