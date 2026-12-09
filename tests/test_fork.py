"""UUIDs made in a forked child must differ from the parent's: multiprocessing, gunicorn and celery all fork."""

import os
import pickle
import signal
import threading
import time

import pytest

import fastuuid

pytestmark = [
    pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork"),
    # Python warns about forking a process with threads (pytest may have some); harmless for this check
    pytest.mark.filterwarnings("ignore::DeprecationWarning"),
]


# What each function draws at random, which a forked child must not repeat. Whole UUIDs would not do: their
# timestamps alone tell parent and child apart, hiding a repeated random sequence.
RANDOM_PARTS = {
    "uuid4": (fastuuid.uuid4, lambda u: u.int),
    "uuid7": (fastuuid.uuid7, lambda u: u.int & ((1 << 74) - 1)),  # the random bits after the millisecond time
    "uuid_v1mc": (fastuuid.uuid_v1mc, lambda u: u.node),
    "uuid1": (lambda: fastuuid.uuid1(node=1), lambda u: (u.clock_seq_hi_variant & 0x3F) << 8 | u.clock_seq_low),
    "uuid6": (lambda: fastuuid.uuid6(node=1), lambda u: (u.clock_seq_hi_variant & 0x3F) << 8 | u.clock_seq_low),
    "uuid8": (fastuuid.uuid8, lambda u: u.int),
}


@pytest.mark.parametrize("name", RANDOM_PARTS)
def test_child_after_fork_does_not_repeat_parent(name):
    make, random_part = RANDOM_PARTS[name]
    make()  # make sure any per-process state exists before forking
    read_end, write_end = os.pipe()
    pid = os.fork()
    if pid == 0:  # child: send its values to the parent and exit without running pytest's cleanup
        try:
            os.close(read_end)
            with os.fdopen(write_end, "wb") as out:
                pickle.dump([random_part(make()) for _ in range(100)], out)
        finally:
            os._exit(0)
    os.close(write_end)
    parent = [random_part(make()) for _ in range(100)]
    with os.fdopen(read_end, "rb") as child_output:
        child = pickle.load(child_output)
    os.waitpid(pid, 0)
    if name in ("uuid1", "uuid6"):
        # A 14-bit clock sequence repeats by chance within 100 draws, so check the sequence as a whole
        assert parent != child
    else:
        assert set(parent).isdisjoint(child)


@pytest.mark.parametrize(
    "make",
    [fastuuid.uuid7, fastuuid.uuid4, fastuuid.uuid1, fastuuid.uuid6, lambda: fastuuid.uuid7_bulk(10)],
    ids=["uuid7", "uuid4", "uuid1", "uuid6", "uuid7_bulk"],
)
def test_fork_while_other_threads_make_uuids(make):
    # Other threads make UUIDs in bulk while this one forks. Anything they hold locked at that moment stays locked in
    # the child, so a lock on the way to making a UUID would hang the child.
    make()  # anything looked up once (the machine's node) is looked up before forking
    stop = threading.Event()

    def churn():
        # Batches of two chunks of random bytes. Free-threaded Python fetches each chunk with the thread detached, so
        # this thread can fork mid-call; with the GIL, a call holds it throughout, and small batches let this thread
        # take it to fork without waiting long.
        while not stop.is_set():
            fastuuid.uuid7_bulk(2_000)
            fastuuid.uuid4_bulk(2_000)

    churners = [threading.Thread(target=churn) for _ in range(4)]
    for thread in churners:
        thread.start()
    try:
        for _ in range(50):
            pid = os.fork()
            if pid == 0:
                code = 1
                try:
                    make()
                    code = 0
                finally:
                    os._exit(code)
            deadline = time.monotonic() + 10
            while True:
                done, status = os.waitpid(pid, os.WNOHANG)
                if done:
                    assert os.waitstatus_to_exitcode(status) == 0
                    break
                if time.monotonic() > deadline:
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
                    pytest.fail("the forked child hung making a UUID")
                time.sleep(0.005)
    finally:
        stop.set()
        for thread in churners:
            thread.join()
