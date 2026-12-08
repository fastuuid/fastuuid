"""Properties that hold for every value: how the forms of a UUID relate to each other, where fastuuid agrees with the
uuid module, and what each generator guarantees about its arguments, its bits and its order."""

import copy
import importlib.metadata
import pickle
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
    assert u.variant == expected_variant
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


@given(uuid_strings())
def test_strings_read_only_as_stdlib_reads_them(text):
    # fastuuid is stricter than uuid.UUID (see the README), so it may reject a string the standard library reads, but
    # any string it reads, the standard library must read as the same UUID.
    try:
        fast = UUID(text)
    except ValueError:
        return
    # fastuuid reads the urn: prefix in any case, uuid.UUID only in lower case
    if text[:9].lower() == "urn:uuid:":
        text = "urn:uuid:" + text[9:]
    assert fast.int == uuid.UUID(text).int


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
        assert getattr(fastuuid, name) == getattr(uuid, name)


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


@given(uuid_ints())
def test_fields_any_sequence(value):
    fields = UUID(int=value).fields
    assert UUID(fields=list(fields)).int == value
    with pytest.raises(ValueError, match="fields is not a 6-tuple"):
        UUID(fields=list(fields)[:5])


def test_weak_references():
    u = UUID(int=1)
    assert weakref.ref(u)() is u


def test_subclass_repr_names_the_subclass():
    class Mine(UUID):
        pass

    assert repr(Mine(int=1)) == "Mine('00000000-0000-0000-0000-000000000001')"
    assert repr(UUID(int=1)) == "UUID('00000000-0000-0000-0000-000000000001')"


def test_unencodable_string_is_badly_formed():
    with pytest.raises(ValueError, match="badly formed hexadecimal UUID string"):
        UUID("\ud800" * 32)
