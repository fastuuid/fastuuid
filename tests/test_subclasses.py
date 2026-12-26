"""Subclasses of UUID behave as subclasses of uuid.UUID do, or raise: never a silently different result."""

import copy
import dataclasses
import io
import pickle
import subprocess
import sys
import uuid
from typing import Any, cast

import pytest

from fastuuid import UUID

HEX = "12345678123456781234567812345678"


@pytest.mark.parametrize("base", [uuid.UUID, UUID], ids=["stdlib", "fastuuid"])
def test_not_equal_inverts_a_subclass_own_eq_as_stdlib(base):
    class Loose(cast(Any, base)):
        def __eq__(self, other):
            return NotImplemented if other is None else str(self) == str(other)

        __hash__ = base.__hash__

    a = Loose(int=1)
    assert a == str(a) and not a != str(a)
    assert a != Loose(int=2) and not a == Loose(int=2)
    assert a != None and a.__ne__(None) is NotImplemented  # noqa: E711


@pytest.mark.parametrize("plain", [uuid.UUID, UUID], ids=["stdlib", "fastuuid"])
@pytest.mark.parametrize("base", [uuid.UUID, UUID], ids=["stdlib", "fastuuid"])
def test_not_equal_is_the_opposite_of_equal_against_a_plain_uuid(base, plain):
    class SamePrefix(cast(Any, base)):
        def __eq__(self, other):
            return self.hex[:8] == other.hex[:8]

        __hash__ = base.__hash__

    a = SamePrefix(int=1)
    for other in (plain(int=1), plain(int=2), plain(int=1 << 127)):
        assert (a != other) is (not a == other)
        assert (other != a) is (not other == a)
    if base is plain:  # the subclass's __eq__ decides, in either operand order
        assert a == plain(int=2) and plain(int=2) == a
        assert not a != plain(int=2) and not plain(int=2) != a


def test_subclass_init_cannot_silently_drop_arguments():
    class V4(UUID):
        def __init__(self, hex):
            super().__init__(hex=hex, version=4)

    class Same(UUID):
        def __init__(self, hex):
            super().__init__(hex=hex)

    class OnlyNew(UUID):
        def __new__(cls, value, *, tag):
            return super().__new__(cls, value)

    with pytest.raises(TypeError, match="override __new__"):
        V4(HEX)
    assert Same(HEX).hex == cast(Any, OnlyNew)(HEX, tag=1).hex == HEX  # Any: ty checks tag against __init__


class OtherInt(UUID):
    def __init__(self, int):
        super().__init__(int=int + 1)


class OtherSafety(UUID):
    def __init__(self, hex):
        super().__init__(hex=hex, is_safe=uuid.SafeUUID.safe)


class SafetyDropped(UUID):
    def __init__(self, hex, **kwargs):
        super().__init__(hex=hex)


@pytest.mark.parametrize(
    "make",
    [
        lambda: OtherInt(int=1),
        lambda: OtherSafety(HEX),
        lambda: SafetyDropped(HEX, is_safe=uuid.SafeUUID.safe),
    ],
    ids=["int", "is_safe", "is_safe-dropped"],
)
def test_subclass_init_that_would_give_another_value_raises(make):
    with pytest.raises(TypeError, match="override __new__"):
        make()


def test_subclass_with_other_constructor_arguments_needs_its_own_new():
    # uuid.UUID sets the value in __init__, so these work there; here __new__ gets the arguments and refuses them
    class Fixed(UUID):
        def __init__(self):
            super().__init__(int=5)

    class Positional(UUID):
        def __init__(self, value, tag):
            super().__init__(value)

    class Keyword(UUID):
        def __init__(self, value, *, tag):
            super().__init__(value)

    # Any: the type checker rightly rejects these
    calls = [(Fixed, (), {}), (Positional, (HEX, "tag"), {}), (Keyword, (HEX,), {"tag": "tag"})]
    for cls, args, kwargs in calls:
        with pytest.raises(TypeError):
            cast(Any, cls)(*args, **kwargs)


def test_subclass_init_may_give_the_same_value_in_another_form_or_nothing():
    class AsInt(UUID):
        def __init__(self, hex):
            super().__init__(int=uuid.UUID(hex).int)

    class Nothing(UUID):
        def __init__(self, hex):
            super().__init__()

    assert AsInt(HEX).hex == Nothing(HEX).hex == HEX


def test_init_of_a_plain_uuid_does_nothing():
    u = UUID(int=1)
    cast(Any, u).__init__(int=2)
    cast(Any, u).__init__("not a uuid")
    assert u.int == 1


@pytest.mark.parametrize("base", [UUID, uuid.UUID], ids=["fastuuid", "stdlib"])
def test_subclass_may_set_attributes_with_object_setattr_as_with_stdlib(base):
    class Sub(cast(Any, base)):
        def __init__(self, value):
            object.__setattr__(self, "x", 1)

    class Slotted(cast(Any, base)):
        __slots__ = ("x",)

        def __init__(self, value):
            object.__setattr__(self, "x", 1)

    for cls in (Sub, Slotted):
        u = cls(HEX)
        assert getattr(u, "x") == 1
        object.__delattr__(u, "x")
        assert not hasattr(u, "x")
        for name in ("x", "int"):
            with pytest.raises(TypeError, match="immutable"):
                setattr(u, name, 2)
            if base is UUID:  # uuid.UUID has no __delattr__
                with pytest.raises(TypeError, match="immutable"):
                    delattr(u, name)


@pytest.mark.parametrize("base", [UUID, uuid.UUID], ids=["fastuuid", "stdlib"])
def test_frozen_dataclass_subclass(base):
    # The usual way to give a frozen dataclass's field a value: object.__setattr__ (Python 3.11 and 3.12 refused it)
    @dataclasses.dataclass(frozen=True, eq=False, repr=False)
    class Tagged(base):
        tag: str

        def __init__(self, hex):
            super().__init__(hex)
            object.__setattr__(self, "tag", "t")

    u = Tagged(HEX)
    assert (u.tag, u.hex) == ("t", HEX)
    for name in ("tag", "int", "x"):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(u, name, 2)
        with pytest.raises(dataclasses.FrozenInstanceError):
            delattr(u, name)
    assert (u.tag, u.hex) == ("t", HEX)


class Plain(UUID):
    pass


@pytest.mark.parametrize("cls", [UUID, Plain])
@pytest.mark.parametrize("name", ["int", "x"])
def test_setattr_and_delattr_are_refused(cls, name):
    u = cls(int=1)
    for change in (lambda: setattr(u, name, 2), lambda: delattr(u, name)):
        with pytest.raises(TypeError, match="^UUID objects are immutable$"):
            change()
    assert u.int == 1 and not hasattr(u, "x")


@pytest.mark.parametrize("name", ["int", "bytes", "hex", "version", "is_safe", "x"])
def test_object_setattr_cannot_change_a_uuid(name):
    # AttributeError, as for any object with no such writable attribute
    u = UUID(int=1)
    with pytest.raises(AttributeError):
        object.__setattr__(u, name, 5)
    with pytest.raises(AttributeError):
        object.__delattr__(u, name)
    assert (u.int, u.hex, hash(u)) == (1, "0" * 31 + "1", hash(UUID(int=1)))


def test_setstate_with_the_value_it_has_does_nothing():
    for u in (UUID(HEX), Plain(HEX)):
        u.__setstate__(bytes.fromhex(HEX))
        assert u.hex == HEX
        for state in (bytes(16), b"\x01" * 16, bytes.fromhex(HEX)[:15]):
            with pytest.raises(TypeError, match="UUID objects are immutable"):
                u.__setstate__(state)
        assert u.hex == HEX


# Pickles made by fastuuid 0.14.0 on Python 3.12 (pickle.dumps at protocols 2 and 4), of
# `Tagged("12345678123456781234567812345678", "x")` and `Child("12345678123456781234567812345678")`, with the classes
# below in a module called "m". 0.14 called __new__ with what __getnewargs__ gave, or else as for a UUID, then
# __setstate__ with the 16 bytes: after __getnewargs__, the value the object already has.
class Tagged(UUID):
    def __new__(cls, value, tag):
        return super().__new__(cls, value)

    def __init__(self, value, tag):
        self.__dict__["tag"] = tag

    def __getnewargs__(self):
        return (self.hex, "from getnewargs")


class Child(UUID):
    pass


PICKLES_OF_SUBCLASSES_FROM_0_14 = {
    "getnewargs-2": (
        Tagged,
        b"\x80\x02cm\nTagged\nq\x00X \x00\x00\x0012345678123456781234567812345678q\x01X\x0f\x00\x00\x00from getnewargs"
        b"q\x02\x86q\x03\x81q\x04c_codecs\nencode\nq\x05X\x10\x00\x00\x00\x124Vx\x124Vx\x124Vx\x124Vxq\x06"
        b"X\x06\x00\x00\x00latin1q\x07\x86q\x08Rq\tb.",
    ),
    "getnewargs-4": (
        Tagged,
        b"\x80\x04\x95]\x00\x00\x00\x00\x00\x00\x00\x8c\x01m\x94\x8c\x06Tagged\x94\x93\x94"
        b"\x8c 12345678123456781234567812345678\x94\x8c\x0ffrom getnewargs\x94\x86\x94\x81\x94"
        b"C\x10\x124Vx\x124Vx\x124Vx\x124Vx\x94b.",
    ),
    "plain-2": (
        Child,
        b"\x80\x02cm\nChild\nq\x00(NNNNK\x00Ntq\x01\x81q\x02c_codecs\nencode\nq\x03X\x10\x00\x00\x00"
        b"\x124Vx\x124Vx\x124Vx\x124Vxq\x04X\x06\x00\x00\x00latin1q\x05\x86q\x06Rq\x07b.",
    ),
    "plain-4": (
        Child,
        b"\x80\x04\x95/\x00\x00\x00\x00\x00\x00\x00\x8c\x01m\x94\x8c\x05Child\x94\x93\x94(NNNNK\x00Nt\x94\x81\x94"
        b"C\x10\x124Vx\x124Vx\x124Vx\x124Vx\x94b.",
    ),
}


class FromModuleM(pickle.Unpickler):
    def find_class(self, module, name):
        return globals()[name] if module == "m" else super().find_class(module, name)


@pytest.mark.parametrize("case", PICKLES_OF_SUBCLASSES_FROM_0_14)
def test_loads_subclass_pickles_from_0_14(case):
    cls, data = PICKLES_OF_SUBCLASSES_FROM_0_14[case]
    loaded = FromModuleM(io.BytesIO(data)).load()
    assert type(loaded) is cls
    assert loaded.hex == HEX
    assert copy.copy(loaded) == loaded


def test_import_without_copy_reconstruct():
    # A private function, needed only to copy a subclass instance: a Python without it must still import fastuuid
    script = "import copy; del copy._reconstruct; import fastuuid; u = fastuuid.uuid4(); assert copy.copy(u) is u"
    subprocess.run([sys.executable, "-c", script], check=True, timeout=60)


def test_setstate_slots_dict_that_changes_while_applied():
    # Setting a slot drops its old value, whose __del__ runs Python: here it adds to the very dict being applied, which
    # panicked (pyo3_runtime.PanicException, a BaseException)
    class Slotted(UUID):
        __slots__ = ("a", "b")

    slots: dict[str, int] = {"a": 1, "b": 2}
    dropped = []

    class AddsKeys:
        def __del__(self):
            dropped.append(True)
            slots.update({f"added{n}": n for n in range(20)})

    u = Slotted(int=1)
    object_setattr = cast(Any, Slotted).a.__set__  # past __setattr__, which refuses
    object_setattr(u, AddsKeys())
    u.__setstate__((None, slots))
    assert dropped, "the old value was not dropped while the state was applied"
    assert (getattr(u, "a"), getattr(u, "b")) == (1, 2)


# What a pickle made by fastuuid 0.14 or earlier calls, before it gives the value to __setstate__
AWAITING = (None, None, None, None, 0, None)


def test_setstate_without_the_value_leaves_an_old_pickle_uncompleted():
    class Both(UUID):
        __slots__ = ("__dict__", "slot")

    u = Both.__new__(Both, *AWAITING)
    for state in ({"tag": 1}, (None, {"slot": 1})):
        with pytest.raises(TypeError, match="does not hold the UUID's value"):
            u.__setstate__(state)
    assert not hasattr(u, "tag") and not hasattr(u, "slot")
    u.__setstate__(None)
    with pytest.raises(ValueError, match="bytes is not a 16-char string"):
        u.__setstate__(bytes(15))
    u.__setstate__(bytes.fromhex(HEX))
    assert u.hex == HEX


# Pickles made by fastuuid 0.14.0 on Python 3.12 at protocol 2, of subclasses in a module called "m" (as above):
# OwnGetstate's own __getstate__ returned {"tag": 1}, so the pickle does not hold the value; PassesBytesOn's own
# __setstate__ passed the 16 bytes on to super()
class OwnGetstate(UUID):
    pass


class PassesBytesOn(UUID):
    def __setstate__(self, state):
        super().__setstate__(state)


def test_0_14_pickle_without_the_value_does_not_load_as_nil():
    data = b"\x80\x02cm\nOwnGetstate\nq\x00(NNNNK\x00Ntq\x01\x81q\x02}q\x03X\x03\x00\x00\x00tagq\x04K\x01sb."
    with pytest.raises(TypeError, match="does not hold the UUID's value"):
        FromModuleM(io.BytesIO(data)).load()


def test_loads_0_14_pickle_of_a_subclass_with_its_own_setstate():
    data = (
        b"\x80\x02cm\nPassesBytesOn\nq\x00(NNNNK\x00Ntq\x01\x81q\x02c_codecs\nencode\nq\x03X\x10\x00\x00\x00"
        b"\x124Vx\x124Vx\x124Vx\x124Vxq\x04X\x06\x00\x00\x00latin1q\x05\x86q\x06Rq\x07b."
    )
    loaded = FromModuleM(io.BytesIO(data)).load()
    assert type(loaded) is PassesBytesOn
    assert loaded.hex == HEX
