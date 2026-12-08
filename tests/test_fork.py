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


def _random_part(u):
    # The part that should come from randomness: a version 1 UUID's node is random only for uuid_v1mc, and its
    # timestamp alone would tell parent and child apart, hiding a repeated random sequence
    return u.node if u.version == 1 else str(u)


@pytest.mark.parametrize("make", [fastuuid.uuid4, fastuuid.uuid_v1mc, fastuuid.uuid7])
def test_child_after_fork_does_not_repeat_parent(make):
    make()  # make sure any per-process state exists before forking
    read_end, write_end = os.pipe()
    pid = os.fork()
    if pid == 0:  # child: send its values to the parent and exit without running pytest's cleanup
        try:
            os.close(read_end)
            with os.fdopen(write_end, "wb") as out:
                pickle.dump([_random_part(make()) for _ in range(100)], out)
        finally:
            os._exit(0)
    os.close(write_end)
    parent = {_random_part(make()) for _ in range(100)}
    with os.fdopen(read_end, "rb") as child_output:
        child = pickle.load(child_output)
    os.waitpid(pid, 0)
    assert parent.isdisjoint(child)
