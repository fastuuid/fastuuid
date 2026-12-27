"""Properties that hold for every value: how the forms of a UUID relate to each other, where fastuuid agrees with the
uuid module, and what each generator guarantees about its arguments, its bits and its order."""

import array
import copy
import copyreg
import hashlib
import importlib.metadata
import inspect
import pickle
import pickletools
import re
import sys
import time
import uuid
import weakref
from typing import Any, cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import fastuuid
from fastuuid import UUID

from .strategies import ALL_BITS, RFC_VARIANT, VARIANT_MASK, VERSION_MASK, uuid_ints, uuid_strings

STR_FORM = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
SIMPLE_FORM = re.compile(r"[0-9a-f]{32}")

# Ints of any size, negative or wider than any field, for arguments the uuid module masks or range-checks
ANY_INT = st.integers(min_value=-(2**80), max_value=2**80)
OUT_OF_128_BITS = st.integers(max_value=-1) | st.integers(min_value=2**128)

NODE_BITS = 2**48 - 1
CLOCK_SEQ_BITS = 0x3FFF << 48
MULTICAST_BIT = 1 << 40


def _clock_seq(u):
    return (u.clock_seq_hi_variant & 0x3F) << 8 | u.clock_seq_low


# Forms and representations


@given(uuid_ints())
def test_every_form_gives_back_the_same_uuid(value):
    u = UUID(int=value)
    forms = [
        UUID(str(u)),
        UUID(str(u).upper()),
        UUID(u.hex),
        UUID(u.hex.upper()),
        UUID("{" + str(u) + "}"),
        UUID("{" + u.hex + "}"),
        UUID(u.urn),
        UUID(bytes=u.bytes),
        UUID(bytes_le=u.bytes_le),
        UUID(fields=u.fields),
        UUID(int=int(u)),
        copy.copy(u),
        copy.deepcopy(u),
        *(pickle.loads(pickle.dumps(u, protocol)) for protocol in range(pickle.HIGHEST_PROTOCOL + 1)),
    ]
    for other in forms:
        assert other == u
        assert other.int == value
        assert hash(other) == hash(u)


@given(uuid_ints())
def test_forms_agree_with_each_other(value):
    u = UUID(int=value)
    text = str(u)
    assert STR_FORM.fullmatch(text)
    assert u.hex == text.replace("-", "")
    assert u.urn == "urn:uuid:" + text
    assert repr(u) == f"UUID('{text}')"
    assert f"{u}" == text
    assert int(u) == u.int == value
    assert u.bytes == value.to_bytes(16, "big")
    b = u.bytes
    # bytes_le: the first three fields little-endian, the rest as they are
    assert u.bytes_le == b[3::-1] + b[5:3:-1] + b[7:5:-1] + b[8:]
    fields = u.fields
    assert fields == (u.time_low, u.time_mid, u.time_hi_version, u.clock_seq_hi_variant, u.clock_seq_low, u.node)
    time_low, time_mid, time_hi_version, clock_seq_hi_variant, clock_seq_low, node = fields
    rebuilt = (
        time_low << 96
        | time_mid << 80
        | time_hi_version << 64
        | clock_seq_hi_variant << 56
        | clock_seq_low << 48
        | node
    )
    assert rebuilt == value


@given(uuid_ints())
def test_version_and_variant_read_from_their_bits(value):
    u = UUID(int=value)
    variant_bits = value >> 61 & 0b111
    if variant_bits < 0b100:
        expected_variant = uuid.RESERVED_NCS
    elif variant_bits < 0b110:
        expected_variant = uuid.RFC_4122
    elif variant_bits == 0b110:
        expected_variant = uuid.RESERVED_MICROSOFT
    else:
        expected_variant = uuid.RESERVED_FUTURE
    assert u.variant is expected_variant  # the very string, as uuid.UUID gives it
    # As uuid.UUID: a version only for the RFC variant, whatever the four bits hold
    assert u.version == (value >> 76 & 0xF if expected_variant == uuid.RFC_4122 else None)


@given(uuid_ints())
def test_time_read_by_version(value):
    # RFC 9562: version 6 stores the 60-bit timestamp most significant bits first, version 7 a Unix time in
    # milliseconds, and every other layout as version 1 does. Checked on every Python; uuid.UUID decodes versions 6
    # and 7 this way only from 3.14.
    u = UUID(int=value)
    if u.version == 6:
        expected = (value >> 96) << 28 | (value >> 80 & 0xFFFF) << 12 | (value >> 64 & 0xFFF)
    elif u.version == 7:
        expected = value >> 80
    else:
        expected = (value >> 64 & 0xFFF) << 48 | (value >> 80 & 0xFFFF) << 32 | value >> 96
    assert u.time == expected


@given(t=st.integers(0, 2**60 - 1), clock_seq=st.integers(0, 2**14 - 1), node=st.integers(0, NODE_BITS))
def test_v1_and_v6_layouts_decode_to_the_same_fields(t, clock_seq, node):
    # The two layouts of RFC 9562, built bit by bit, must decode to the same timestamp, clock sequence and node
    clock_seq_field = (0b10 << 14 | clock_seq) << 48
    v1 = (t & 0xFFFF_FFFF) << 96 | (t >> 32 & 0xFFFF) << 80 | 1 << 76 | (t >> 48) << 64 | clock_seq_field | node
    v6 = (t >> 12) << 80 | 6 << 76 | (t & 0xFFF) << 64 | clock_seq_field | node
    for value, version in ((v1, 1), (v6, 6)):
        u = UUID(int=value)
        assert u.version == version
        assert u.variant == uuid.RFC_4122
        assert (u.time, _clock_seq(u), u.node) == (t, clock_seq, node)


def test_uuids_are_immutable():
    u = UUID(int=1)
    for name in ("int", "hex", "bytes", "version", "node", "anything"):
        with pytest.raises((AttributeError, TypeError)):
            setattr(u, name, 2)
    assert u.int == 1


# Equality, order and hashing


@given(uuid_ints(), uuid_ints())
def test_order_and_equality_follow_the_int(a, b):
    x, y = UUID(int=a), UUID(int=b)
    assert (x < y, x <= y, x == y, x != y, x > y, x >= y) == (a < b, a <= b, a == b, a != b, a > b, a >= b)
    if x == y:
        assert hash(x) == hash(y)


@given(st.lists(uuid_ints()))
def test_sorts_as_stdlib_does(values):
    fast = [u.int for u in sorted(UUID(int=v) for v in values)]
    assert fast == [u.int for u in sorted(uuid.UUID(int=v) for v in values)]


@given(uuid_ints())
def test_never_equal_to_values_that_are_not_uuids(value):
    u = UUID(int=value)
    for other in (value, str(u), u.hex, u.bytes, None):
        assert u != other
        assert not u == other  # == itself is under test, not only !=
    with pytest.raises(TypeError):
        cast(Any, u) < value  # Any: the type checker rightly rejects this comparison


# Interoperating with uuid.UUID: equal, ordered and hashed by value, as 1 and 1.0 are


class StdlibSubclass(uuid.UUID):
    pass


@given(uuid_ints(), uuid_ints())
def test_compares_with_stdlib_both_ways(a, b):
    expected = (a < b, a <= b, a == b, a != b, a > b, a >= b)
    f = UUID(int=a)
    for s in (uuid.UUID(int=b), StdlibSubclass(int=b)):
        assert (f < s, f <= s, f == s, f != s, f > s, f >= s) == expected
        assert (s > f, s >= f, s == f, s != f, s < f, s <= f) == expected


@given(uuid_ints())
def test_hash_is_the_stdlib_hash(value):
    assert hash(UUID(int=value)) == hash(uuid.UUID(int=value)) == hash(value)


MODULUS = sys.hash_info.modulus
HASH_EDGES = sorted(
    {
        0,
        1,
        MODULUS - 1,
        MODULUS,
        MODULUS + 1,
        2 * MODULUS - 1,
        2 * MODULUS,
        2**64 - 1,
        2**64,
        2**127,
        ALL_BITS // MODULUS * MODULUS,
        ALL_BITS // MODULUS * MODULUS - 1,
        ALL_BITS,
    }
)


@pytest.mark.parametrize("value", HASH_EDGES)
def test_hash_at_the_edges_of_the_modulus(value):
    assert hash(UUID(int=value)) == hash(uuid.UUID(int=value)) == hash(value)


def test_python_still_hashes_ints_and_uuids_as_fastuuid_assumes():
    # fastuuid computes hash(self.int) itself, without calling Python: the value modulo sys.hash_info.modulus, the
    # Mersenne prime 2**61 - 1 on 64-bit builds and 2**31 - 1 on 32-bit ones. Should CPython ever change how ints
    # hash, or uuid.UUID stop hashing as its int, this fails rather than equal UUIDs of the two kinds silently
    # hashing apart (which would break sets and dicts that mix them).
    bits = 61 if sys.maxsize > 2**32 else 31
    assert sys.hash_info.modulus == 2**bits - 1
    for value in HASH_EDGES:
        assert hash(value) == value % sys.hash_info.modulus
        assert hash(uuid.UUID(int=value)) == hash(value)


@given(st.lists(uuid_ints()))
def test_mixed_sets_dicts_and_sorting(values):
    fast = [UUID(int=value) for value in values]
    std = [uuid.UUID(int=value) for value in values]
    assert set(fast) == set(std)
    assert len(set(fast) | set(std)) == len(set(values))
    positions = {u: i for i, u in enumerate(fast)}
    assert all(u in positions for u in std)
    assert [u.int for u in sorted(fast + std)] == sorted(values * 2)


# Constructor arguments


@given(OUT_OF_128_BITS)
def test_int_out_of_range_as_stdlib(value):
    for cls in (uuid.UUID, UUID):
        with pytest.raises(ValueError, match=r"int is out of range \(need a 128-bit value\)"):
            cls(int=value)


@given(uuid_ints(), st.integers(1, 8))
def test_version_argument_changes_only_version_and_variant(value, version):
    u = UUID(int=value, version=version)
    assert u.version == version
    assert u.variant == uuid.RFC_4122
    assert (u.int ^ value) & ~(VERSION_MASK | VARIANT_MASK) == 0
    assert u.int & (VERSION_MASK | VARIANT_MASK) == version << 76 | RFC_VARIANT
    assert UUID(int=u.int, version=version) == u  # setting it again changes nothing


@given(uuid_ints(), st.integers(max_value=0) | st.integers(min_value=9))
def test_bad_version_as_stdlib(value, version):
    for cls in (uuid.UUID, UUID):
        with pytest.raises(ValueError, match="illegal version number"):
            cls(int=value, version=version)


# Every string fastuuid reads: 32 hex digits, plain or hyphenated, alone, in braces or after urn:uuid: in any case
_DIGITS = r"(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})"
ACCEPTED_STRING = re.compile(rf"\{{{_DIGITS}\}}|(?:(?i:urn:uuid:))?{_DIGITS}", re.ASCII)


@given(uuid_strings())
def test_strings_read_exactly_the_documented_forms(text):
    # Both ways: nothing else is read (fastuuid is stricter than uuid.UUID, see the README), none of these is refused,
    # and they are read as the standard library reads them
    if not ACCEPTED_STRING.fullmatch(text):
        with pytest.raises(ValueError, match="^badly formed hexadecimal UUID string$"):
            UUID(text)
        return
    # fastuuid reads the urn: prefix in any case, uuid.UUID only in lower case
    lowered = "urn:uuid:" + text[9:] if text[:9].lower() == "urn:uuid:" else text
    assert UUID(text).int == uuid.UUID(lowered).int


def test_documented_parse_differences():
    simple = "12345678123456781234567812345678"
    hyphenated = "12345678-1234-5678-1234-567812345678"
    # Read by uuid.UUID only: hyphens elsewhere, urn: with braces
    for text in ("1234-5678" + simple[8:], simple[:16] + "-" + simple[16:], "urn:uuid:{" + hyphenated + "}"):
        assert uuid.UUID(text).hex == simple
        with pytest.raises(ValueError):
            UUID(text)
    # What int() tolerates in uuid.UUID's parsing: spaces, a sign, underscores, non-ASCII digits
    for text in (" " + simple[1:], "+" + simple[1:], simple[:4] + "_" + simple[5:], "１" + simple[1:]):
        with pytest.raises(ValueError):
            UUID(text)
    # Read by fastuuid only: an upper-case URN prefix
    assert UUID("URN:UUID:" + hyphenated).hex == simple
    with pytest.raises(ValueError):
        uuid.UUID("URN:UUID:" + hyphenated)


@pytest.mark.parametrize(
    "call",
    [
        lambda value: UUID(int=value),
        lambda value: UUID(int=0, version=value),
        lambda value: fastuuid.uuid1(node=value),
        lambda value: fastuuid.uuid1(node=1, clock_seq=value),
        lambda value: fastuuid.uuid6(node=value),
        lambda value: fastuuid.uuid6(node=1, clock_seq=value),
        lambda value: fastuuid.uuid8(a=value),
    ],
)
@pytest.mark.parametrize("value", ["1", 1.5, b"1", [1]])
def test_non_int_arguments_are_type_errors(call, value):
    with pytest.raises(TypeError):
        call(value)


# Generators: arguments


@given(node=ANY_INT, clock_seq=ANY_INT)
def test_uuid1_arguments_as_stdlib(node, clock_seq):
    # A node outside 48 bits is an error; any clock_seq keeps its low 14 bits
    try:
        expected = uuid.uuid1(node=node, clock_seq=clock_seq)
    except ValueError:
        with pytest.raises(ValueError, match=r"field 6 out of range \(need a 48-bit value\)"):
            fastuuid.uuid1(node=node, clock_seq=clock_seq)
        return
    u = fastuuid.uuid1(node=node, clock_seq=clock_seq)
    assert u.node == expected.node == node
    assert _clock_seq(u) == expected.clock_seq == clock_seq & 0x3FFF
    assert (u.version, u.variant) == (1, uuid.RFC_4122)


@given(node=ANY_INT, clock_seq=ANY_INT)
def test_uuid6_arguments_as_stdlib(node, clock_seq):
    # Unlike uuid1(), uuid6() keeps the low 48 bits of any node
    u = fastuuid.uuid6(node=node, clock_seq=clock_seq)
    assert u.node == node & NODE_BITS
    assert _clock_seq(u) == clock_seq & 0x3FFF
    assert (u.version, u.variant) == (6, uuid.RFC_4122)
    if sys.version_info >= (3, 14):
        expected = getattr(uuid, "uuid6")(node=node, clock_seq=clock_seq)  # getattr: ty checks against 3.11
        assert (u.node, _clock_seq(u)) == (expected.node, expected.clock_seq)


@given(a=st.none() | ANY_INT, b=st.none() | ANY_INT, c=st.none() | ANY_INT)
def test_uuid8_keeps_the_blocks_given(a, b, c):
    u = fastuuid.uuid8(a, b, c)
    assert (u.version, u.variant) == (8, uuid.RFC_4122)
    if a is not None:
        assert u.int >> 80 == a & NODE_BITS
    if b is not None:
        assert u.int >> 64 & 0xFFF == b & 0xFFF
    if c is not None:
        assert u.int & (2**62 - 1) == c & (2**62 - 1)


# Generators: random bits. Over 10,000 UUIDs each random bit must be set close to half the time, and each fixed bit
# never vary. This catches a mask or shift that zeroes or repeats bits, which checking the version and variant
# misses. A fair bit lands outside 45-55% about once in 10^23 runs, so the test does not flake.

SAMPLES = 10_000
NOT_VERSION_OR_VARIANT = ALL_BITS & ~(VERSION_MASK | VARIANT_MASK)


def _ints(made):
    return [u if isinstance(u, int) else int(u, 16) if isinstance(u, str) else u.int for u in made]


RANDOM_BITS = {
    # name: (make SAMPLES values, bits that must be random, bits that are fixed, their value)
    "uuid4": (lambda: [fastuuid.uuid4() for _ in range(SAMPLES)], NOT_VERSION_OR_VARIANT, 4 << 76 | RFC_VARIANT),
    "uuid4_bulk": (lambda: fastuuid.uuid4_bulk(SAMPLES), NOT_VERSION_OR_VARIANT, 4 << 76 | RFC_VARIANT),
    "uuid4_as_strings_bulk": (
        lambda: fastuuid.uuid4_as_strings_bulk(SAMPLES),
        NOT_VERSION_OR_VARIANT,
        4 << 76 | RFC_VARIANT,
    ),
    "uuid8": (lambda: [fastuuid.uuid8() for _ in range(SAMPLES)], NOT_VERSION_OR_VARIANT, 8 << 76 | RFC_VARIANT),
    # Version 7: 48 bits of time, then a 16-bit counter that keeps UUIDs in order within a millisecond, then 58 bits
    # that are random every time
    "uuid7": (lambda: [fastuuid.uuid7() for _ in range(SAMPLES)], 2**58 - 1, 7 << 76 | RFC_VARIANT),
    "uuid7_bulk": (lambda: fastuuid.uuid7_bulk(SAMPLES), 2**58 - 1, 7 << 76 | RFC_VARIANT),
    "uuid7_as_strings_bulk": (lambda: fastuuid.uuid7_as_strings_bulk(SAMPLES), 2**58 - 1, 7 << 76 | RFC_VARIANT),
    # Version 1 and 6: a random clock sequence when none is given; uuid_v1mc() also a random node, multicast bit set
    "uuid1": (lambda: [fastuuid.uuid1(node=5) for _ in range(SAMPLES)], CLOCK_SEQ_BITS, 1 << 76 | RFC_VARIANT | 5),
    "uuid6": (lambda: [fastuuid.uuid6(node=5) for _ in range(SAMPLES)], CLOCK_SEQ_BITS, 6 << 76 | RFC_VARIANT | 5),
    "uuid_v1mc": (
        lambda: [fastuuid.uuid_v1mc() for _ in range(SAMPLES)],
        CLOCK_SEQ_BITS | NODE_BITS & ~MULTICAST_BIT,
        1 << 76 | RFC_VARIANT | MULTICAST_BIT,
    ),
}
# The bits fixed by each generator: the version and variant, and for version 1 and 6 the node
FIXED_BITS = {
    name: VERSION_MASK | VARIANT_MASK | (NODE_BITS if name in ("uuid1", "uuid6") else 0) for name in RANDOM_BITS
}
FIXED_BITS["uuid_v1mc"] = VERSION_MASK | VARIANT_MASK | MULTICAST_BIT


@pytest.mark.parametrize("name", RANDOM_BITS)
def test_random_bits_are_random_and_fixed_bits_fixed(name):
    make, random_mask, fixed_value = RANDOM_BITS[name]
    values = _ints(make())
    assert len(values) == SAMPLES
    fixed_mask = FIXED_BITS[name]
    assert all(value & fixed_mask == fixed_value for value in values)
    rows = [format(value, "0128b") for value in values]
    for position, column in enumerate(zip(*rows, strict=True)):
        bit = 127 - position
        if random_mask >> bit & 1:
            fraction = column.count("1") / SAMPLES
            assert 0.45 < fraction < 0.55, f"bit {bit} set in {fraction:.1%} of {name}"


# Generators: bulk functions


@settings(max_examples=50)
@given(st.integers(0, 300))
def test_bulk_functions(n):
    for make, version in ((fastuuid.uuid4_bulk, 4), (fastuuid.uuid7_bulk, 7)):
        made = make(n)
        assert len(made) == n
        assert all(isinstance(u, UUID) and u.version == version and u.variant == uuid.RFC_4122 for u in made)
        assert len(set(made)) == n
    for make, version in ((fastuuid.uuid4_as_strings_bulk, 4), (fastuuid.uuid7_as_strings_bulk, 7)):
        made = make(n)
        assert len(made) == n
        assert all(SIMPLE_FORM.fullmatch(text) and UUID(text).version == version for text in made)
        assert len(set(made)) == n
    v7 = fastuuid.uuid7_bulk(n)
    assert v7 == sorted(v7)
    v7_strings = fastuuid.uuid7_as_strings_bulk(n)
    assert v7_strings == sorted(v7_strings)  # fixed-width lowercase hex sorts as the values do


BULK = [fastuuid.uuid4_bulk, fastuuid.uuid4_as_strings_bulk, fastuuid.uuid7_bulk, fastuuid.uuid7_as_strings_bulk]


@pytest.mark.parametrize("make", BULK)
def test_bulk_negative_count(make):
    with pytest.raises(OverflowError):
        make(-1)


@pytest.mark.parametrize("make", BULK)
@pytest.mark.parametrize("n", [sys.maxsize // 2, sys.maxsize])  # beyond memory on 64-bit and 32-bit systems
def test_bulk_count_too_large_is_a_memory_error(make, n):
    # Not a crash of the whole process, as when the memory was not reserved first
    with pytest.raises(MemoryError):
        make(n)


# Generators: order across calls


V1_AND_V6 = {
    "uuid1": fastuuid.uuid1,
    "uuid1(node, clock_seq)": lambda: fastuuid.uuid1(node=7, clock_seq=7),
    "uuid_v1mc": fastuuid.uuid_v1mc,
    "uuid6": fastuuid.uuid6,
    "uuid6(node, clock_seq)": lambda: fastuuid.uuid6(node=7, clock_seq=7),
}


@given(st.lists(st.sampled_from(sorted(V1_AND_V6)), min_size=2, max_size=50))
def test_v1_and_v6_share_one_increasing_timestamp_sequence(names):
    times = [V1_AND_V6[name]().time for name in names]
    assert all(earlier < later for earlier, later in zip(times, times[1:]))


V7 = {
    "uuid7": lambda: [fastuuid.uuid7()],
    "uuid7_bulk": lambda: fastuuid.uuid7_bulk(5),
    "uuid7_as_strings_bulk": lambda: fastuuid.uuid7_as_strings_bulk(5),
}


@given(st.lists(st.sampled_from(sorted(V7)), min_size=2, max_size=50))
def test_v7_from_every_function_in_one_increasing_sequence(names):
    values = _ints([made for name in names for made in V7[name]()])
    assert all(earlier < later for earlier, later in zip(values, values[1:]))


def _v7_state(value):
    """A version 7 UUID's millisecond and 16-bit counter, as millis << 16 | counter: the counter is rand_a's 12 bits
    and the first 4 of rand_b."""
    return (value >> 80) << 16 | (value >> 64 & 0xFFF) << 4 | (value >> 58 & 0xF)


def test_uuid7_counter_follows_rfc_9562_method_1():
    # RFC 9562 section 6.2, method 1: within a millisecond the counter goes up by one; a new millisecond starts it at
    # a random value, below 2**15 here so that at least 32768 follow; running out carries into the millisecond.
    states = [_v7_state(fastuuid.uuid7().int) for _ in range(20_000)]
    for earlier, later in zip(states, states[1:]):
        assert later > earlier
        if later != earlier + 1:
            assert later >> 16 > earlier >> 16
            assert later & 0xFFFF < 2**15


def test_uuid7_counter_starts_each_millisecond_at_random():
    # A UUID made in a new millisecond shows its seed: random, so the counter does not reveal how many UUIDs came
    # before, and below 2**15
    seeds = []
    for _ in range(200):
        millis = time.time_ns() // 10**6
        while time.time_ns() // 10**6 == millis:
            pass
        seeds.append(_v7_state(fastuuid.uuid7().int) & 0xFFFF)
    assert all(seed < 2**15 for seed in seeds)
    assert len(set(seeds)) > 150  # 200 draws from 32768 values repeat a few times at most


# The rest of the uuid module's API


@given(uuid_ints())
def test_clock_seq_as_stdlib(value):
    assert UUID(int=value).clock_seq == uuid.UUID(int=value).clock_seq


def test_is_safe():
    assert fastuuid.SafeUUID is uuid.SafeUUID
    for made in (UUID(int=1), fastuuid.uuid1(), fastuuid.uuid4(), fastuuid.uuid7()):
        assert made.is_safe is uuid.SafeUUID.unknown
    for member in uuid.SafeUUID:
        for given_as in (member, member.value):
            u = UUID(int=1, is_safe=given_as)
            assert u.is_safe is member
            # Kept by copies and pickles, and ignored by equality and hashing, as by uuid.UUID
            assert copy.copy(u).is_safe is member
            assert copy.deepcopy(u).is_safe is member
            for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
                assert pickle.loads(pickle.dumps(u, protocol)).is_safe is member
            assert u == UUID(int=1)
            assert hash(u) == hash(UUID(int=1))
    with pytest.raises(ValueError):
        UUID(int=1, is_safe=5)
    with pytest.raises(TypeError):
        cast(Any, UUID)(int=1, unknown=1)  # Any: the type checker rightly rejects the unknown keyword


def test_constants():
    for name in ("NAMESPACE_DNS", "NAMESPACE_URL", "NAMESPACE_OID", "NAMESPACE_X500"):
        constant = getattr(fastuuid, name)
        assert isinstance(constant, UUID)
        assert constant == getattr(uuid, name)
    assert fastuuid.NIL.int == 0
    assert fastuuid.MAX.int == ALL_BITS
    if sys.version_info >= (3, 14):
        assert (fastuuid.NIL, fastuuid.MAX) == (getattr(uuid, "NIL"), getattr(uuid, "MAX"))
    for name in ("RESERVED_NCS", "RFC_4122", "RESERVED_MICROSOFT", "RESERVED_FUTURE"):
        assert getattr(fastuuid, name) is getattr(uuid, name)


def test_version_attribute():
    assert fastuuid.__version__ == importlib.metadata.version("fastuuid")


@given(namespace=uuid_ints(), name=st.text())
def test_name_based_take_every_namespace_and_name_stdlib_does(namespace, name):
    encoded = name.encode()
    for fast, std in ((fastuuid.uuid3, uuid.uuid3), (fastuuid.uuid5, uuid.uuid5)):
        expected = std(uuid.UUID(int=namespace), name)
        for given_namespace in (UUID(int=namespace), uuid.UUID(int=namespace)):
            for given_name in (name, encoded, bytearray(encoded), memoryview(encoded)):
                assert fast(given_namespace, given_name) == expected


@pytest.mark.parametrize("make", [fastuuid.uuid3, fastuuid.uuid5])
def test_name_based_wrong_types(make):
    with pytest.raises(TypeError):
        make(str(fastuuid.NAMESPACE_DNS), b"name")
    with pytest.raises(TypeError):
        make(fastuuid.NAMESPACE_DNS, 5)


@pytest.mark.parametrize("name", ["uuid3", "uuid5"])
def test_name_based_take_any_namespace_with_16_bytes_as_stdlib(name):
    class Namespace:
        bytes = uuid.NAMESPACE_DNS.bytes

    assert getattr(fastuuid, name)(Namespace(), "x") == getattr(uuid, name)(Namespace(), "x")
    Namespace.bytes = b"short"
    with pytest.raises(TypeError, match="namespace must be a UUID"):
        getattr(fastuuid, name)(Namespace(), "x")


@given(uuid_ints())
def test_fields_any_sequence(value):
    fields = UUID(int=value).fields
    assert UUID(fields=list(fields)).int == value
    with pytest.raises(ValueError, match="fields is not a 6-tuple"):
        UUID(fields=list(fields)[:5])


def test_copies_of_a_uuid_are_itself():
    # Immutable, so a copy is the object itself, as for int and str
    u = UUID(int=1)
    assert copy.copy(u) is u
    assert copy.deepcopy(u) is u
    assert copy.deepcopy([u, u])[0] is u


def test_weak_references():
    u = UUID(int=1)
    assert weakref.ref(u)() is u


def test_subclass_repr_names_the_subclass():
    class Mine(UUID):
        pass

    assert repr(Mine(int=1)) == "Mine('00000000-0000-0000-0000-000000000001')"
    assert repr(UUID(int=1)) == "UUID('00000000-0000-0000-0000-000000000001')"


def test_subclass_str_used_by_repr_and_urn_as_stdlib():
    for base in (UUID, uuid.UUID):

        class Shown(cast(Any, base)):
            def __str__(self):
                return "it's"

        u = Shown(int=1)
        assert (repr(u), u.urn) == ('Shown("it\'s")', "urn:uuid:it's")


def test_unencodable_string_is_badly_formed():
    with pytest.raises(ValueError, match="badly formed hexadecimal UUID string"):
        UUID("\ud800" * 32)


# Immutability, subclasses and pickles: what 1.0 commits to


def test_attributes_cannot_be_set_or_deleted():
    u = UUID(int=1)
    for change in (lambda: setattr(u, "int", 2), lambda: setattr(u, "x", 1), lambda: delattr(u, "int")):
        with pytest.raises(TypeError, match="UUID objects are immutable"):
            change()
    assert u.int == 1


@pytest.mark.parametrize("name", ["NAMESPACE_DNS", "NAMESPACE_URL", "NAMESPACE_OID", "NAMESPACE_X500", "NIL", "MAX"])
def test_constants_cannot_be_changed_through_setstate(name):
    constant = getattr(fastuuid, name)
    value = constant.int
    with pytest.raises(TypeError, match="UUID objects are immutable"):
        constant.__setstate__(b"\x01" * 16)
    assert constant.int == value


def test_setstate_only_completes_an_old_pickle():
    # Pickles from fastuuid 0.14 and earlier make UUID(None, None, None, None, 0, None), then give the value once
    blank = UUID(None, None, None, None, 0, None)
    blank.__setstate__(b"\x01" * 16)
    assert blank.int == int.from_bytes(b"\x01" * 16, "big")
    with pytest.raises(TypeError, match="UUID objects are immutable"):
        blank.__setstate__(bytes(16))
    with pytest.raises(TypeError, match="UUID objects are immutable"):
        UUID(int=5).__setstate__(bytes(16))


@pytest.mark.parametrize(
    "make",
    [
        lambda: UUID(int=0),
        lambda: UUID(int=False),
        lambda: UUID(None, None, None, None, 0),
        lambda: UUID(int=0, version=None),
        lambda: UUID(None, None, None, None, 0, None, is_safe=uuid.SafeUUID.unknown),
        lambda: pickle.loads(pickle.dumps(UUID(int=0))),
        lambda: copy.copy(fastuuid.NIL),
        lambda: fastuuid.NIL,
    ],
)
def test_nil_uuids_cannot_be_changed(make):
    # Only the exact call 0.14's pickles make may be completed by __setstate__; a nil UUID made any other way, and
    # perhaps already a dict key, cannot change
    nil = make()
    lookup = {nil: 1}
    with pytest.raises(TypeError, match="UUID objects are immutable"):
        nil.__setstate__(b"\x01" * 16)
    assert nil.int == 0
    assert lookup[nil] == 1


def test_version_is_the_sixth_positional_argument():
    hex_digits = "12345678123456781234567812345678"
    assert UUID(hex_digits, None, None, None, None, 4) == UUID(hex_digits, version=4)
    assert UUID(None, None, None, None, 1, 8).version == 8
    with pytest.raises(TypeError, match="at most 6 positional arguments"):
        UUID(None, None, None, None, 1, 4, 5)  # ty: ignore[too-many-positional-arguments]
    with pytest.raises(TypeError, match="multiple values for argument 'version'"):
        cast(Any, UUID)(None, None, None, None, 1, 4, version=4)
    assert str(inspect.signature(UUID)) == str(inspect.signature(uuid.UUID)).replace(
        "is_safe=<SafeUUID.unknown: None>", "is_safe=None"
    )


# The bytes of today's pickles of UUID(int=1), which must stay loadable by fastuuid 0.14 and later: a call to the
# class's __new__ with the value as int, through copyreg.__newobj__ (protocol 2 on has an opcode for it)
PICKLES_OF_INT_1 = {
    # copy_reg: Python 2's name for copyreg, which pickle writes at protocols 0 to 2 and maps back on loading
    0: b"ccopy_reg\n__newobj__\np0\n(cfastuuid\nUUID\np1\nNNNNI1\ntp2\nRp3\n.",
    1: b"ccopy_reg\n__newobj__\nq\x00(cfastuuid\nUUID\nq\x01NNNNK\x01tq\x02Rq\x03.",
    2: b"\x80\x02cfastuuid\nUUID\nq\x00(NNNNK\x01tq\x01\x81q\x02.",
}


@pytest.mark.parametrize("protocol", sorted(PICKLES_OF_INT_1))
def test_pickle_format_is_stable(protocol):
    assert pickle.dumps(UUID(int=1), protocol) == PICKLES_OF_INT_1[protocol]
    assert pickle.loads(PICKLES_OF_INT_1[protocol]) == UUID(int=1)


def test_pickles_name_nothing_fastuuid_0_14_lacks():
    # fastuuid 0.14 has fastuuid.UUID and the same __new__ arguments; anything else named would not load there
    for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
        globals_named = {
            arg for op, arg, _ in pickletools.genops(pickle.dumps(UUID(int=1), protocol)) if op.name == "GLOBAL"
        }
        assert globals_named <= {"copy_reg __newobj__", "fastuuid UUID"}
        if protocol >= 4:
            ops = [op.name for op, _, _ in pickletools.genops(pickle.dumps(UUID(int=1), protocol))]
            assert "STACK_GLOBAL" in ops and "NEWOBJ" in ops


class Child(UUID):
    pass


class WithInit(UUID):
    def __init__(self, value):
        super().__init__(hex=value)


class WithSlots(UUID):
    __slots__ = ("extra",)


class Counted(UUID):
    calls = 0

    def __init__(self, value):
        Counted.calls += 1


def test_subclass_init_may_call_super_init_as_with_stdlib():
    value = "12345678123456781234567812345678"
    for base in (UUID, uuid.UUID):

        class Sub(cast(Any, base)):  # Any: one class body for both bases
            def __init__(self, value):
                super().__init__(hex=value)

        assert str(Sub(value)) == "12345678-1234-5678-1234-567812345678"


@pytest.mark.parametrize("cls", [Child, WithInit, WithSlots])
def test_subclass_copies_and_pickles_keep_class_and_attributes(cls):
    u = cls("12345678123456781234567812345678")
    # Attributes set past __setattr__, which refuses, as for uuid.UUID
    if cls is WithSlots:
        getattr(WithSlots, "extra").__set__(u, [1, 2])
    else:
        u.__dict__.update(extra=[1, 2], me=u)  # me refers back to itself
    shallow, deep = copy.copy(u), copy.deepcopy(u)
    loaded = [pickle.loads(pickle.dumps(u, protocol)) for protocol in range(pickle.HIGHEST_PROTOCOL + 1)]
    for other in [shallow, deep, *loaded]:
        assert type(other) is cls
        assert other == u
        assert other is not u
        assert getattr(other, "extra") == [1, 2]
    assert getattr(shallow, "extra") is getattr(u, "extra")
    assert getattr(deep, "extra") is not getattr(u, "extra")
    if cls is not WithSlots:
        assert getattr(shallow, "me") is u
        assert getattr(deep, "me") is deep
        assert all(getattr(other, "me") is other for other in loaded)


def test_subclass_unpickling_and_copying_do_not_call_init():
    # As for uuid.UUID: the copy is made without calling __init__, whose arguments only the class knows
    u = Counted("12345678123456781234567812345678")
    copies = [copy.copy(u), copy.deepcopy(u)]
    copies += [pickle.loads(pickle.dumps(u, protocol)) for protocol in range(pickle.HIGHEST_PROTOCOL + 1)]
    assert all(type(other) is Counted and other == u for other in copies)
    assert Counted.calls == 1


class Tagged(UUID):
    """A subclass whose constructor takes other arguments, with its own __reduce__, as such a subclass needs."""

    def __new__(cls, value, tag):
        return super().__new__(cls, hex=value)

    def __init__(self, value, tag):
        self.__dict__["tag"] = tag

    def __reduce__(self):
        return (Tagged, (self.hex, self.__dict__["tag"]))


class OwnState(UUID):
    def __getstate__(self):
        return {"wrapped": dict(self.__dict__)}

    def __setstate__(self, state):
        self.__dict__.update(state)


def test_subclass_with_own_reduce_copies_and_pickles():
    u = Tagged("12345678123456781234567812345678", "x")
    copies = [copy.copy(u), copy.deepcopy(u)]
    copies += [pickle.loads(pickle.dumps(u, protocol)) for protocol in range(pickle.HIGHEST_PROTOCOL + 1)]
    for other in copies:
        assert type(other) is Tagged
        assert other == u
        assert getattr(other, "tag") == "x"


def test_subclass_with_own_state_methods_copies_as_it_pickles():
    u = OwnState(int=5)
    u.__dict__["x"] = 1
    expected = {"wrapped": {"x": 1}}
    assert copy.copy(u).__dict__ == expected
    assert copy.deepcopy(u).__dict__ == expected
    for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
        assert pickle.loads(pickle.dumps(u, protocol)).__dict__ == expected


def test_subclass_state_set_as_pickle_sets_it():
    # Into __dict__ directly, so names a property shadows and keys that are not str come through
    class Shadowed(UUID):
        @property
        def shadow(self):
            return "property"

    u = Shadowed(int=1)
    cast(Any, u.__dict__).update({"shadow": "instance", 1: "int key"})  # Any: a key that is not str, on purpose
    for other in (copy.copy(u), copy.deepcopy(u)):
        assert other.__dict__ == {"shadow": "instance", 1: "int key"}


@given(uuid_ints())
def test_is_safe_kept_by_subclass_copies(value):
    u = Child(int=value, is_safe=uuid.SafeUUID.safe)
    for other in (copy.copy(u), copy.deepcopy(u), pickle.loads(pickle.dumps(u))):
        assert type(other) is Child
        assert other.is_safe is uuid.SafeUUID.safe


# Parsing and arguments


@given(uuid_ints())
def test_urn_with_32_digits(value):
    text = "urn:uuid:" + uuid.UUID(int=value).hex
    assert UUID(text) == uuid.UUID(text)
    assert UUID(text.upper()).int == value  # uuid.UUID rejects the upper-case prefix; fastuuid takes it


@pytest.mark.parametrize(
    "name",
    [
        array.array("I", [1, 2, 3]),
        array.array("d", [1.5]),
        memoryview(b"abcdefgh").cast("I"),
        memoryview(b""),
        bytearray(b"name"),
    ],
    ids=["array-I", "array-d", "memoryview-I", "empty", "bytearray"],
)
@pytest.mark.parametrize("make", ["uuid3", "uuid5"])
def test_name_based_take_any_contiguous_buffer(make, name):
    # The name's raw bytes, as the uuid module adds them to the namespace's bytes from Python 3.12 (3.11's takes
    # only str); computed here so that every Python checks it
    algorithm, version = (hashlib.md5, 3) if make == "uuid3" else (hashlib.sha1, 5)
    digest = algorithm(uuid.NAMESPACE_DNS.bytes + memoryview(name).tobytes()).digest()
    expected = uuid.UUID(bytes=digest[:16], version=version)
    assert getattr(fastuuid, make)(fastuuid.NAMESPACE_DNS, name) == expected
    if sys.version_info >= (3, 12):
        assert getattr(uuid, make)(uuid.NAMESPACE_DNS, name) == expected


@pytest.mark.parametrize("make", ["uuid3", "uuid5"])
def test_name_based_reject_other_names_with_type_error(make):
    for name in (memoryview(b"abcdef")[::2], 5, None, 1.5):
        with pytest.raises(TypeError):
            getattr(uuid, make)(uuid.NAMESPACE_DNS, name)
        with pytest.raises(TypeError):
            getattr(fastuuid, make)(fastuuid.NAMESPACE_DNS, name)


class RaisingIndex:
    def __init__(self, error):
        self.error = error

    def __index__(self):
        raise self.error


@pytest.mark.parametrize(
    "error", [KeyboardInterrupt, RuntimeError, ZeroDivisionError, ValueError("mine"), OverflowError("mine")]
)
def test_errors_from_index_pass_through(error):
    calls = [
        lambda value: UUID(int=value),
        lambda value: UUID(int=1, version=value),
        lambda value: UUID(fields=(value, 1, 1, 1, 1, 1)),
        lambda value: fastuuid.uuid1(node=value),
    ]
    # (clock_seq, uuid6()'s node and uuid8()'s blocks are masked with &, as in the uuid module, which does not call
    # __index__)
    for call in calls:
        with pytest.raises(type(error) if isinstance(error, BaseException) else error) as raised:
            call(RaisingIndex(error))
        if isinstance(error, BaseException):
            assert raised.value is error  # not replaced by fastuuid's own message


def test_fields_length_checked_before_reading():
    # As uuid.UUID: a sequence of the wrong length is refused at once, however long
    start = time.perf_counter()
    for fields in (range(sys.maxsize), range(sys.maxsize // 2), range(10**8), [], [1] * 7):
        with pytest.raises(ValueError, match="fields is not a 6-tuple"):
            UUID(fields=cast(Any, fields))
    assert time.perf_counter() - start < 1


def test_fields_from_any_iterable_sequence():
    fields = uuid.UUID(int=2**100 + 12345).fields
    assert UUID(fields=cast(Any, range(6))) == uuid.UUID(fields=cast(Any, range(6)))
    assert UUID(fields=list(fields)).fields == fields


def test_uuid1_checks_clock_seq_before_node_as_stdlib():
    for make in (uuid.uuid1, fastuuid.uuid1):
        with pytest.raises(TypeError):
            make(node=2**48, clock_seq=cast(Any, "x"))  # Any: the type checker rightly rejects it


def test_keywords_given_as_none_still_count_as_given():
    # Not the call 0.14's pickles make, so not completable by __setstate__
    for made in (
        UUID(None, None, None, None, 0, None, is_safe=None),
        cast(Any, UUID)(None, None, None, None, 0, version=None),
    ):
        with pytest.raises(TypeError, match="UUID objects are immutable"):
            made.__setstate__(b"\x01" * 16)
    with pytest.raises(TypeError, match="multiple values for argument 'version'"):
        cast(Any, UUID)(None, None, None, None, 0, 4, version=None)
    with pytest.raises(TypeError, match="unexpected keyword argument 'other'"):
        cast(Any, UUID)(int=1, other=1)
    assert UUID(int=1, version=None, is_safe=None) == UUID(int=1)


def test_setstate_refuses_any_bytes_on_a_finished_uuid():
    for state in (b"abc", bytes(16), b"\x01" * 17):
        with pytest.raises(TypeError, match="UUID objects are immutable"):
            UUID(int=1).__setstate__(state)


def test_fields_longer_than_their_length_says():
    class Lying(list):
        def __len__(self):
            return 6

    with pytest.raises(ValueError, match="too many values to unpack"):
        UUID(fields=Lying([1, 1, 1, 1, 1, 1, 1]))


class Registered(UUID):
    pass


def test_copy_uses_a_reducer_registered_with_copyreg_as_pickle_does():
    copyreg.pickle(Registered, lambda u: (Registered, (None, None, None, None, u.int), {"from": "dispatch"}))
    try:
        u = Registered(int=12)
        for other in (copy.copy(u), copy.deepcopy(u), pickle.loads(pickle.dumps(u))):
            assert type(other) is Registered
            assert other == u
            assert other.__dict__ == {"from": "dispatch"}
    finally:
        copyreg.dispatch_table.pop(Registered)


class SlotsWithEmptyState(UUID):
    __slots__ = ("a",)

    def __getstate__(self):
        return {}


def test_empty_state_on_a_slots_only_subclass():
    u = SlotsWithEmptyState(int=3)
    for other in (copy.copy(u), copy.deepcopy(u), pickle.loads(pickle.dumps(u))):
        assert type(other) is SlotsWithEmptyState
        assert other == u


class TakesOtherArguments(UUID):
    def __new__(cls, value, tag):
        return super().__new__(cls, value)

    def __init__(self, value, tag):
        pass

    def __getnewargs__(self):
        return (self.hex, "tag")


class TakesOtherKeywords(UUID):
    def __new__(cls, value, *, tag):
        return super().__new__(cls, value)

    def __getnewargs_ex__(self):
        return (self.hex,), {"tag": "tag"}


@pytest.mark.parametrize("cls", [TakesOtherArguments, TakesOtherKeywords])
def test_subclass_new_arguments_from_getnewargs_as_stdlib(cls):
    u = cls("12345678123456781234567812345678", tag="tag")
    for other in (copy.copy(u), copy.deepcopy(u), pickle.loads(pickle.dumps(u))):
        assert type(other) is cls
        assert other == u


class AnswersAnything(UUID):
    def __getattr__(self, name):
        return None


def test_subclass_getattr_not_asked_for_getnewargs_as_stdlib():
    # Python looks special methods up on the class, so __getattr__ is not asked for __getnewargs__
    u = AnswersAnything(int=1)
    for other in (copy.copy(u), copy.deepcopy(u), pickle.loads(pickle.dumps(u))):
        assert type(other) is AnswersAnything
        assert other == u


def test_copy_reconstruct_has_the_signature_subclass_copies_use():
    # fastuuid copies subclass instances through this private function, as copy.copy and copy.deepcopy do
    parameters = list(inspect.signature(getattr(copy, "_reconstruct")).parameters)
    assert parameters[:7] == ["x", "memo", "func", "args", "state", "listiter", "dictiter"]
