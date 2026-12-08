import copy
import pickle
import re
import sys
import time
import uuid

import pytest
from hypothesis import given
from hypothesis.strategies import binary, integers, lists, text, tuples

from fastuuid import UUID, uuid1, uuid3, uuid4, uuid5, uuid6, uuid7, uuid8, uuid_v1mc

from .strategies import std_uuids

UUID_REGEX = re.compile("[0-F]{8}-([0-F]{4}-){3}[0-F]{12}", re.I)


def test_uuid_without_arguments():
    with pytest.raises(
        TypeError,
        match="one of the hex, bytes, bytes_le, fields, or int arguments must be given",
    ):
        UUID()


@given(std_uuids())
def test_hex(expected):
    expected = str(expected)

    assert str(UUID(hex=expected)) == expected


@given(text())
def test_hex_bad_string(bad_hex):
    with pytest.raises(ValueError, match="badly formed hexadecimal UUID string"):
        UUID(bad_hex)


@given(binary().filter(lambda x: len(x) != 16))
def test_bad_bytes(bad_bytes):
    with pytest.raises(ValueError, match="bytes is not a 16-char string"):
        UUID(bytes=bad_bytes)


@given(binary().filter(lambda x: len(x) != 16))
def test_bad_bytes_le(bad_bytes):
    with pytest.raises(ValueError, match="bytes_le is not a 16-char string"):
        UUID(bytes_le=bad_bytes)


@given(expected=std_uuids(), bad_version=integers(min_value=9, max_value=20))
def test_bad_version(expected, bad_version):
    with pytest.raises(ValueError, match="illegal version number"):
        UUID(str(expected), version=bad_version)


@given(lists(integers(), max_size=10).filter(lambda x: len(x) != 6))
def test_wrong_fields_count(fields):
    fields = tuple(fields)
    with pytest.raises(ValueError, match="fields is not a 6-tuple"):
        UUID(fields=fields)


@given(
    tuples(
        integers(min_value=1 << 32) | integers(max_value=-1),
        integers(min_value=0, max_value=(1 << 16) - 1),
        integers(min_value=0, max_value=(1 << 16) - 1),
        integers(min_value=0, max_value=(1 << 8) - 1),
        integers(min_value=0, max_value=(1 << 8) - 1),
        integers(min_value=0, max_value=(1 << 48) - 1),
    )
)
def test_fields_time_low_out_of_range(fields):
    with pytest.raises(ValueError, match=r"field 1 out of range \(need a 32-bit value\)"):
        UUID(fields=fields)


@given(
    tuples(
        integers(min_value=0, max_value=(1 << 32) - 1),
        integers(min_value=1 << 16) | integers(max_value=-1),
        integers(min_value=0, max_value=(1 << 16) - 1),
        integers(min_value=0, max_value=(1 << 8) - 1),
        integers(min_value=0, max_value=(1 << 8) - 1),
        integers(min_value=0, max_value=(1 << 48) - 1),
    )
)
def test_fields_time_mid_out_of_range(fields):
    with pytest.raises(ValueError, match=r"field 2 out of range \(need a 16-bit value\)"):
        UUID(fields=fields)


@given(
    tuples(
        integers(min_value=0, max_value=(1 << 32) - 1),
        integers(min_value=0, max_value=(1 << 16) - 1),
        integers(min_value=1 << 16) | integers(max_value=-1),
        integers(min_value=0, max_value=(1 << 8) - 1),
        integers(min_value=0, max_value=(1 << 8) - 1),
        integers(min_value=0, max_value=(1 << 48) - 1),
    )
)
def test_fields_time_high_version_out_of_range(fields):
    with pytest.raises(ValueError, match=r"field 3 out of range \(need a 16-bit value\)"):
        UUID(fields=fields)


@given(
    tuples(
        integers(min_value=0, max_value=(1 << 32) - 1),
        integers(min_value=0, max_value=(1 << 16) - 1),
        integers(min_value=0, max_value=(1 << 16) - 1),
        integers(min_value=1 << 8) | integers(max_value=-1),
        integers(min_value=0, max_value=(1 << 8) - 1),
        integers(min_value=0, max_value=(1 << 48) - 1),
    )
)
def test_fields_clock_seq_hi_variant_out_of_range(fields):
    with pytest.raises(ValueError, match=r"field 4 out of range \(need a 8-bit value\)"):
        UUID(fields=fields)


@given(
    tuples(
        integers(min_value=0, max_value=(1 << 32) - 1),
        integers(min_value=0, max_value=(1 << 16) - 1),
        integers(min_value=0, max_value=(1 << 16) - 1),
        integers(min_value=0, max_value=(1 << 8) - 1),
        integers(min_value=1 << 8) | integers(max_value=-1),
        integers(min_value=0, max_value=(1 << 48) - 1),
    )
)
def test_fields_clock_seq_low_out_of_range(fields):
    with pytest.raises(ValueError, match=r"field 5 out of range \(need a 8-bit value\)"):
        UUID(fields=fields)


@given(
    tuples(
        integers(min_value=0, max_value=(1 << 32) - 1),
        integers(min_value=0, max_value=(1 << 16) - 1),
        integers(min_value=0, max_value=(1 << 16) - 1),
        integers(min_value=0, max_value=(1 << 8) - 1),
        integers(min_value=0, max_value=(1 << 8) - 1),
        integers(min_value=1 << 48) | integers(max_value=-1),
    )
)
def test_fields_node_out_of_range(fields):
    with pytest.raises(ValueError, match=r"field 6 out of range \(need a 48-bit value\)"):
        UUID(fields=fields)


@given(std_uuids())
def test_int(expected):
    actual = UUID(int=expected.int)
    assert str(actual) == str(expected)
    assert int(actual) == int(expected)


@given(std_uuids())
def test_bytes(expected):
    assert str(UUID(bytes=expected.bytes)) == str(expected)


@given(std_uuids())
def test_bytes_le(expected):
    assert str(UUID(bytes_le=expected.bytes_le)) == str(expected)


def test_equality():
    expected = uuid4()
    actual = UUID(str(expected))
    other = uuid4()

    assert expected == actual
    assert expected != other


@pytest.mark.parametrize(
    ("node", "clock_seq"),
    [
        (123, 456),
        (123, None),
        (None, 456),
        (None, None),
    ],
)
def test_uuid1_equality(node, clock_seq):
    expected = uuid1(node=node, clock_seq=clock_seq)
    actual = UUID(str(expected))
    other = uuid1(node=node, clock_seq=clock_seq)

    assert expected == actual
    assert expected.node == other.node
    assert expected != other


def test_uuid1mc_equality():
    expected = uuid_v1mc()
    actual = UUID(str(expected))
    other = uuid_v1mc()

    assert expected == actual
    # Node ID is randomized
    assert expected.node != other.node
    assert expected != other


def test_comparision():
    a = UUID(int=10)
    b = UUID(int=20)
    c = UUID(int=20)

    assert a < b
    assert b > a
    assert a <= b
    assert b >= a
    assert c <= c
    assert c >= c


@given(std_uuids())
def test_fields(expected):
    assert str(UUID(fields=expected.fields)) == str(expected)


@given(std_uuids())
def test_int_property(u):
    expected = u.int
    actual = UUID(str(u)).int

    assert expected == actual


@given(std_uuids())
def test_bytes_property(u):
    expected = u.bytes
    actual = UUID(str(u)).bytes

    assert expected == actual


@given(std_uuids())
def test_hex_property(u):
    expected = u.hex
    actual = UUID(str(u)).hex

    assert expected == actual


@given(std_uuids())
def test_urn_property(u):
    expected = u.urn
    actual = UUID(str(u)).urn

    assert expected == actual


@given(std_uuids())
def test_variant_property(u):
    expected = u.variant
    actual = UUID(str(u)).variant

    assert expected == actual


@given(std_uuids())
def test_version_property(u):
    expected = u.version
    actual = UUID(str(u)).version

    assert expected == actual


@given(std_uuids())
def test_bytes_le_property(u):
    expected = u.bytes_le
    actual = UUID(str(u)).bytes_le

    assert expected == actual


@given(std_uuids())
def test_fields_property(u):
    expected = u.fields
    actual = UUID(str(u)).fields

    assert expected == actual


@given(std_uuids())
def test_time_low_property(u):
    expected = u.time_low
    actual = UUID(str(u)).time_low

    assert expected == actual


@given(std_uuids())
def test_time_mid_property(u):
    expected = u.time_mid
    actual = UUID(str(u)).time_mid

    assert expected == actual


@given(std_uuids())
def test_time_hi_version_property(u):
    expected = u.time_hi_version
    actual = UUID(str(u)).time_hi_version

    assert expected == actual


@given(std_uuids())
def test_clock_seq_hi_variant_property(u):
    expected = u.clock_seq_hi_variant
    actual = UUID(str(u)).clock_seq_hi_variant

    assert expected == actual


@given(std_uuids())
def test_clock_seq_low_property(u):
    expected = u.clock_seq_low
    actual = UUID(str(u)).clock_seq_low

    assert expected == actual


@given(std_uuids())
def test_time_property(u):
    if u.version in {6, 7} and sys.version_info < (3, 14):
        return  # Python < 3.14 returns the wrong time for UUIDv6 and v7
    expected = u.time
    actual = UUID(str(u)).time

    assert expected == actual


@given(std_uuids())
def test_node_property(u):
    expected = u.node
    actual = UUID(str(u)).node

    assert expected == actual


@pytest.mark.parametrize(
    ("node", "clock_seq"),
    [
        (123, 456),
        (123, None),
        (None, 456),
        (None, None),
    ],
)
def test_uuid1(node, clock_seq):
    expected = uuid1(node=node, clock_seq=clock_seq)
    assert expected.version == 1
    assert expected.variant == "specified in RFC 4122"
    assert UUID_REGEX.match(str(expected))
    assert str(expected) == str(uuid.UUID(str(expected)))


def test_uuid1mc():
    expected = uuid_v1mc()
    assert expected.version == 1
    assert expected.variant == "specified in RFC 4122"
    assert UUID_REGEX.match(str(expected))
    assert str(expected) == str(uuid.UUID(str(expected)))


def test_uuid3():
    expected = uuid3(uuid4(), b"foo")
    assert expected.version == 3
    assert expected.variant == "specified in RFC 4122"
    assert UUID_REGEX.match(str(expected))
    assert str(expected) == str(uuid.UUID(str(expected)))


def test_uuid4():
    expected = uuid4()
    assert expected.version == 4
    assert expected.variant == "specified in RFC 4122"
    assert UUID_REGEX.match(str(expected))
    assert str(expected) == str(uuid.UUID(str(expected)))


def test_uuid5():
    expected = uuid5(uuid4(), b"foo")
    assert expected.version == 5
    assert expected.variant == "specified in RFC 4122"
    assert UUID_REGEX.match(str(expected))
    assert str(expected) == str(uuid.UUID(str(expected)))


def test_uuid7():
    expected = uuid7()
    assert expected.version == 7
    assert expected.variant == "specified in RFC 4122"
    assert UUID_REGEX.match(str(expected))
    assert str(expected) == str(uuid.UUID(str(expected)))


@given(std_uuids())
def test_pickle_unpickle(slow_uuid):
    fast_uuid = UUID(int=slow_uuid.int)
    pickled = pickle.dumps(fast_uuid)
    unpickled = pickle.loads(pickled)
    assert str(fast_uuid) == str(unpickled)
    assert str(slow_uuid) == str(unpickled)
    assert fast_uuid == unpickled
    assert fast_uuid is not unpickled


@given(std_uuids())
def test_copying(slow_uuid):
    fast_uuid = UUID(int=slow_uuid.int)

    other = copy.copy(fast_uuid)
    assert other == fast_uuid
    assert other is not fast_uuid

    other_deep = copy.deepcopy(fast_uuid)
    assert other_deep == fast_uuid
    assert other_deep is not fast_uuid


def test_uuid1_default_node_is_getnode():
    # Without a node, uuid1() uses this machine's node, as uuid.uuid1() does
    assert uuid1().node == uuid.getnode()
    assert uuid1().node == uuid1().node


# uuid.UUID accepts versions 6 to 8 (RFC 9562) from Python 3.14; fastuuid accepts them on every Python
STDLIB_MAX_VERSION = 8 if sys.version_info >= (3, 14) else 5


@given(slow_uuid=std_uuids(), version=integers(min_value=1, max_value=STDLIB_MAX_VERSION))
def test_version_argument_matches_stdlib(slow_uuid, version):
    # version= overwrites the version bits and sets the RFC 4122 variant, whichever form the value is given in
    expected = uuid.UUID(int=slow_uuid.int, version=version)
    for kwargs in (
        {"hex": slow_uuid.hex},
        {"bytes": slow_uuid.bytes},
        {"bytes_le": slow_uuid.bytes_le},
        {"fields": slow_uuid.fields},
        {"int": slow_uuid.int},
    ):
        fast_uuid = UUID(**kwargs, version=version)
        assert str(fast_uuid) == str(expected), kwargs
        assert fast_uuid.version == expected.version
        assert fast_uuid.variant == expected.variant


@given(slow_uuid=std_uuids(), version=integers(min_value=6, max_value=8))
def test_rfc_9562_versions(slow_uuid, version):
    fast_uuid = UUID(int=slow_uuid.int, version=version)
    assert fast_uuid.version == version
    assert fast_uuid.variant == "specified in RFC 4122"


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"version": 9}, TypeError),  # no value given: reported before the version
        ({"int": 0, "version": 0}, ValueError),
        ({"int": 0, "version": 9}, ValueError),
        ({"int": 0, "version": -1}, ValueError),
        ({"int": 0, "version": 300}, ValueError),
    ],
)
def test_version_errors_match_stdlib(kwargs, error):
    with pytest.raises(error):
        uuid.UUID(**kwargs)
    with pytest.raises(error):
        UUID(**kwargs)


def _v6_timestamp(u):
    # Version 6 stores version 1's 60-bit timestamp with the 48 most significant bits first
    return ((u.int >> 80) << 12) | ((u.int >> 64) & 0xFFF)


def test_uuid6():
    before = time.time_ns() // 100 + 0x01B21DD213814000
    made = [uuid6() for _ in range(1000)]
    after = time.time_ns() // 100 + 0x01B21DD213814000
    assert all(u.version == 6 and u.variant == "specified in RFC 4122" for u in made)
    assert all(u.node == uuid.getnode() for u in made)
    timestamps = [_v6_timestamp(u) for u in made]
    assert timestamps == sorted(set(timestamps))  # strictly increasing: never repeats
    # A second's slack: time.time_ns() is coarse on some systems (Windows before Python 3.13)
    assert before - 10**7 <= timestamps[0] and timestamps[-1] <= after + 10**7 + len(made)
    assert made == sorted(made)  # sorts by creation time, the point of version 6


@pytest.mark.skipif(sys.version_info < (3, 14), reason="uuid.UUID decodes version 6 timestamps from Python 3.14")
def test_uuid6_time_matches_stdlib():
    u = uuid6()
    assert uuid.UUID(str(u)).time == _v6_timestamp(u)


@given(a=integers(-(2**70), 2**70), b=integers(-(2**20), 2**20), c=integers(-(2**70), 2**70))
def test_uuid8_matches_stdlib(a, b, c):
    # uuid.uuid8()'s layout (Python 3.14+): each block masked to its width, then version 8 and the RFC 4122 variant
    blocks = (a & 0xFFFF_FFFF_FFFF) << 80 | (b & 0xFFF) << 64 | (c & 0x3FFF_FFFF_FFFF_FFFF)
    fast = uuid8(a, b, c)
    assert fast.int == blocks | 8 << 76 | 0b10 << 62
    assert fast.version == 8
    assert fast.variant == "specified in RFC 4122"
    if sys.version_info >= (3, 14):
        assert str(fast) == str(uuid.uuid8(a, b, c))


def test_uuid8_random_blocks():
    made = {uuid8() for _ in range(1000)}
    assert len(made) == 1000
    assert all(u.version == 8 for u in made)


# The generators against the standard library. Name-based versions are deterministic, so must match exactly;
# time-based and random ones are compared field by field, decoded by uuid.UUID.

GREGORIAN_OFFSET = 0x01B21DD213814000  # 100ns ticks from 15 October 1582 to the Unix epoch


def _gregorian_now():
    return time.time_ns() // 100 + GREGORIAN_OFFSET


@given(namespace=std_uuids(), name=text())
def test_uuid3_uuid5_match_stdlib(namespace, name):
    fast_namespace = UUID(str(namespace))
    assert str(uuid3(fast_namespace, name.encode())) == str(uuid.uuid3(namespace, name))
    assert str(uuid5(fast_namespace, name.encode())) == str(uuid.uuid5(namespace, name))


def test_rfc_9562_name_based_vectors():
    # RFC 9562 appendix A.2 and A.4: namespace DNS, name "www.example.com"
    dns = UUID(str(uuid.NAMESPACE_DNS))
    assert str(uuid3(dns, b"www.example.com")) == "5df41881-3aed-3515-88a7-2f4a814cf09e"
    assert str(uuid5(dns, b"www.example.com")) == "2ed6657d-e927-568b-95e1-2665a8aea6a2"


# A second's slack either side: time.time_ns() is coarse on some systems (Windows before Python 3.13)
SLACK_TICKS = 10**7


@pytest.mark.parametrize("make", [lambda: uuid1(node=0x1234_5678_9ABC, clock_seq=0x2ABC), uuid1, uuid_v1mc])
def test_v1_fields_decoded_by_stdlib(make):
    before = _gregorian_now()
    made = [make() for _ in range(1000)]
    after = _gregorian_now()
    decoded = [uuid.UUID(str(u)) for u in made]
    assert all(d.version == 1 and d.variant == uuid.RFC_4122 for d in decoded)
    times = [d.time for d in decoded]
    assert times == sorted(set(times))  # strictly increasing, as uuid.uuid1() makes them
    assert before - SLACK_TICKS <= times[0] and times[-1] <= after + SLACK_TICKS + len(made)


def test_uuid1_given_fields_decoded_by_stdlib():
    decoded = uuid.UUID(str(uuid1(node=0x1234_5678_9ABC, clock_seq=0x2ABC)))
    assert decoded.node == 0x1234_5678_9ABC
    assert decoded.clock_seq == 0x2ABC


def test_uuid_v1mc_node_is_multicast():
    # RFC 9562 section 6.10: a random node has the multicast bit (least significant bit of the first octet) set
    assert all(uuid.UUID(str(uuid_v1mc())).node >> 40 & 1 for _ in range(1000))


def test_uuid7_fields_decoded_by_stdlib():
    before = time.time_ns() // 10**6
    made = [uuid7() for _ in range(1000)]
    after = time.time_ns() // 10**6
    decoded = [uuid.UUID(str(u)) for u in made]
    assert all(d.version == 7 and d.variant == uuid.RFC_4122 for d in decoded)
    millis = [d.int >> 80 for d in decoded]  # unix_ts_ms, the first 48 bits
    assert before - 1000 <= millis[0] and millis[-1] <= after + 1000
    assert [d.int for d in decoded] == sorted({d.int for d in decoded})  # unique and in creation order


@pytest.mark.skipif(sys.version_info < (3, 14), reason="uuid.uuid7() is new in Python 3.14")
def test_uuid7_sorts_with_stdlib():
    # Made in turn by each, a millisecond apart, the two sort together by creation time
    made = []
    for _ in range(5):
        made.append(uuid7().int)
        time.sleep(0.002)
        made.append(getattr(uuid, "uuid7")().int)  # getattr: ty checks against Python 3.11
        time.sleep(0.002)
    assert made == sorted(made)


# Pickles made by fastuuid 0.14.0 (protocols 2 to 5; it could not pickle with 0 or 1) of
# UUID("12345678-1234-5678-1234-567812345678"). Later versions pickle differently and must still load these.
PICKLES_FROM_0_14 = [
    "80026366617374757569640a555549440a7100284e4e4e4e4b004e747101817102635f636f646563730a656e636f64650a71035810000000"
    "12345678123456781234567812345678710458060000006c6174696e317105867106527107622e",
    "80036366617374757569640a555549440a7100284e4e4e4e4b004e7471018171024310123456781234567812345678123456787103622e",
    "80049535000000000000008c086661737475756964948c0455554944949394284e4e4e4e4b004e74948194431012345678123456781234"
    "5678123456789462" + "2e",
    "80059535000000000000008c086661737475756964948c0455554944949394284e4e4e4e4b004e74948194431012345678123456781234"
    "5678123456789462" + "2e",
]


@pytest.mark.parametrize("hex_pickle", PICKLES_FROM_0_14)
def test_loads_pickles_from_earlier_versions(hex_pickle):
    loaded = pickle.loads(bytes.fromhex(hex_pickle))
    assert isinstance(loaded, UUID)
    assert loaded == UUID("12345678-1234-5678-1234-567812345678")
