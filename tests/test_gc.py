"""A UUID holds no reference to another object, so the garbage collector need not track it, and does not: collections
would otherwise walk every UUID, a large part of the cost of making a million. A subclass instance can be part of a
reference cycle, so it stays tracked."""

import copy
import gc
import pickle
import uuid
import weakref

import pytest

import fastuuid
from fastuuid import UUID

HEX = "12345678123456781234567812345678"
PROTOCOLS = range(pickle.HIGHEST_PROTOCOL + 1)

# Pickles of UUID(HEX) made by fastuuid 0.14.0 on Python 3.12, at protocols 2 and 4: they make the object with
# UUID(None, None, None, None, 0, None) and give it its value by __setstate__
PICKLES_FROM_0_14 = [
    b"\x80\x02cfastuuid\nUUID\nq\x00(NNNNK\x00Ntq\x01\x81q\x02c_codecs\nencode\nq\x03X\x10\x00\x00\x00"
    b"\x124Vx\x124Vx\x124Vx\x124Vxq\x04X\x06\x00\x00\x00latin1q\x05\x86q\x06Rq\x07b.",
    b"\x80\x04\x955\x00\x00\x00\x00\x00\x00\x00\x8c\x08fastuuid\x94\x8c\x04UUID\x94\x93\x94(NNNNK\x00Nt\x94\x81\x94"
    b"C\x10\x124Vx\x124Vx\x124Vx\x124Vx\x94b.",
]


def _made_every_way():
    u = UUID(HEX)
    safe = UUID(HEX, is_safe=uuid.SafeUUID.safe)
    made = [
        fastuuid.uuid1(),
        fastuuid.uuid1(node=1, clock_seq=2),
        fastuuid.uuid_v1mc(),
        fastuuid.uuid3(fastuuid.NAMESPACE_DNS, "name"),
        fastuuid.uuid4(),
        fastuuid.uuid5(uuid.NAMESPACE_DNS, b"name"),
        fastuuid.uuid6(),
        fastuuid.uuid7(),
        fastuuid.uuid8(),
        *fastuuid.uuid4_bulk(2000),
        *fastuuid.uuid7_bulk(2000),
        u,
        safe,
        UUID(bytes=u.bytes),
        UUID(bytes_le=u.bytes_le),
        UUID(fields=u.fields),
        UUID(int=u.int),
        UUID(int=u.int, version=4),
        UUID(None, None, None, None, 0, None),
        UUID.__new__(UUID, int=1),
        fastuuid.NAMESPACE_DNS,
        fastuuid.NAMESPACE_URL,
        fastuuid.NAMESPACE_OID,
        fastuuid.NAMESPACE_X500,
        fastuuid.NIL,
        fastuuid.MAX,
    ]
    made += [pickle.loads(pickle.dumps(original, protocol)) for original in (u, safe) for protocol in PROTOCOLS]
    made += [pickle.loads(data) for data in PICKLES_FROM_0_14]
    made += [copy.copy(u), copy.deepcopy(u)]
    return made


def test_uuids_are_not_tracked_however_they_are_made():
    # Make and drop some first, so that objects from PyO3's freelist of freed UUIDs are among those checked
    for _ in range(2):
        _made_every_way()
        made = _made_every_way()
        assert [index for index, u in enumerate(made) if type(u) is not UUID or gc.is_tracked(u)] == []
        gc.collect()
        assert [index for index, u in enumerate(made) if gc.is_tracked(u)] == []
        del made


def test_collections_do_not_visit_the_uuids_of_a_bulk_list():
    made = fastuuid.uuid4_bulk(10_000) + fastuuid.uuid7_bulk(10_000)
    gc.collect()
    assert not any(type(o) is UUID for o in gc.get_objects())
    assert len(made) == 20_000


class Child(UUID):
    pass


class NoAttributes(UUID):
    __slots__ = ()


class Slotted(UUID):
    __slots__ = ("other",)


@pytest.mark.parametrize("cls", [Child, NoAttributes, Slotted])
def test_subclass_instances_are_tracked(cls):
    # Freed UUIDs first: their memory must not be handed to a subclass instance as it is
    for _ in range(3000):
        UUID(int=1)
    u = cls(int=1)
    others = [u, cls.__new__(cls, int=1), copy.copy(u), copy.deepcopy(u)]
    others += [pickle.loads(pickle.dumps(u, protocol)) for protocol in PROTOCOLS]
    assert all(type(other) is cls and gc.is_tracked(other) for other in others)


@pytest.mark.parametrize(
    "change",
    [
        lambda u: object.__setattr__(u, "__class__", NoAttributes),
        lambda u: u.__setstate__((None, {"__class__": NoAttributes})),
    ],
    ids=["setattr", "setstate"],
)
def test_class_of_a_uuid_cannot_change(change):
    # It would make an untracked subclass instance, whose cycles are never collected
    u = UUID(int=1)
    with pytest.raises(TypeError, match="__class__ assignment"):
        change(u)
    assert type(u) is UUID


def test_subclass_instance_in_a_reference_cycle_is_collected():
    in_dict, in_slot = Child(int=1), Slotted(int=2)
    in_dict.__dict__["me"] = in_dict
    getattr(Slotted, "other").__set__(in_slot, in_slot)  # past __setattr__, which refuses
    refs = [weakref.ref(in_dict), weakref.ref(in_slot)]
    del in_dict, in_slot
    gc.collect()
    assert [ref() for ref in refs] == [None, None]


@pytest.mark.parametrize("make", [fastuuid.uuid4, lambda: UUID(int=1), lambda: NoAttributes(int=1)])
def test_weak_references_and_callbacks(make):
    u = make()
    died = []
    ref = weakref.ref(u, died.append)
    assert ref() is u
    del u
    assert ref() is None and died == [ref]
