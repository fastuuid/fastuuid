"""Hypothesis strategies shared by the tests."""

import uuid

from hypothesis import strategies as st

VERSION_MASK = 0xF << 76
VARIANT_MASK = 0b11 << 62  # the two bits of the RFC 4122 / RFC 9562 variant
RFC_VARIANT = 0b10 << 62
ALL_BITS = 2**128 - 1

# What to put into UUID strings to edit them: hex digits, the other characters and pieces of the accepted forms, what
# Python's int() tolerates (space, sign, underscore, a non-ASCII digit) which a UUID string must not contain, a lone
# surrogate, and nothing, which deletes a character.
EDITS = [*"0123456789abcdefABCDEFgG-{}:urnUUID _+\n\x00é１", "urn:", "uuid:", "urn:uuid:", "0x", "\ud800", ""]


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


def _any_case(draw, text):
    upper = draw(st.lists(st.booleans(), min_size=len(text), max_size=len(text)))
    return "".join(c.upper() if up else c for c, up in zip(text, upper, strict=True))


@st.composite
def uuid_strings(draw):
    """A UUID in one of the forms fastuuid reads, the urn: prefix in any case, then sometimes edited: characters
    changed, removed or added."""
    u = uuid.UUID(int=draw(uuid_ints()))
    body = draw(st.sampled_from([u.hex, str(u)]))
    before, after = draw(st.sampled_from([("", ""), ("{", "}"), ("urn:uuid:", "")]))
    text = _any_case(draw, before) + draw(st.sampled_from([body, body.upper()])) + after
    for _ in range(draw(st.sampled_from([0, 0, 1, 2, 3]))):
        # The ends often: that is where prefixes and braces are
        position = draw(st.sampled_from([0, len(text)]) | st.integers(0, len(text)))
        replaced = draw(st.sampled_from([0, 1]))
        text = text[:position] + draw(st.sampled_from(EDITS) | st.characters()) + text[position + replaced :]
    return text
