"""What the README and CHANGELOG promise that is not a property of every value: argument types and the order of errors,
name-based UUIDs from unusual arguments, and behaviour that takes its own process, a signal or a fake clock to see."""

import copy
import gc
import operator
import os
import pickle
import random
import shutil
import signal
import subprocess
import sys
import textwrap
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast
from unittest.mock import MagicMock, Mock

import pytest

import fastuuid
from fastuuid import UUID


def _run(script):
    # In a new process, for what is looked up once per process, or must not touch this one
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr


class Index:
    def __init__(self, value):
        self.value = value

    def __index__(self):
        return self.value


# Arguments


def test_index_objects_are_accepted():
    assert UUID(int=cast(Any, Index(5))).int == 5
    assert UUID(int=1, version=cast(Any, Index(4))).version == 4
    assert UUID(fields=cast(Any, [Index(1)] * 6)).fields == (1, 1, 1, 1, 1, 1)
    assert fastuuid.uuid1(node=cast(Any, Index(5))).node == 5


@pytest.mark.parametrize(
    "kwargs",
    [{"hex": 123}, {"hex": b"0" * 32}, {"bytes": bytearray(16)}, {"bytes_le": bytearray(16)}],
    ids=repr,
)
def test_wrong_types_are_type_errors(kwargs):
    with pytest.raises(TypeError):
        cast(Any, UUID)(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"hex": "bad"},
        {"bytes": b"short"},
        {"bytes_le": b"short"},
        {"fields": (1, 2)},
        {"fields": (-1, 0, 0, 0, 0, 0)},
        {"int": -1},
    ],
    ids=repr,
)
def test_bad_value_is_reported_before_bad_version(kwargs):
    with pytest.raises(ValueError) as expected:
        uuid.UUID(**kwargs, version=9)
    with pytest.raises(ValueError) as raised:
        UUID(**kwargs, version=9)
    assert str(raised.value) == str(expected.value)


def test_bad_version_is_reported_before_bad_is_safe():
    with pytest.raises(ValueError, match="illegal version number"):
        UUID(int=1, version=9, is_safe=cast(Any, 5))


class Raising:
    """An argument that raises the given error however it is read."""

    def __init__(self, error):
        self.error = error

    def __and__(self, mask):
        raise self.error

    def __index__(self):
        raise self.error


def test_uuid6_checks_clock_seq_before_node_as_stdlib():
    # Both bad: the clock_seq's error wins. (uuid1()'s order is in test_properties.py.)
    makes = [fastuuid.uuid6]
    if sys.version_info >= (3, 14):
        makes.append(getattr(uuid, "uuid6"))  # getattr: ty checks against Python 3.11
    for make in makes:
        with pytest.raises(KeyError):
            cast(Any, make)(node=Raising(IndexError()), clock_seq=Raising(KeyError()))


@pytest.mark.parametrize(
    "text",
    [
        "urn:12345678123456781234567812345678",
        "uuid:12345678123456781234567812345678",
        "1234567812345678urn:1234567812345678",
        "urn:uuid:{12345678123456781234567812345678}",
        "{urn:uuid:12345678123456781234567812345678}",
        "}12345678123456781234567812345678{",
        "{12345678123456781234567812345678",
        "{{12345678123456781234567812345678}}",
        "0x345678123456781234567812345678",
        "urn:uui€12345678-1234-5678-1234-567812345678",  # a multi-byte character across the prefix's ninth byte
    ],
)
def test_strings_refused(text):
    # Examples of what test_properties.py's exact rule refuses, so that each is tried on every run
    with pytest.raises(ValueError, match="^badly formed hexadecimal UUID string$"):
        UUID(text)


@pytest.mark.parametrize("prefix", ["URN:UUID:", "Urn:Uuid:", "urn:UUID:", "URN:uuid:"])
@pytest.mark.parametrize("body", ["1234567812345678123456781234567f", "12345678-1234-5678-1234-56781234567f"])
def test_urn_prefix_in_any_case(prefix, body):
    assert UUID(prefix + body).hex == "1234567812345678123456781234567f"


def test_only_the_exact_old_pickle_call_can_be_completed():
    # 0.14's pickles pass the int 0 itself, not another value equal to it
    for zero in (False, Index(0)):
        made = cast(Any, UUID)(None, None, None, None, zero, None)
        with pytest.raises(TypeError, match="UUID objects are immutable"):
            made.__setstate__(b"\x01" * 16)


@pytest.mark.parametrize("version", [6, 7])
@pytest.mark.parametrize("variant", [0b000, 0b110, 0b111], ids=["ncs", "microsoft", "future"])
def test_time_of_version_6_and_7_bits_with_another_variant_reads_as_version_1(version, variant):
    # The version bits mean something in the RFC variant only. uuid.UUID agrees on every Python.
    value = 0x123456789ABC_0DEF_0123456789ABCDEF & ~(0xF << 76 | 0b111 << 61) | version << 76 | variant << 61
    assert UUID(int=value).version is None
    assert UUID(int=value).time == uuid.UUID(int=value).time


# Name-based UUIDs

NAME_BASED = ["uuid3", "uuid5"]


@pytest.mark.parametrize("make", NAME_BASED)
def test_name_that_is_not_utf8_encodable_raises_as_stdlib(make):
    for module in (uuid, fastuuid):
        with pytest.raises(UnicodeEncodeError):
            getattr(module, make)(module.NAMESPACE_DNS, "\ud800")


@pytest.mark.parametrize("make", NAME_BASED)
def test_name_buffer_is_released(make):
    name = bytearray(b"name")
    getattr(fastuuid, make)(fastuuid.NAMESPACE_DNS, name)
    name.append(0)  # BufferError while an export is still held


@pytest.mark.parametrize("make", NAME_BASED)
def test_released_memoryview_name_is_a_type_error_as_stdlib(make):
    name = memoryview(b"name")
    name.release()
    if sys.version_info >= (3, 12):  # 3.11's uuid takes only str names
        with pytest.raises(TypeError):
            getattr(uuid, make)(uuid.NAMESPACE_DNS, name)
    with pytest.raises(TypeError):
        getattr(fastuuid, make)(fastuuid.NAMESPACE_DNS, name)


@pytest.mark.parametrize("base", [uuid.UUID, UUID], ids=["uuid", "fastuuid"])
@pytest.mark.parametrize("make", NAME_BASED)
def test_namespace_subclass_bytes_as_stdlib(make, base):
    # A subclass's own bytes are what is hashed, as the uuid module reads namespace.bytes
    class Overrides(cast(Any, base)):  # Any: one class body for both bases
        @property
        def bytes(self):
            return uuid.NAMESPACE_URL.bytes

    class Plain(cast(Any, base)):
        pass

    for namespace in (Overrides(int=1), Plain(int=1)):
        expected = getattr(uuid, make)(cast(Any, namespace), "name")
        assert getattr(fastuuid, make)(namespace, "name") == expected


@pytest.mark.parametrize("make", NAME_BASED)
def test_namespace_bytes_may_be_a_bytearray_as_stdlib(make):
    class Namespace:
        bytes = bytearray(uuid.NAMESPACE_DNS.bytes)

    expected = getattr(uuid, make)(cast(Any, Namespace()), "name")
    assert getattr(fastuuid, make)(cast(Any, Namespace()), "name") == expected


@pytest.mark.parametrize(
    "value",
    [
        b"",
        b"x" * 15,
        b"x" * 17,
        b"x" * 32,
        bytearray(15),
        bytearray(17),
        memoryview(b"x" * 16),
        "x" * 16,
        [0] * 16,
        16,
        None,
    ],
    ids=repr,
)
def test_namespace_bytes_must_be_16_of_bytes_or_bytearray(value):
    class Namespace:
        bytes = value

    with pytest.raises(TypeError, match="namespace must be a UUID"):
        fastuuid.uuid5(cast(Any, Namespace()), "x")


def test_errors_from_the_namespace_bytes_property_pass_through():
    error = KeyError("mine")

    class Namespace:
        @property
        def bytes(self):
            raise error

    with pytest.raises(KeyError) as raised:
        fastuuid.uuid5(cast(Any, Namespace()), "x")
    assert raised.value is error

    class Missing:
        @property
        def bytes(self):
            raise AttributeError("mine")

    # An AttributeError means there are no bytes: not a namespace
    with pytest.raises(TypeError, match="namespace must be a UUID"):
        fastuuid.uuid5(cast(Any, Missing()), "x")


# Comparisons with what claims to be a uuid.UUID

COMPARISONS = [operator.eq, operator.ne, operator.lt, operator.le, operator.gt, operator.ge]


def _outcome(call):
    # The value, or the type and message of the exception
    try:
        return call()
    except Exception as error:
        return type(error), str(error)


@pytest.mark.parametrize("mock_type", [Mock, MagicMock])
@pytest.mark.parametrize("compare", COMPARISONS)
def test_a_mock_of_a_uuid_compares_as_with_stdlib(compare, mock_type):
    # isinstance(mock, uuid.UUID) holds, but its `int` is no int: == False, != True, no order, in both operand orders
    mock = mock_type(spec=uuid.UUID)
    for swap in (False, True):
        outcomes = []
        for u in (uuid.UUID(int=1), UUID(int=1)):
            pair = (mock, u) if swap else (u, mock)
            outcomes.append(_outcome(lambda: compare(*pair)))
        if compare in (operator.eq, operator.ne):
            assert outcomes == [compare is operator.ne] * 2
        else:
            assert [kind for kind, _ in outcomes] == [TypeError] * 2


def _stdlib_uuid_whose_int_is(get):
    class Claims(uuid.UUID):
        int = property(get)

    return object.__new__(Claims)  # past uuid.UUID's __init__, which sets int


@pytest.mark.parametrize("value", [-1, 2**128], ids=["-1", "2**128"])
def test_stdlib_subclass_whose_int_is_not_128_bits_equals_nothing(value):
    other = _stdlib_uuid_whose_int_is(lambda self: value)
    u = UUID(int=1)
    assert (u == other, other == u, u != other, other != u) == (False, False, True, True)


def test_errors_from_a_stdlib_subclass_int_pass_through():
    def broken(self):
        raise RuntimeError("mine")

    other = _stdlib_uuid_whose_int_is(broken)
    for compare in COMPARISONS:
        for pair in ((UUID(int=1), other), (other, UUID(int=1))):
            with pytest.raises(RuntimeError, match="^mine$"):
                compare(*pair)


def test_uuids_of_both_kinds_still_compare_equal():
    class Sub(uuid.UUID):
        pass

    u = UUID(int=1)
    for other in (UUID(int=1), uuid.UUID(int=1), Sub(int=1)):
        assert u == other and other == u
        assert not u != other and not other != u


# A subclass's own __str__ in `urn` and repr()


def _subclasses_shown_as(text):
    # The same __str__ on a subclass of each kind, both called "Shown"
    for base in (uuid.UUID, UUID):

        class Shown(cast(Any, base)):  # Any: one class body for both bases
            def __str__(self):
                return text

        yield Shown(int=1)


def test_subclass_str_with_a_lone_surrogate_is_kept_as_stdlib():
    std, fast = _subclasses_shown_as("a\ud800")
    assert fast.urn == std.urn == "urn:uuid:a\ud800"
    assert repr(fast) == repr(std)


@pytest.mark.parametrize("method", ["__str__", "__repr__", "__format__", "__radd__"])
def test_str_subclass_from_subclass_str_as_stdlib(method):
    # Which of the str subclass's methods `urn` and repr() call, and so which errors come out, as with uuid.UUID
    def broken(*args):
        raise KeyError(method)

    text = type("Text", (str,), {method: broken})("abc")
    std, fast = _subclasses_shown_as(text)
    for show in (operator.attrgetter("urn"), repr):
        assert _outcome(lambda: show(fast)) == _outcome(lambda: show(std))


# Pickles from fastuuid 0.14 and earlier, whose object waits for __setstate__ to give its value


def test_hashing_ends_the_wait_for_an_old_pickle_value():
    # A set or dict relies on the hash, so from then on the value cannot change
    u = UUID(None, None, None, None, 0, None)
    held = {u}
    with pytest.raises(TypeError, match="^UUID objects are immutable$"):
        u.__setstate__(b"\x01" * 16)
    assert u in held and u.int == 0


# pickle.dumps(([a, b], {a, b, c}, {a: 1, b: 2}, ring), 4), made by fastuuid 0.14.0 on Python 3.12, where a, b and c are
# the UUIDs of 32 ones, twos and threes, and ring = [c]; ring.append(ring)
CONTAINERS_FROM_0_14 = (
    b"\x80\x04\x95\x9c\x00\x00\x00\x00\x00\x00\x00(]\x94(\x8c\x08fastuuid\x94\x8c\x04UUID\x94\x93\x94"
    b"(NNNNK\x00Nt\x94\x81\x94"
    b"C\x10\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x94bh\x03(NNNNK\x00Nt\x94\x81\x94"
    b'C\x10""""""""""""""""\x94be\x8f\x94'
    b"(h\x05h\x08h\x03(NNNNK\x00Nt\x94\x81\x94C\x103333333333333333\x94b\x90"
    b"}\x94(h\x05K\x01h\x08K\x02u]\x94(h\x0ch\x0fet\x94."
)


def test_containers_pickled_by_0_14_load():
    # Each UUID is hashed as it goes into the set or dict, which must be after it has its value
    a, b, c = (UUID(digit * 32) for digit in "123")
    listed, made_set, mapping, ring = pickle.loads(CONTAINERS_FROM_0_14)
    assert listed == [a, b] and made_set == {a, b, c} and mapping == {a: 1, b: 2}
    assert ring[0] == c and ring[1] is ring


# The rest


class Guarded(UUID):
    __slots__ = ("a",)

    def __setattr__(self, name, value):
        raise AssertionError("called")


def test_slots_are_restored_without_the_subclass_setattr():
    u = Guarded(int=1)
    Guarded.__dict__["a"].__set__(u, 7)
    for other in (copy.copy(u), copy.deepcopy(u), pickle.loads(pickle.dumps(u))):
        assert other.a == 7


def test_getstate_is_none_and_getnewargs_is_gone():
    assert UUID(int=1).__getstate__() is None
    assert not hasattr(UUID, "__getnewargs__")


def test_every_function_and_property_has_a_docstring():
    functions = [name for name in fastuuid.__all__ if name.startswith("uuid")]
    assert len(functions) == 12
    for name in [*functions, "UUID"]:
        assert getattr(fastuuid, name).__doc__, name
    properties = """int bytes bytes_le hex urn version variant is_safe fields time_low time_mid time_hi_version
        clock_seq_hi_variant clock_seq_low clock_seq time node"""
    for name in properties.split():
        assert getattr(UUID, name).__doc__, name


def test_random_seed_does_not_make_values_repeatable():
    def draw():
        random.seed(0)
        return (
            fastuuid.uuid8().int,
            [fastuuid.uuid1(node=1).clock_seq for _ in range(4)],
            [fastuuid.uuid6(node=1).clock_seq for _ in range(4)],
        )

    state = random.getstate()
    try:
        first, second = draw(), draw()
    finally:
        random.setstate(state)
    assert all(a != b for a, b in zip(first, second, strict=True))  # by chance once in 2^56 runs


def test_getnode_is_read_once_per_process():
    _run("""
        import uuid, fastuuid
        calls = []
        uuid.getnode = lambda: calls.append(1) or 111
        assert fastuuid.uuid1().node == 111
        uuid.getnode = lambda: calls.append(2) or 222
        assert fastuuid.uuid1().node == fastuuid.uuid6().node == 111
        assert calls == [1], calls
    """)


# Failures of the operating system, faked by a C library loaded ahead of libc (LD_PRELOAD)

NO_EFFECT = 77  # a script's exit status when the library did not replace the function for the process


def _run_with_shim(tmp_path, c_source, script):
    """Run the script with the C functions of c_source in place of libc's.

    The script first checks, without fastuuid, that they are in place, and exits NO_EFFECT if not (a static or setuid
    Python, say, ignores LD_PRELOAD): only then is the test skipped. Whatever fastuuid itself does wrong still fails.
    """
    if sys.platform != "linux" or not shutil.which("cc"):
        pytest.skip("needs Linux, for LD_PRELOAD, and a C compiler")
    source, shim = tmp_path / "shim.c", tmp_path / "shim.so"
    source.write_text("#define _GNU_SOURCE\n#include <unistd.h>\n#include <sys/syscall.h>\n" + c_source)
    compiled = subprocess.run(["cc", "-shared", "-fPIC", "-o", str(shim), str(source)], capture_output=True, text=True)
    if compiled.returncode != 0:
        pytest.skip(f"the C compiler failed: {compiled.stderr}")
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "LD_PRELOAD": str(shim)},
    )
    if result.returncode == NO_EFFECT:
        pytest.skip("LD_PRELOAD did not replace the function")
    assert result.returncode == 0, result.stderr


def test_no_randomness_is_an_os_error(tmp_path):
    # getrandom() fails with EIO once FAIL_RANDOM is set, which is after the import: free-threaded Python reads a
    # random byte then. (A seccomp filter would miss glibc's getrandom in the vDSO.)
    _run_with_shim(
        tmp_path,
        "#include <errno.h>\n#include <stdlib.h>\n"
        "ssize_t getrandom(void *buf, size_t n, unsigned int flags) {\n"
        '  if (getenv("FAIL_RANDOM")) { errno = EIO; return -1; }\n'
        "  return syscall(SYS_getrandom, buf, n, flags);\n}\n",
        f"""
        import ctypes, os, sys
        os.environ["FAIL_RANDOM"] = "1"
        if ctypes.CDLL(None).getrandom(ctypes.create_string_buffer(1), 1, 0) != -1:
            sys.exit({NO_EFFECT})
        del os.environ["FAIL_RANDOM"]
        import fastuuid
        fastuuid.uuid4()
        os.environ["FAIL_RANDOM"] = "1"
        calls = [fastuuid.uuid4, fastuuid.uuid7, fastuuid.uuid8, fastuuid.uuid_v1mc,
                 lambda: fastuuid.uuid1(node=1), lambda: fastuuid.uuid6(node=1),
                 lambda: fastuuid.uuid4_bulk(5), lambda: fastuuid.uuid7_as_strings_bulk(5)]
        for i, call in enumerate(calls):
            try:
                call()
            except OSError as e:
                assert "could not get random bytes" in str(e), e
            else:
                raise AssertionError(f"call {{i}}: no error")
        """,
    )


# 32-bit glibc may read the clock by another function, with another struct
@pytest.mark.skipif(sys.maxsize < 2**32, reason="the library replaces the 64-bit clock_gettime only")
def test_clock_before_1970(tmp_path):
    _run_with_shim(
        tmp_path,
        "#include <time.h>\n"
        "int clock_gettime(clockid_t c, struct timespec *t) {\n"
        "  int r = syscall(SYS_clock_gettime, c, t);\n"
        "  if (c == CLOCK_REALTIME) t->tv_sec = -100000;\n"
        "  return r;\n}\n",
        f"""
        import sys, time
        if time.time() >= 0:
            sys.exit({NO_EFFECT})
        import fastuuid
        base = 0x01B21DD213814000 - 100000 * 10**7
        for make in (fastuuid.uuid1, fastuuid.uuid6, fastuuid.uuid_v1mc):
            a, b = make(), make()
            assert 0 <= a.time - base < 10**7 and b.time > a.time
        made = [fastuuid.uuid7(), fastuuid.uuid7(), *fastuuid.uuid7_bulk(100)]
        assert made == sorted(made) and len(set(made)) == len(made)
        assert all(u.time == 0 for u in made)
        """,
    )


# Long bulk calls, looked at part way through by a signal handler, which runs where the call checks for Ctrl-C

BULK = ["uuid4_bulk", "uuid4_as_strings_bulk", "uuid7_bulk", "uuid7_as_strings_bulk"]
BULK_N = 1_000_003  # tens of milliseconds to make, far longer than the timer below


def _call_with_a_handler_part_way(make, part_way):
    """Call make(BULK_N) with SIGALRM due in a few milliseconds, and run part_way(list) once, from the handler.

    A handler that finds no list ran before the call (a slow runner) or after it, and sets the timer again. One that
    runs only after the call finds the list full, or gone: never part filled.
    """
    seen = []

    def handler(*_):
        for o in gc.get_objects():
            if type(o) is list and len(o) == BULK_N:
                seen.append(o[-1] is None)
                part_way(o)
                return
        signal.setitimer(signal.ITIMER_REAL, 0.005)

    previous = signal.signal(signal.SIGALRM, handler)
    try:
        for _ in range(5):
            signal.setitimer(signal.ITIMER_REAL, 0.005)
            made = make(BULK_N)
            if seen:
                break
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    assert seen == [True], seen
    return made


needs_setitimer = pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="needs setitimer")


@needs_setitimer
@pytest.mark.parametrize("name", BULK)
def test_signals_interrupt_a_bulk_call_part_way(name):
    # As Ctrl-C does: the handler's exception ends the call
    def interrupt(made):
        if made[-1] is None:  # not when it runs only after the call, which _call_with_a_handler_part_way then fails
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _call_with_a_handler_part_way(getattr(fastuuid, name), interrupt)


@needs_setitimer
@pytest.mark.parametrize("name", ["uuid7_bulk", "uuid7_as_strings_bulk"])
def test_bulk_uuid7_reads_the_clock_again_while_it_runs(name):
    # The clock is read again while the batch is made, every 64 UUIDs: after the handler has slept part way through,
    # the UUIDs from at most 64 places on carry the later time. No timing assumption: sleeping longer only helps.
    filled = []

    def pause(made):
        filled.append(next(i for i, u in enumerate(made) if u is None))
        time.sleep(0.05)

    made = _call_with_a_handler_part_way(getattr(fastuuid, name), pause)
    millis = [UUID(str(made[i])).time for i in (0, filled[0] + 64)]
    assert millis[1] - millis[0] >= 40, millis  # 50, less the clock's granularity and any adjustment


def test_uuid7_increases_in_creation_order_across_threads():
    # Whatever any thread had finished making before this call began must sort before this call's UUID. Each thread
    # writes its own slot, so that no lock lines the calls up one after another.
    newest = [0] * 8

    def run(thread):
        for _ in range(20_000):
            before = max(newest)
            made = fastuuid.uuid7().int
            assert made > before
            newest[thread] = made

    with ThreadPoolExecutor(len(newest)) as pool:
        list(pool.map(run, range(len(newest))))
