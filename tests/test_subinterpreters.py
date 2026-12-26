"""fastuuid keeps the objects of the interpreter that first imports it, so another interpreter in the process is
refused. Each case runs in a process of its own."""

import subprocess
import sys

import pytest

# What each script starts with
CHECK = """
import pickle, uuid

def check(fastuuid):
    u, s = fastuuid.UUID(int=1 << 63), uuid.UUID(int=1 << 63)
    assert u == s and s in {u} and u < uuid.UUID(int=1 << 64)
    assert u.is_safe is uuid.SafeUUID.unknown and u.variant is s.variant
    assert fastuuid.uuid3(uuid.NAMESPACE_DNS, "x") == uuid.uuid3(uuid.NAMESPACE_DNS, "x")
    assert fastuuid.uuid5(s, "x") == uuid.uuid5(s, "x")
    assert pickle.loads(pickle.dumps(u)) == s
"""

# And what those that make a subinterpreter add. The modules that make one are private, and differ between versions:
# where they are not as expected, the script says so and the test is skipped
SUBINTERPRETER = """
import sys

kind = sys.argv[1]
try:
    if sys.version_info < (3, 13):
        import _xxsubinterpreters as interpreters

        interpreter = interpreters.create(isolated=kind == "isolated")
        run = interpreters.run_string
    else:
        import _interpreters as interpreters

        interpreter = interpreters.create(kind)
        run = interpreters.exec
except (ImportError, AttributeError, TypeError, ValueError) as error:
    print("SKIP", repr(error))
    sys.exit()

def inside(code):
    # Before 3.13 an exception in the code is raised here; from 3.13 it is returned
    failure = run(interpreter, code)
    if failure is not None:
        sys.exit(f"in the subinterpreter: {failure}")

REFUSAL = "fastuuid does not support subinterpreters: another interpreter in this process has imported it"
"""


def run_script(script, *args):
    result = subprocess.run([sys.executable, "-c", script, *args], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    if result.stdout.startswith("SKIP"):
        pytest.skip(result.stdout.strip())


@pytest.mark.parametrize("kind", ["legacy", "isolated"])
def test_subinterpreter_is_refused_and_the_first_one_keeps_working(kind):
    # A legacy subinterpreter shares the GIL, as mod_wsgi's and uWSGI's do; an isolated one CPython refuses itself
    script = """
import fastuuid
check(fastuuid)
expected = "" if kind == "isolated" else REFUSAL
inside(f'''
try:
    import fastuuid
except ImportError as error:
    assert {expected!r} in str(error), error
else:
    raise AssertionError("fastuuid was imported")
''')
check(fastuuid)
interpreters.destroy(interpreter)
check(fastuuid)
"""
    run_script(CHECK + SUBINTERPRETER + script, kind)


def test_first_interpreter_to_import_keeps_fastuuid_after_it_is_gone():
    script = """
inside(CHECK + '''
import fastuuid
check(fastuuid)
''')
interpreters.destroy(interpreter)
for attempt in range(2):
    try:
        import fastuuid
    except ImportError as error:
        assert str(error) == REFUSAL, error
    else:
        sys.exit("fastuuid was imported")
"""
    run_script(CHECK + SUBINTERPRETER + f"CHECK = {CHECK!r}\n" + script, "legacy")


def test_import_again_in_the_same_interpreter():
    script = """
import importlib, sys
import fastuuid
first = fastuuid
del sys.modules["fastuuid"], sys.modules["fastuuid.fastuuid"]
import fastuuid
assert fastuuid is not first and fastuuid.UUID is first.UUID
check(fastuuid)
importlib.reload(sys.modules["fastuuid.fastuuid"])
importlib.reload(fastuuid)
assert fastuuid.UUID is first.UUID
check(fastuuid)
check(first)
"""
    run_script(CHECK + script)
