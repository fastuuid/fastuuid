"""Thread-safety checks. They matter most on free-threaded Python (3.14t, 3.15t), where calls really run in parallel.

On builds with the GIL they still pass, but cannot catch much: the GIL lets only one thread run Python at a time.
"""

import os
import sys
import sysconfig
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


def test_uuid1_with_clock_seq_unique_across_threads():
    # Node and clock_seq are fixed, so only the timestamp can tell these apart.
    _unique_across_threads(lambda: fastuuid.uuid1(node=1, clock_seq=5))


def test_uuid1_with_and_without_clock_seq_unique_across_threads():
    # Every version 1 UUID takes its timestamp from one process-wide sequence, so mixing the two forms cannot collide
    def either():
        if os.urandom(1)[0] & 1:
            return fastuuid.uuid1(node=1, clock_seq=5)
        return fastuuid.uuid1(node=1)

    _unique_across_threads(either)


def test_uuid1_unique_across_threads():
    _unique_across_threads(lambda: fastuuid.uuid1(node=1))


@pytest.mark.parametrize("make", [fastuuid.uuid4, fastuuid.uuid6, fastuuid.uuid7, fastuuid.uuid8, fastuuid.uuid_v1mc])
def test_unique_across_threads(make):
    _unique_across_threads(make)
