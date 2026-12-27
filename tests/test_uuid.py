import pickle
import re
import subprocess
import sys
import time
import uuid

import pytest
from hypothesis import given
from hypothesis.strategies import binary, integers, lists, text, tuples

from fastuuid import UUID, uuid1, uuid3, uuid4, uuid5, uuid6, uuid7, uuid7_as_strings_bulk, uuid7_bulk, uuid8, uuid_v1mc

from .strategies import std_uuids

# Round trips through every form, equality, ordering, copying and pickling are in test_properties.py, against
# uuid.UUID. These are examples and checks of the generators.


def test_uuid_without_arguments():
    with pytest.raises(
        TypeError,
        match="one of the hex, bytes, bytes_le, fields, or int arguments must be given",
    ):
        UUID()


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


@given(lists(integers(), max_size=10).filter(lambda x: len(x) != 6))
def test_wrong_fields_count(fields):
    fields = tuple(fields)
    with pytest.raises(ValueError, match="fields is not a 6-tuple"):
        UUID(fields=fields)


FIELD_BITS = (32, 16, 16, 8, 8, 48)


def _fields_with_one_out_of_range(index):
    def field(position, bits):
        if position == index:
            return integers(min_value=1 << bits) | integers(max_value=-1)
        return integers(min_value=0, max_value=(1 << bits) - 1)

    return tuples(*(field(position, bits) for position, bits in enumerate(FIELD_BITS)))


@pytest.mark.parametrize("index", range(6))
def test_field_out_of_range(index):
    @given(_fields_with_one_out_of_range(index))
    def check(fields):
        # The uuid module's message, word for word
        with pytest.raises(ValueError) as expected:
            uuid.UUID(fields=fields)
        with pytest.raises(ValueError, match=f"^{re.escape(str(expected.value))}$"):
            UUID(fields=fields)

    check()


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


PROPERTIES = [
    "int",
    "bytes",
    "bytes_le",
    "hex",
    "urn",
    "fields",
    "time_low",
    "time_mid",
    "time_hi_version",
    "clock_seq_hi_variant",
    "clock_seq_low",
    "clock_seq",
    "node",
    "time",
    "variant",
    "version",
]


@pytest.mark.parametrize("name", PROPERTIES)
def test_properties_match_stdlib(name):
    @given(std_uuids())
    def check(u):
        if name == "time" and u.version in {6, 7} and sys.version_info < (3, 14):
            return  # uuid.UUID reads the time of versions 6 and 7 from Python 3.14
        assert getattr(UUID(str(u)), name) == getattr(u, name)

    check()


@pytest.mark.parametrize(
    ("make", "version"),
    [
        (lambda: uuid1(node=123, clock_seq=456), 1),
        (uuid1, 1),
        (uuid_v1mc, 1),
        (lambda: uuid3(uuid4(), b"foo"), 3),
        (uuid4, 4),
        (lambda: uuid5(uuid4(), b"foo"), 5),
        (uuid6, 6),
        (uuid7, 7),
        (uuid8, 8),
    ],
)
def test_generators_make_their_version(make, version):
    made = make()
    assert made.version == version
    assert made.variant is uuid.RFC_4122
    assert str(made) == str(uuid.UUID(str(made)))


@given(std_uuids())
def test_pickles_are_new_objects(slow_uuid):
    fast_uuid = UUID(int=slow_uuid.int)
    unpickled = pickle.loads(pickle.dumps(fast_uuid))
    assert unpickled == fast_uuid
    assert unpickled is not fast_uuid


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


UUID8_BLOCKS = {"a": (0xFFFF_FFFF_FFFF, 80), "b": (0xFFF, 64), "c": (0x3FFF_FFFF_FFFF_FFFF, 0)}


@pytest.mark.parametrize("given", ["a", "b", "c", "ab", "ac", "bc"])
def test_uuid8_blocks_left_out_are_random(given):
    # A block left out gets random bits, even when other blocks are given
    made = [uuid8(**{name: 0 for name in given}) for _ in range(100)]
    assert all(u.version == 8 and u.variant == uuid.RFC_4122 for u in made)
    for name, (mask, shift) in UUID8_BLOCKS.items():
        values = {u.int >> shift & mask for u in made}
        if name in given:
            assert values == {0}, name
        else:
            assert len(values) > 1, name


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


@pytest.mark.parametrize("make", [uuid7_bulk, uuid7_as_strings_bulk])
def test_uuid7_bulk_timestamps_are_the_time_of_the_call(make):
    # The bulk functions read the clock once every 64 UUIDs, which must still give the time of the call
    before = time.time_ns() // 10**6
    made = [UUID(str(u)) for u in make(10_000)]
    after = time.time_ns() // 10**6
    millis = [u.int >> 80 for u in made]
    # A second's slack: time.time_ns() is coarse on some systems (Windows before Python 3.13)
    assert before - 1000 <= millis[0] and millis[-1] <= after + 1000
    assert [u.int for u in made] == sorted({u.int for u in made})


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


def test_bulk_list_never_shows_an_empty_slot():
    # The list a bulk function fills is reachable through gc.get_objects() before it is returned, and other threads
    # run while it is filled. Reading a slot not yet filled must give a value (None), not crash the process, so this
    # runs in a separate process.
    script = """
import gc, threading, fastuuid
N = 1_000_003
seen = []
done = threading.Event()
def scan():
    while not done.is_set():
        for o in gc.get_objects():
            if type(o) is list and len(o) == N:
                seen.extend(type(item).__name__ for item in o[::1000])
fill = threading.Thread(target=scan)
fill.start()
for _ in range(10):
    fastuuid.uuid4_bulk(N)
    fastuuid.uuid7_as_strings_bulk(N)
done.set()
fill.join()
assert set(seen) <= {"NoneType", "UUID", "str"}, set(seen)
"""
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr
