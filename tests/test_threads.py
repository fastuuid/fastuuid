"""Thread-safety checks. They matter most on free-threaded Python (3.14t, 3.15t), where calls really run in parallel.

On builds with the GIL they still pass, but cannot catch much: the GIL lets only one thread run Python at a time.
"""

import os
import pickle
import sys
import sysconfig
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

import fastuuid

FREE_THREADED = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
THREADS = 8
PER_THREAD = 20_000


@pytest.mark.skipif(not FREE_THREADED, reason="only free-threaded Python can run without the GIL")
def test_import_keeps_gil_disabled():
    # Free-threaded Python turns the GIL back on, with only a RuntimeWarning, when it imports an extension module
    # that has not declared it can run without the GIL. fastuuid declares that; check it stays off.
    # sys._is_gil_enabled exists from 3.13, and every free-threaded build is 3.13 or later.
    assert not getattr(sys, "_is_gil_enabled")()


def _unique_across_threads(make):
    def batch(_):
        return [make() for _ in range(PER_THREAD)]

    with ThreadPoolExecutor(THREADS) as pool:
        made = [u for chunk in pool.map(batch, range(THREADS)) for u in chunk]
    assert len(set(made)) == len(made)


def _uuid1_with_or_without_clock_seq():
    if os.urandom(1)[0] & 1:
        return fastuuid.uuid1(node=1, clock_seq=5)
    return fastuuid.uuid1(node=1)


@pytest.mark.parametrize(
    "make",
    [
        fastuuid.uuid4,
        fastuuid.uuid6,
        fastuuid.uuid7,
        fastuuid.uuid8,
        fastuuid.uuid_v1mc,
        lambda: fastuuid.uuid1(node=1),
        # Node and clock_seq fixed, so only the timestamp can tell these apart
        lambda: fastuuid.uuid1(node=1, clock_seq=5),
        # Every version 1 UUID takes its timestamp from one process-wide sequence, so the two forms cannot collide
        _uuid1_with_or_without_clock_seq,
    ],
)
def test_unique_across_threads(make):
    _unique_across_threads(make)


@pytest.mark.parametrize("make", [fastuuid.uuid7, lambda: fastuuid.uuid7_bulk(100)])
def test_uuid7_increases_within_each_thread(make):
    def run(_):
        values = []
        for _ in range(2_000):
            made = make()
            values.extend(u.int for u in (made if isinstance(made, list) else [made]))
        return values

    with ThreadPoolExecutor(8) as pool:
        per_thread = list(pool.map(run, range(8)))
    for values in per_thread:
        assert values == sorted(values)
        assert len(set(values)) == len(values)
    assert len({value for values in per_thread for value in values}) == sum(map(len, per_thread))


def test_shared_uuid_used_from_many_threads():
    # A UUID shared by threads: reading it, comparing, hashing, pickling and repr from many threads at once, while
    # another tries to change it, gives only the expected results and the immutability TypeError. (A UUID that could
    # change made these raise PanicException on free-threaded Python.)
    shared = fastuuid.UUID(int=12345)
    stdlib = uuid.UUID(int=12345)
    expected_pickle = pickle.dumps(shared)

    def read(_):
        for _ in range(5_000):
            assert shared == stdlib
            assert hash(shared) == hash(stdlib)
            assert repr(shared) == "UUID('00000000-0000-0000-0000-000000003039')"
            assert pickle.dumps(shared) == expected_pickle

    def write(_):
        for _ in range(5_000):
            with pytest.raises(TypeError):
                shared.__setstate__(bytes(16))

    with ThreadPoolExecutor(8) as pool:
        futures = [pool.submit(read, i) for i in range(6)] + [pool.submit(write, i) for i in range(2)]
        for future in futures:
            future.result()
    assert shared.int == 12345


@pytest.mark.skipif(FREE_THREADED, reason="guards against giving up the GIL for each chunk")
def test_bulk_call_not_slowed_by_a_busy_thread():
    # A bulk call that gave up the GIL for each chunk of random bytes waited for it back after each, up to the 5 ms
    # switch interval while another thread was busy: about 18 times slower for a million UUIDs.
    def bulk_seconds():
        start = time.perf_counter()
        fastuuid.uuid4_bulk(200_000)
        return time.perf_counter() - start

    alone = min(bulk_seconds() for _ in range(3))
    stop = threading.Event()

    def spin():
        while not stop.is_set():
            pass

    busy = threading.Thread(target=spin)
    busy.start()
    try:
        contended = min(bulk_seconds() for _ in range(3))
    finally:
        stop.set()
        busy.join()
    assert contended < 4 * alone + 0.05, (alone, contended)
