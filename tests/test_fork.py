"""UUIDs made in a forked child must differ from the parent's: multiprocessing, gunicorn and celery all fork."""

import os
import pickle
import signal
import subprocess
import sys
import sysconfig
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


# For a fresh process, as each place is used for the first time only once in one
FORK_DURING_FIRST_USE = """
import functools, operator, os, signal, sys, threading, time, uuid, warnings
import fastuuid

warnings.simplefilter("ignore", DeprecationWarning)


class Sub(fastuuid.UUID):
    pass


class HasBytes:
    bytes = bytes(16)


case, p = sys.argv[1], functools.partial
# Made from hex: making one from an int would be a first use too
u = fastuuid.UUID("5" * 32)
# C callables, so that no bytecode, where the interpreter may hand over the GIL, runs before fastuuid's code
first_use = {
    "equals-stdlib": p(operator.eq, u, uuid.UUID(int=5)),
    "int": p(getattr, u, "int"),
    # An error CPython raises, not PyO3: PyO3 would release the GIL to make its own, before the lookup that matters
    "argument-error": p(fastuuid.uuid4_bulk, -1),
    "copy-subclass": Sub("5" * 32).__copy__,
    "uuid3-bytes": p(fastuuid.uuid3, HasBytes(), "name"),
}[case]


# The thread lets this one go on, then stays in one long C call, so that this one has waited for the GIL for longer
# than the switch interval when the first use releases it: the GIL is then handed over, and this thread forks. Nothing
# from there to os.fork() may release it.
def work():
    try:
        list(map(operator.call, chain))
    except OverflowError:
        if case != "argument-error":
            raise


go = threading.Lock()
go.acquire()
chain = (go.release, p(sum, range(4_000_000)), first_use)
thread = threading.Thread(target=work)
thread.start()
go.acquire()
pid = os.fork()
if pid == 0:
    code = 1
    try:
        first_use()
        code = 0
    except OverflowError:
        code = 0 if case == "argument-error" else 1
    finally:
        os._exit(code)
thread.join()
deadline = time.monotonic() + 30
while not (done := os.waitpid(pid, os.WNOHANG))[0]:
    if time.monotonic() > deadline:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        sys.exit("the forked child hung")
    time.sleep(0.005)
sys.exit("the forked child failed" if done[1] else 0)
"""


@pytest.mark.skipif(
    bool(sysconfig.get_config_var("Py_GIL_DISABLED")),
    reason="the fork is timed by handing over the GIL, so without one it would prove nothing",
)
@pytest.mark.parametrize("case", ["equals-stdlib", "int", "argument-error", "copy-subclass", "uuid3-bytes"])
def test_fork_during_the_first_use(case):
    # A fork while another thread was looking something up for the first time (an interned name, say) left the child
    # waiting for that lookup for ever
    command = [sys.executable, "-c", FORK_DURING_FIRST_USE, case]
    run = subprocess.run(command, capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
