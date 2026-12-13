"""Hypothesis strategies shared by the tests."""

import uuid

from hypothesis import strategies as st

VERSION_MASK = 0xF << 76
VARIANT_MASK = 0b11 << 62  # the two bits of the RFC 4122 / RFC 9562 variant
RFC_VARIANT = 0b10 << 62
ALL_BITS = 2**128 - 1

# Characters to edit UUID strings with: hex digits, the other characters of the accepted forms, and characters that
# Python's int() tolerates (space, sign, underscore, a non-ASCII digit) which a UUID string must not contain.
EDIT_CHARACTERS = "0123456789abcdefABCDEFgG-{}:urnUUID _+\n１"


@st.composite
def uuid_ints(draw):
    """Any 128-bit value, often with its version or variant set to one that exists.

    Hypothesis' own uuids() draws from a true random source, so its examples never shrink to a minimal failing one,
    never favour edge values such as 0, all ones or single bits, and carry the RFC variant only a quarter of the time.
    """
    value = draw(st.integers(0, ALL_BITS))
    if draw(st.booleans()):
        value = (value & ~VERSION_MASK) | draw(st.integers(0, 15)) << 76
    if draw(st.booleans()):
        # The variant is the top bits of octet 8: NCS 0xx, RFC 4122 10x, Microsoft 110, future 111
        value = (value & ~(0b111 << 61)) | draw(st.integers(0, 7)) << 61
    return value


def std_uuids():
    """uuid_ints() as standard library UUIDs."""
    return uuid_ints().map(lambda value: uuid.UUID(int=value))


@st.composite
def uuid_strings(draw):
    """A UUID in one of the forms uuid.UUID reads, then sometimes edited: characters changed, removed or added."""
    u = uuid.UUID(int=draw(uuid_ints()))
    text = draw(
        st.sampled_from(
            [str(u), str(u).upper(), u.hex, u.hex.upper(), "{" + str(u) + "}", "{" + u.hex + "}", u.urn, u.urn.upper()]
        )
    )
    for _ in range(draw(st.integers(0, 3))):
        position = draw(st.integers(0, len(text)))
        character = draw(st.sampled_from(EDIT_CHARACTERS) | st.characters())
        edit = draw(st.sampled_from(["replace", "delete", "insert"]))
        if edit == "replace":
            text = text[:position] + character + text[position + 1 :]
        elif edit == "delete":
            text = text[:position] + text[position + 1 :]
        else:
            text = text[:position] + character + text[position:]
    return text
