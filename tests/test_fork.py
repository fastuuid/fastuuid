"""UUIDs made in a forked child must differ from the parent's: multiprocessing, gunicorn and celery all fork."""

import os
import pickle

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
