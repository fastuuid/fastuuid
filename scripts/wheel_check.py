"""A quick check of a built wheel, run by CI on each platform it can run the wheel on, 32-bit Windows included."""

import sys
import uuid

import fastuuid

modulus = sys.hash_info.modulus
for value in (0, 1, modulus - 1, modulus, modulus + 1, 2**64, 2**127, 2**128 - 1):
    fast, std = fastuuid.UUID(int=value), uuid.UUID(int=value)
    assert fast == std, value
    assert hash(fast) == hash(std), (value, hash(fast), hash(std), sys.hash_info)
assert fastuuid.uuid4() != fastuuid.uuid4()
assert fastuuid.uuid7() < fastuuid.uuid7()
print(f"fastuuid {fastuuid.__version__} ok on Python {sys.version.split()[0]}, hash modulus {modulus}")
