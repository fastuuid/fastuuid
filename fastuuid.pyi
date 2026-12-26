"""A fast replacement for most of Python's `uuid` module, written in Rust."""

import uuid as _uuid
from collections.abc import Sequence
from typing import Any, Final, LiteralString, Protocol, Self, SupportsIndex, TypeAlias
from uuid import SafeUUID as SafeUUID

from typing_extensions import Buffer

__all__ = [
    "MAX",
    "NAMESPACE_DNS",
    "NAMESPACE_OID",
    "NAMESPACE_URL",
    "NAMESPACE_X500",
    "NIL",
    "RESERVED_FUTURE",
    "RESERVED_MICROSOFT",
    "RESERVED_NCS",
    "RFC_4122",
    "SafeUUID",
    "UUID",
    "__version__",
    "uuid1",
    "uuid3",
    "uuid4",
    "uuid4_as_strings_bulk",
    "uuid4_bulk",
    "uuid5",
    "uuid6",
    "uuid7",
    "uuid7_as_strings_bulk",
    "uuid7_bulk",
    "uuid8",
    "uuid_v1mc",
]

# UUID has properties called int and bytes, which hide the builtins inside the class
_Int: TypeAlias = int
_Bytes: TypeAlias = bytes
_FieldsType: TypeAlias = tuple[int, int, int, int, int, int]
_AnyUUID: TypeAlias = UUID | _uuid.UUID

class _HasBytes(Protocol):
    @property
    def bytes(self) -> _Bytes | bytearray: ...

# A namespace for uuid3() and uuid5(): any object whose `bytes` are 16 bytes, such as either UUID
_Namespace: TypeAlias = UUID | _uuid.UUID | _HasBytes
# str, encoded as UTF-8, or any object with the buffer protocol (bytes, bytearray, memoryview, array, ...)
_Name: TypeAlias = str | Buffer

__version__: Final[str]
NAMESPACE_DNS: Final[UUID]
NAMESPACE_URL: Final[UUID]
NAMESPACE_OID: Final[UUID]
NAMESPACE_X500: Final[UUID]
NIL: Final[UUID]
MAX: Final[UUID]
RESERVED_NCS: Final[LiteralString]
RFC_4122: Final[LiteralString]
RESERVED_MICROSOFT: Final[LiteralString]
RESERVED_FUTURE: Final[LiteralString]

class UUID:
    """A UUID, with the same constructor, properties and comparisons as `uuid.UUID`, though not a subclass of it.

    It equals, sorts and hashes with a `uuid.UUID` of the same value. Immutable, as `uuid.UUID` is, so a copy of a
    `fastuuid.UUID` is the UUID itself.
    """

    def __new__(
        cls,
        hex: str | None = ...,
        bytes: _Bytes | None = ...,
        bytes_le: _Bytes | None = ...,
        fields: Sequence[SupportsIndex] | None = ...,
        int: SupportsIndex | None = ...,
        version: SupportsIndex | None = ...,
        *,
        is_safe: SafeUUID | _Int | None = ...,
    ) -> Self:
        """Make a UUID from exactly one of `hex`, `bytes`, `bytes_le`, `fields` or `int`.

        `hex` takes the forms `uuid.UUID` takes: 32 hex digits, with or without hyphens, braces or a `urn:uuid:`
        prefix. `fields` is the six fields of `UUID.fields`. `version`, 1 to 8, sets the version and variant bits.
        """
    # __init__ takes the same arguments and changes nothing, so that a subclass's __init__ may call super().__init__().
    # From a subclass's own __init__, arguments that would give another value are a TypeError.
    def __init__(
        self,
        hex: str | None = ...,
        bytes: _Bytes | None = ...,
        bytes_le: _Bytes | None = ...,
        fields: Sequence[SupportsIndex] | None = ...,
        int: SupportsIndex | None = ...,
        version: SupportsIndex | None = ...,
        *,
        is_safe: SafeUUID | _Int | None = ...,
    ) -> None: ...
    @property
    def int(self) -> _Int:
        """The UUID as a 128-bit integer."""
    @property
    def bytes(self) -> _Bytes:
        """The UUID as 16 bytes, most significant first."""
    @property
    def bytes_le(self) -> _Bytes:
        """The UUID as 16 bytes, with its first three fields little-endian, as Microsoft's GUIDs store them."""
    @property
    def hex(self) -> str:
        """The UUID as 32 lowercase hex digits, without hyphens."""
    @property
    def urn(self) -> str:
        """The UUID as a URN: `urn:uuid:` and the hyphenated form."""
    @property
    def variant(self) -> str:
        """The variant: one of `RESERVED_NCS`, `RFC_4122`, `RESERVED_MICROSOFT` or `RESERVED_FUTURE`."""
    @property
    def is_safe(self) -> SafeUUID:
        """Whether the UUID was made safely for multiple processes: always `SafeUUID.unknown` unless given."""
    @property
    def version(self) -> _Int | None:
        """The version bits, as `uuid.UUID` reads them: for the RFC 4122/9562 variant only, None for the others."""
    @property
    def fields(self) -> _FieldsType:
        """The six fields: `(time_low, time_mid, time_hi_version, clock_seq_hi_variant, clock_seq_low, node)`."""
    @property
    def time_low(self) -> _Int:
        """The first 32 bits."""
    @property
    def time_mid(self) -> _Int:
        """The next 16 bits."""
    @property
    def time_hi_version(self) -> _Int:
        """The next 16 bits, holding the version."""
    @property
    def clock_seq_hi_variant(self) -> _Int:
        """The next 8 bits, holding the variant."""
    @property
    def clock_seq_low(self) -> _Int:
        """The next 8 bits."""
    @property
    def clock_seq(self) -> _Int:
        """The 14-bit clock sequence of a version 1 or 6 UUID."""
    @property
    def time(self) -> _Int:
        """The timestamp, as `uuid.UUID` reads it from Python 3.14.

        Version 1 and 6: 100ns intervals since 15 October 1582. Version 7: milliseconds since 1970.
        """
    @property
    def node(self) -> _Int:
        """The last 48 bits: a MAC address or a random node in version 1 and 6 UUIDs."""
    def __int__(self) -> _Int: ...
    def __eq__(self, other: object, /) -> bool: ...
    def __lt__(self, other: _AnyUUID, /) -> bool: ...
    def __le__(self, other: _AnyUUID, /) -> bool: ...
    def __gt__(self, other: _AnyUUID, /) -> bool: ...
    def __ge__(self, other: _AnyUUID, /) -> bool: ...
    def __hash__(self) -> _Int: ...
    def __copy__(self) -> Self: ...
    def __deepcopy__(self, memo: dict[_Int, Any], /) -> Self: ...
    def __reduce__(self) -> str | tuple[Any, ...]: ...
    # Completes a pickle made by fastuuid 0.14 or earlier, or gives a subclass instance its attributes
    def __setstate__(self, state: Any, /) -> None: ...

def uuid1(node: SupportsIndex | None = None, clock_seq: int | None = None) -> UUID:
    """Make a version 1 UUID from the current time, a clock sequence and a node.

    Without `node`, uses `uuid.getnode()`: normally this machine's MAC address, which anyone seeing the UUID can read.
    `uuid_v1mc()` uses a random node instead. Without `clock_seq`, picks a random one.
    """

def uuid_v1mc() -> UUID:
    """Make a version 1 UUID with a random node instead of this machine's MAC address.

    Like Postgres' `uuid_generate_v1mc()`: time-based without identifying the machine.
    """

def uuid3(namespace: _Namespace, name: _Name) -> UUID:
    """Make a version 3 UUID from a namespace UUID and a name, hashed with MD5."""

def uuid4() -> UUID:
    """Make a random version 4 UUID."""

def uuid4_bulk(n: SupportsIndex) -> list[UUID]:
    """Make a list of `n` random version 4 UUIDs. `MemoryError` if they do not fit in memory."""

def uuid4_as_strings_bulk(n: SupportsIndex) -> list[str]:
    """Make a list of `n` random version 4 UUIDs as 32 lowercase hex digits without hyphens."""

def uuid5(namespace: _Namespace, name: _Name) -> UUID:
    """Make a version 5 UUID from a namespace UUID and a name, hashed with SHA-1."""

def uuid6(node: int | None = None, clock_seq: int | None = None) -> UUID:
    """Make a version 6 UUID: version 1's fields, reordered so that UUIDs sort by creation time.

    Defaults as `uuid1()`: `node` from `uuid.getnode()`, a random `clock_seq`.
    """

def uuid7() -> UUID:
    """Make a time-ordered version 7 UUID. UUIDs from one process increase in creation order, across all threads."""

def uuid7_bulk(n: SupportsIndex) -> list[UUID]:
    """Make a list of `n` time-ordered version 7 UUIDs. `MemoryError` if they do not fit in memory."""

def uuid7_as_strings_bulk(n: SupportsIndex) -> list[str]:
    """Make a list of `n` time-ordered version 7 UUIDs as 32 lowercase hex digits without hyphens."""

def uuid8(a: int | None = None, b: int | None = None, c: int | None = None) -> UUID:
    """Make a version 8 UUID from three custom blocks, as `uuid.uuid8()`.

    `a` fills the first 48 bits, `b` the next 12 and `c` the last 62, each masked to its width. A block not given is
    random.
    """
