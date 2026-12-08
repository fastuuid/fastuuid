use pyo3::buffer::PyBuffer;
use pyo3::class::basic::CompareOp;
use pyo3::exceptions::{PyMemoryError, PyOSError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBool, PyBytes, PyDict, PyString, PyTuple, PyType};
use std::borrow::Cow;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};
use uuid::{Builder, Timestamp, Uuid, Variant, Version};

// ---------------------------------------------------------------------------------------------------------------
// Version 1 and 6: timestamp, clock sequence and node
// ---------------------------------------------------------------------------------------------------------------

/// 100ns intervals between the Gregorian epoch of version 1 UUIDs (15 October 1582) and the Unix epoch.
const GREGORIAN_TO_UNIX_TICKS: u64 = 0x01B2_1DD2_1381_4000;

/// The timestamp of the last version 1 or 6 UUID, in 100ns ticks since the Gregorian epoch. One per process, shared
/// by every thread, so that no two such UUIDs from the process use the same timestamp.
static LAST_V1_TICKS: AtomicU64 = AtomicU64::new(0);

/// The timestamp for a version 1 or 6 UUID: the current time, or one tick after the previous one if the clock has
/// not moved on (or went backwards). The rule CPython's `uuid.uuid1()` uses.
///
/// A caller may fix the clock_seq and node, leaving the timestamp as all that tells two UUIDs apart. Without this,
/// two threads reading the clock within the same 100ns produce the same UUID, which free-threaded Python makes
/// likely: nothing then stops the calls running at the same moment.
fn next_v1_ticks() -> u64 {
    // A clock set before 1970 is still well after the Gregorian epoch of 1582, so count back from the offset rather
    // than failing: CPython's uuid1() works there too.
    let now = match SystemTime::now().duration_since(UNIX_EPOCH) {
        Ok(after) => GREGORIAN_TO_UNIX_TICKS + (after.as_nanos() / 100) as u64,
        Err(before) => {
            GREGORIAN_TO_UNIX_TICKS.saturating_sub((before.duration().as_nanos() / 100) as u64)
        }
    };
    // Compare-and-swap loop: if another thread moved LAST_V1_TICKS since we read it, read again and retry, so each
    // call gets its own tick.
    let mut last = LAST_V1_TICKS.load(Ordering::Acquire);
    loop {
        let next = now.max(last + 1);
        match LAST_V1_TICKS.compare_exchange_weak(last, next, Ordering::AcqRel, Ordering::Acquire) {
            Ok(_) => return next,
            Err(current) => last = current,
        }
    }
}

/// Make a version 1 UUID from the next timestamp. clock_seq is 14 bits; the top two bits of its field hold the
/// variant.
fn new_v1(clock_seq: u16, node: &[u8; 6]) -> Uuid {
    Uuid::new_v1(
        Timestamp::from_gregorian_time(next_v1_ticks(), clock_seq & 0x3FFF),
        node,
    )
}

/// A random 14-bit clock sequence, new for every call, as CPython's `uuid.uuid1()` picks one. A process-wide counter
/// would be copied into forked children, which would then continue the parent's sequence.
fn random_clock_seq() -> PyResult<u16> {
    Ok(u16::from_be_bytes(os_random::<2>()?) & 0x3FFF)
}

/// Generate a random node ID, with the multicast bit (the least significant bit of the first octet) set, as RFC 9562
/// section 6.10 asks of a node that is not a real MAC address.
fn random_node_id() -> PyResult<[u8; 6]> {
    let mut bytes = os_random::<6>()?;
    bytes[0] |= 0x01;
    Ok(bytes)
}

/// The machine node from Python's `uuid.getnode()`, cached for the process. 48 bits, so `u64::MAX` means not yet
/// looked up.
static MACHINE_NODE: AtomicU64 = AtomicU64::new(NODE_UNSET);
const NODE_UNSET: u64 = u64::MAX;

/// The node `uuid1()` uses when it is given none: `uuid.getnode()`, normally this machine's MAC address. It does not
/// change while the process runs (CPython caches it too), so it is looked up once rather than on every call.
///
/// Deliberately no once-lock around the lookup: it calls into Python, which can take a while (getnode() may run
/// `ip` or `ifconfig`), and a lock held across it would be copied into a child forked meanwhile by another thread,
/// still taken, so the child's first uuid1() would wait forever. Threads that race here each look it up and store the
/// same value.
fn machine_node(py: Python) -> PyResult<[u8; 6]> {
    let mut node = MACHINE_NODE.load(Ordering::Relaxed);
    if node == NODE_UNSET {
        node = PyModule::import(py, "uuid")?
            .getattr("getnode")?
            .call0()?
            .extract::<u64>()?
            & 0xFFFF_FFFF_FFFF;
        MACHINE_NODE.store(node, Ordering::Relaxed);
    }
    Ok(node_bytes(node))
}

/// The low 48 bits of `node`, as the six bytes of a UUID's node field.
fn node_bytes(node: u64) -> [u8; 6] {
    let bytes = node.to_be_bytes();
    [bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7]]
}

/// A node and a clock sequence for a version 1 or 6 UUID. A missing node is `uuid.getnode()`; a missing clock_seq
/// is random. A given clock_seq keeps its low 14 bits, as in the `uuid` module.
fn node_and_clock_seq(
    py: Python,
    node: Option<u64>,
    clock_seq: Option<&Bound<PyAny>>,
) -> PyResult<([u8; 6], u16)> {
    let node = match node {
        Some(node) => node_bytes(node),
        None => machine_node(py)?,
    };
    let clock_seq = match clock_seq {
        Some(clock_seq) => masked(clock_seq, 0x3FFF)? as u16,
        None => random_clock_seq()?,
    };
    Ok((node, clock_seq))
}

// ---------------------------------------------------------------------------------------------------------------
// Version 7: Unix time in milliseconds, a counter, random bits
// ---------------------------------------------------------------------------------------------------------------

/// The millisecond and counter of the last version 7 UUID, as `millis << 16 | counter`. One per process, shared by
/// every thread, so that version 7 UUIDs from the process increase in the order they are made.
///
/// An atomic rather than a lock: a lock taken while another thread forks stays taken in the child, whose next
/// uuid7() would then wait forever. The bulk functions run without the GIL, so that can happen on any Python.
static LAST_V7: AtomicU64 = AtomicU64::new(0);

/// Milliseconds since the Unix epoch, in the 48 bits version 7 has for them. A clock before 1970 gives 0: version 7
/// has no way to write an earlier time, and the counter then still keeps UUIDs in order.
fn unix_millis() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |since| since.as_millis() as u64)
        & 0xFFFF_FFFF_FFFF
}

/// The millisecond and counter for the next version 7 UUID, as RFC 9562 section 6.2's method 1 ("fixed bit-length
/// dedicated counter") describes, with a 16-bit counter:
/// - In a new millisecond the counter starts at `seed`, a random value below 2^15: random so that it does not reveal
///   how many UUIDs were made, and below 2^15 so that at least 32768 follow before it runs out.
/// - Within the same millisecond, or if the clock went back, the counter goes up by one.
/// - When the counter runs out, adding one carries into the millisecond: the timestamp moves a millisecond ahead of
///   the clock until the clock catches up, so the order still holds.
fn next_v7_state(seed: u16) -> u64 {
    let now = unix_millis() << 16 | u64::from(seed & 0x7FFF);
    let mut last = LAST_V7.load(Ordering::Acquire);
    loop {
        let next = if now >> 16 > last >> 16 {
            now
        } else {
            last.wrapping_add(1)
        };
        match LAST_V7.compare_exchange_weak(last, next, Ordering::AcqRel, Ordering::Acquire) {
            Ok(_) => return next,
            Err(current) => last = current,
        }
    }
}

/// Make a version 7 UUID from 16 random bytes: 15 bits seed the counter if a new millisecond starts, and 58 fill the
/// end of the UUID. RFC 9562's layout: 48 bits of milliseconds, the version, `rand_a` (12 bits), the variant and
/// `rand_b` (62 bits). The 16-bit counter fills `rand_a` and continues into the first 4 bits of `rand_b`.
fn new_v7(random: [u8; 16]) -> Uuid {
    let random = u128::from_be_bytes(random);
    let state = next_v7_state((random >> 112) as u16);
    let millis = u128::from(state >> 16);
    let counter = u128::from(state & 0xFFFF);
    Uuid::from_u128(
        millis << 80
            | 0x7 << 76
            | (counter >> 4) << 64
            | 0b10 << 62
            | (counter & 0xF) << 58
            | random & ((1 << 58) - 1),
    )
}

/// Make a version 4 UUID from 16 random bytes.
fn new_v4(random: [u8; 16]) -> Uuid {
    Builder::from_random_bytes(random).into_uuid()
}

// ---------------------------------------------------------------------------------------------------------------
// Randomness, arguments, bulk
// ---------------------------------------------------------------------------------------------------------------

/// Random bytes from the operating system (getrandom). Not from a user-space generator such as rand's ThreadRng: from
/// rand 0.9 that is not reseeded after fork(), so a forked child (multiprocessing, gunicorn, celery) would repeat its
/// parent's values. A failure is an `OSError`, not a panic, which Python would see as a `BaseException`.
fn os_random<const N: usize>() -> PyResult<[u8; N]> {
    let mut bytes = [0u8; N];
    fill_random(&mut bytes)?;
    Ok(bytes)
}

fn fill_random(bytes: &mut [u8]) -> PyResult<()> {
    getrandom::fill(bytes)
        .map_err(|err| PyOSError::new_err(format!("could not get random bytes: {err}")))
}

/// UUIDs made per call to the operating system for random bytes by the bulk functions: one call of 16 KiB rather
/// than one per UUID, which made the system call most of their cost.
const BULK_CHUNK: usize = 1024;

/// `n` values made by `make` from 16 random bytes each, without holding the GIL. The memory is reserved first, so
/// that an `n` too large raises `MemoryError` instead of aborting the process.
fn bulk<T: Send>(
    py: Python,
    n: usize,
    make: impl Fn([u8; 16]) -> T + Send + Sync,
) -> PyResult<Vec<T>> {
    let mut made = Vec::new();
    made.try_reserve_exact(n)
        .map_err(|_| PyMemoryError::new_err(format!("cannot make {n} UUIDs at once")))?;
    py.detach(|| {
        let mut random = vec![[0u8; 16]; n.min(BULK_CHUNK)];
        while made.len() < n {
            let chunk = &mut random[..(n - made.len()).min(BULK_CHUNK)];
            fill_random(chunk.as_flattened_mut())?;
            made.extend(chunk.iter().map(|bytes| make(*bytes)));
        }
        Ok(made)
    })
}

/// The lowercase hex digits of `uuid` without hyphens.
fn simple_hex(uuid: Uuid) -> String {
    uuid.simple()
        .encode_lower(&mut Uuid::encode_buffer())
        .to_string()
}

/// An int argument that must fit `T`, reported as `uuid.UUID` reports one out of range: a `ValueError` with
/// `message`. A value that is not an int at all stays a `TypeError`.
fn in_range<T>(py: Python, extracted: PyResult<T>, message: &str) -> PyResult<T> {
    extracted.map_err(|err| {
        if err.is_instance_of::<PyTypeError>(py) {
            err
        } else {
            PyValueError::new_err(message.to_owned())
        }
    })
}

/// An int argument of at most `bits` bits, or `ValueError(message)`.
fn bounded(value: &Bound<PyAny>, bits: u32, message: &str) -> PyResult<u128> {
    let value = in_range(value.py(), value.extract::<u128>(), message)?;
    if bits < 128 && value >> bits != 0 {
        return Err(PyValueError::new_err(message.to_owned()));
    }
    Ok(value)
}

/// `value & mask` computed in Python, so that any int is accepted, negative or wider than the mask, as the `uuid`
/// module masks `clock_seq`, `uuid6()`'s node and `uuid8()`'s blocks.
fn masked(value: &Bound<PyAny>, mask: u64) -> PyResult<u64> {
    value.bitand(mask)?.extract::<u64>()
}

// ---------------------------------------------------------------------------------------------------------------
// The uuid module's types, looked up once when fastuuid is imported
// ---------------------------------------------------------------------------------------------------------------

// Filled by the module's init, so never filled later on a call: a once-lock filled on a call into Python could be
// left half-filled in a child forked meanwhile, which would then wait for it forever.
static STDLIB_UUID: PyOnceLock<Py<PyType>> = PyOnceLock::new();
static SAFE_UUID: PyOnceLock<Py<PyType>> = PyOnceLock::new();
static NEWOBJ_EX: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

fn imported<'a, T>(py: Python, lock: &'a PyOnceLock<T>) -> PyResult<&'a T> {
    lock.get(py)
        .ok_or_else(|| PyRuntimeError::new_err("fastuuid was not initialised"))
}

/// The value of `other` if it is a UUID, fastuuid's or the standard library's (or a subclass of either).
fn uuid_value(other: &Bound<PyAny>) -> PyResult<Option<u128>> {
    if let Ok(other) = other.cast::<UUID>() {
        return Ok(Some(other.borrow().handle.as_u128()));
    }
    let py = other.py();
    if other.is_instance(imported(py, &STDLIB_UUID)?.bind(py))? {
        return Ok(Some(other.getattr(intern!(py, "int"))?.extract::<u128>()?));
    }
    Ok(None)
}

/// Python's hash of a non-negative int, so that a UUID hashes as `uuid.UUID` does: `hash(self.int)`. That is the
/// value modulo the prime 2^61 - 1 on 64-bit builds of CPython and 2^31 - 1 on 32-bit ones (`sys.hash_info`). Both
/// are Mersenne primes, so the remainder is found by adding the high bits onto the low ones rather than dividing.
fn int_hash(value: u128) -> isize {
    #[cfg(target_pointer_width = "64")]
    const BITS: u32 = 61;
    #[cfg(not(target_pointer_width = "64"))]
    const BITS: u32 = 31;
    const MODULUS: u128 = (1 << BITS) - 1;
    let mut hash = value;
    while hash > MODULUS {
        hash = (hash & MODULUS) + (hash >> BITS);
    }
    if hash == MODULUS {
        hash = 0;
    }
    hash as isize // below 2^61 (or 2^31), so never -1, which Python reserves for errors
}

/// How the UUID was made with respect to multiprocessing safety: `uuid.SafeUUID`'s members.
#[derive(Clone, Copy, PartialEq)]
enum Safety {
    Unknown,
    Safe,
    Unsafe,
}

impl Safety {
    fn member_name(self) -> &'static str {
        match self {
            Safety::Unknown => "unknown",
            Safety::Safe => "safe",
            Safety::Unsafe => "unsafe",
        }
    }
}

// ---------------------------------------------------------------------------------------------------------------
// UUID
// ---------------------------------------------------------------------------------------------------------------

// The freelist keeps up to 1000 freed UUID objects for reuse, which speeds up allocation with the GIL. In PyO3 a
// freelist sits behind one process-wide lock, so on free-threaded Python every thread making or freeing a UUID queues
// on it: 8 threads ran about 5x slower than 1. Free-threaded builds go without it.
//
// UUID is defined here rather than inside the module below because `#[pymodule]` only exports a class whose
// `#[pyclass]` it can see, and it cannot see one inside `cfg_attr`. `module` keeps `UUID.__module__` as "fastuuid",
// which pickle needs. `weakref`, as `uuid.UUID` supports weak references.
#[cfg_attr(
    not(Py_GIL_DISABLED),
    pyclass(
        module = "fastuuid",
        subclass,
        weakref,
        freelist = 1000,
        from_py_object
    )
)]
#[cfg_attr(
    Py_GIL_DISABLED,
    pyclass(module = "fastuuid", subclass, weakref, from_py_object)
)]
/// A UUID, with the same constructor, properties and comparisons as `uuid.UUID`, though not a subclass of it. It
/// equals, sorts and hashes with a `uuid.UUID` of the same value.
///
/// Give exactly one of `hex`, `bytes`, `bytes_le`, `fields` or `int`; `version` then sets the version and variant.
#[derive(Clone)]
#[allow(clippy::upper_case_acronyms)]
struct UUID {
    handle: Uuid,
    is_safe: Safety,
}

impl From<Uuid> for UUID {
    fn from(handle: Uuid) -> Self {
        UUID {
            handle,
            is_safe: Safety::Unknown,
        }
    }
}

/// fastuuid: a fast replacement for most of Python's `uuid` module, in Rust.
// No GIL needed: UUID is immutable apart from __setstate__, which PyO3's borrow checking guards.
#[pymodule(gil_used = false)]
mod fastuuid {
    use super::*;

    // Defined above, outside this module: see the comment there.
    #[pymodule_export]
    use super::UUID;

    #[pymodule_init]
    fn init(m: &Bound<'_, PyModule>) -> PyResult<()> {
        let py = m.py();
        let uuid_module = py.import("uuid")?;
        // A second init (a reload) finds these already set, to the same objects
        let _ = STDLIB_UUID.set(
            py,
            uuid_module.getattr("UUID")?.cast_into::<PyType>()?.unbind(),
        );
        let safe_uuid = uuid_module.getattr("SafeUUID")?;
        let _ = SAFE_UUID.set(py, safe_uuid.clone().cast_into::<PyType>()?.unbind());
        let _ = NEWOBJ_EX.set(py, py.import("copyreg")?.getattr("__newobj_ex__")?.unbind());

        m.add("__version__", env!("CARGO_PKG_VERSION"))?;
        m.add("SafeUUID", safe_uuid)?;
        // The uuid module's constants
        for (name, value) in [
            ("NAMESPACE_DNS", 0x6ba7b810_9dad_11d1_80b4_00c04fd430c8u128),
            ("NAMESPACE_URL", 0x6ba7b811_9dad_11d1_80b4_00c04fd430c8),
            ("NAMESPACE_OID", 0x6ba7b812_9dad_11d1_80b4_00c04fd430c8),
            ("NAMESPACE_X500", 0x6ba7b814_9dad_11d1_80b4_00c04fd430c8),
            ("NIL", 0),
            ("MAX", u128::MAX),
        ] {
            m.add(name, UUID::from(Uuid::from_u128(value)))?;
        }
        for (name, value) in [
            ("RESERVED_NCS", "reserved for NCS compatibility"),
            ("RFC_4122", "specified in RFC 4122"),
            ("RESERVED_MICROSOFT", "reserved for Microsoft compatibility"),
            ("RESERVED_FUTURE", "reserved for future definition"),
        ] {
            m.add(name, value)?;
        }
        Ok(())
    }

    #[pymethods]
    impl UUID {
        #[new]
        #[pyo3(signature = (hex=None, bytes=None, bytes_le=None, fields=None, int=None, version=None, *, is_safe=None))]
        #[allow(clippy::too_many_arguments)]
        fn new(
            py: Python,
            hex: Option<&Bound<PyString>>,
            bytes: Option<&Bound<PyBytes>>,
            bytes_le: Option<&Bound<PyBytes>>,
            fields: Option<&Bound<PyAny>>,
            int: Option<&Bound<PyAny>>,
            version: Option<&Bound<PyAny>>,
            is_safe: Option<&Bound<PyAny>>,
        ) -> PyResult<Self> {
            let value = match (hex, bytes, bytes_le, fields, int) {
                (Some(hex), None, None, None, None) => {
                    let badly_formed =
                        || PyValueError::new_err("badly formed hexadecimal UUID string");
                    // A string Python cannot encode as UTF-8 (a lone surrogate) is no UUID either
                    let hex = hex.to_str().map_err(|_| badly_formed())?;
                    // uuid.UUID also accepts the 32 digits without hyphens inside braces, which the uuid crate does
                    // not: unwrap those here.
                    let hex = match hex.strip_prefix('{').and_then(|h| h.strip_suffix('}')) {
                        Some(inner) if inner.len() == 32 => inner,
                        _ => hex,
                    };
                    Uuid::parse_str(hex).map_err(|_| badly_formed())?
                }
                (None, Some(bytes), None, None, None) => Builder::from_slice(bytes.as_bytes())
                    .map_err(|_| PyValueError::new_err("bytes is not a 16-char string"))?
                    .into_uuid(),
                (None, None, Some(bytes_le), None, None) => {
                    let mut b: [u8; 16] = bytes_le
                        .as_bytes()
                        .try_into()
                        .map_err(|_| PyValueError::new_err("bytes_le is not a 16-char string"))?;
                    // The first three fields little-endian to big-endian
                    b[0..4].reverse();
                    b[4..6].reverse();
                    b[6..8].reverse();
                    Uuid::from_bytes(b)
                }
                (None, None, None, Some(fields), None) => {
                    // Any sequence of six ints, as uuid.UUID takes, not only a tuple
                    let fields: Vec<Bound<PyAny>> = fields.extract()?;
                    if fields.len() != 6 {
                        return Err(PyValueError::new_err("fields is not a 6-tuple"));
                    }
                    let mut value = 0u128;
                    for (number, (field, bits)) in
                        fields.iter().zip([32, 16, 16, 8, 8, 48]).enumerate()
                    {
                        let message = format!(
                            "field {} out of range (need a {bits}-bit value)",
                            number + 1
                        );
                        value = value << bits | bounded(field, bits, &message)?;
                    }
                    Uuid::from_u128(value)
                }
                (None, None, None, None, Some(int)) => Uuid::from_u128(bounded(
                    int,
                    128,
                    "int is out of range (need a 128-bit value)",
                )?),
                _ => {
                    return Err(PyTypeError::new_err(
                        "one of the hex, bytes, bytes_le, fields, or int arguments must be given",
                    ));
                }
            };

            // As uuid.UUID does, the value's form is checked before the version: a version, whichever form the value
            // came in, overwrites the version bits and sets the variant to RFC 4122's.
            let version = match version {
                Some(version) => Some(in_range(
                    py,
                    version.extract::<i64>(),
                    "illegal version number",
                )?),
                None => None,
            };
            let version = match version {
                Some(1) => Some(Version::Mac),
                Some(2) => Some(Version::Dce),
                Some(3) => Some(Version::Md5),
                Some(4) => Some(Version::Random),
                Some(5) => Some(Version::Sha1),
                // 6 to 8 are RFC 9562's, which uuid.UUID accepts from Python 3.14
                Some(6) => Some(Version::SortMac),
                Some(7) => Some(Version::SortRand),
                Some(8) => Some(Version::Custom),
                None => None,
                Some(_) => return Err(PyValueError::new_err("illegal version number")),
            };
            let handle = match version {
                Some(v) => {
                    let mut builder = Builder::from_u128(value.as_u128());
                    builder.set_variant(Variant::RFC4122).set_version(v);
                    builder.into_uuid()
                }
                None => value,
            };

            // uuid.SafeUUID(is_safe) takes its members or their values, and raises ValueError for anything else
            let is_safe = match is_safe {
                None => Safety::Unknown,
                Some(is_safe) => {
                    let member = imported(py, &SAFE_UUID)?.bind(py).call1((is_safe,))?;
                    match member
                        .getattr(intern!(py, "name"))?
                        .extract::<String>()?
                        .as_str()
                    {
                        "safe" => Safety::Safe,
                        "unsafe" => Safety::Unsafe,
                        _ => Safety::Unknown,
                    }
                }
            };
            Ok(UUID { handle, is_safe })
        }

        #[getter]
        fn int(&self) -> u128 {
            self.handle.as_u128()
        }

        #[getter]
        fn bytes(&self) -> &[u8] {
            self.handle.as_bytes()
        }

        #[getter]
        fn bytes_le<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
            let mut b = *self.handle.as_bytes();
            // The first three fields big-endian to little-endian
            b[0..4].reverse();
            b[4..6].reverse();
            b[6..8].reverse();
            PyBytes::new(py, &b)
        }

        #[getter]
        fn hex(&self) -> String {
            simple_hex(self.handle)
        }

        #[getter]
        fn urn(&self) -> String {
            self.handle
                .urn()
                .encode_lower(&mut Uuid::encode_buffer())
                .to_string()
        }

        #[getter]
        fn version(&self) -> Option<usize> {
            // The version bits are only meaningful for RFC 4122/9562 UUIDs.
            match self.handle.get_variant() {
                Variant::RFC4122 => Some(self.handle.get_version_num()),
                _ => None,
            }
        }

        #[getter]
        fn variant(&self) -> Option<&'static str> {
            match self.handle.get_variant() {
                Variant::NCS => Some("reserved for NCS compatibility"),
                Variant::RFC4122 => Some("specified in RFC 4122"),
                Variant::Microsoft => Some("reserved for Microsoft compatibility"),
                Variant::Future => Some("reserved for future definition"),
                _ => None,
            }
        }

        #[getter]
        fn is_safe<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
            imported(py, &SAFE_UUID)?
                .bind(py)
                .getattr(self.is_safe.member_name())
        }

        #[getter]
        fn fields(&self) -> (u32, u16, u16, u8, u8, u64) {
            (
                self.time_low(),
                self.time_mid(),
                self.time_hi_version(),
                self.clock_seq_hi_variant(),
                self.clock_seq_low(),
                self.node(),
            )
        }

        #[getter]
        fn time_low(&self) -> u32 {
            (self.int() >> 96) as u32
        }

        #[getter]
        fn time_mid(&self) -> u16 {
            (self.int() >> 80 & 0xffff) as u16
        }

        #[getter]
        fn time_hi_version(&self) -> u16 {
            (self.int() >> 64 & 0xffff) as u16
        }

        #[getter]
        fn clock_seq_hi_variant(&self) -> u8 {
            (self.int() >> 56 & 0xff) as u8
        }

        #[getter]
        fn clock_seq_low(&self) -> u8 {
            (self.int() >> 48 & 0xff) as u8
        }

        #[getter]
        fn clock_seq(&self) -> u16 {
            u16::from(self.clock_seq_hi_variant() & 0x3f) << 8 | u16::from(self.clock_seq_low())
        }

        /// The timestamp, as uuid.UUID reads it from Python 3.14: for version 6 the 60-bit timestamp stored most
        /// significant bits first, for version 7 the Unix time in milliseconds, otherwise version 1's layout.
        #[getter]
        fn time(&self) -> u128 {
            let int = self.int();
            let time_hi = int >> 64 & 0x0fff;
            let time_mid = int >> 80 & 0xffff;
            let time_lo = int >> 96;
            match (self.handle.get_variant(), self.handle.get_version()) {
                (Variant::RFC4122, Some(Version::SortMac)) => {
                    time_lo << 28 | time_mid << 12 | time_hi
                }
                (Variant::RFC4122, Some(Version::SortRand)) => int >> 80,
                _ => time_hi << 48 | time_mid << 32 | time_lo,
            }
        }

        #[getter]
        fn node(&self) -> u64 {
            (self.int() & 0xffff_ffff_ffff) as u64
        }

        fn __str__(&self) -> String {
            self.handle
                .hyphenated()
                .encode_lower(&mut Uuid::encode_buffer())
                .to_string()
        }

        fn __repr__(slf: &Bound<'_, Self>) -> PyResult<String> {
            // The class's own name, as uuid.UUID's repr does for subclasses
            Ok(format!(
                "{}('{}')",
                slf.get_type().name()?,
                slf.borrow().__str__()
            ))
        }

        /// Compares by value with fastuuid's and the standard library's UUIDs alike; anything else is
        /// NotImplemented, so `==` is False and ordering raises TypeError, as for uuid.UUID.
        fn __richcmp__<'py>(
            &self,
            other: &Bound<'py, PyAny>,
            op: CompareOp,
        ) -> PyResult<Bound<'py, PyAny>> {
            let py = other.py();
            Ok(match uuid_value(other)? {
                Some(other) => PyBool::new(py, op.matches(self.handle.as_u128().cmp(&other)))
                    .to_owned()
                    .into_any(),
                None => py.NotImplemented().into_bound(py),
            })
        }

        /// `hash(self.int)`, as uuid.UUID hashes, so that equal UUIDs of either kind hash alike.
        fn __hash__(&self) -> isize {
            int_hash(self.handle.as_u128())
        }

        fn __int__(&self) -> u128 {
            self.int()
        }

        /// Pickle as a call to the class with the value as `int`. Every pickle protocol supports that (0 and 1
        /// cannot use `__getnewargs__`), and every fastuuid version loads it. A known `is_safe` goes as a keyword,
        /// through `copyreg.__newobj_ex__`. `__setstate__` and `__getnewargs__` stay, to load pickles made by
        /// earlier versions.
        fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
            let py = slf.py();
            let this = slf.borrow();
            let args = (
                None::<&str>,
                None::<&str>,
                None::<&str>,
                None::<&str>,
                this.handle.as_u128(),
            );
            if this.is_safe == Safety::Unknown {
                return (slf.get_type(), args).into_pyobject(py);
            }
            let kwargs = PyDict::new(py);
            kwargs.set_item("is_safe", this.is_safe(py)?)?;
            (
                imported(py, &NEWOBJ_EX)?.bind(py),
                (slf.get_type(), args, kwargs),
            )
                .into_pyobject(py)
        }

        pub fn __getstate__<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
            PyBytes::new(py, self.bytes())
        }

        pub fn __setstate__(&mut self, state: &Bound<PyBytes>) -> PyResult<()> {
            self.handle = Builder::from_slice(state.as_bytes())
                .map_err(|_| PyValueError::new_err("bytes is not a 16-char string"))?
                .into_uuid();
            Ok(())
        }

        #[allow(clippy::type_complexity)]
        pub fn __getnewargs__(
            &self,
        ) -> (
            Option<&str>,
            Option<&str>,
            Option<&str>,
            Option<&str>,
            Option<u128>,
            Option<u8>,
        ) {
            // hex, bytes, bytes_le, fields, int, version. The cheapest to compute valid call to new. The actual value
            // will be set by __setstate__ as part of unpickling.
            (None, None, None, None, Some(0u128), None)
        }

        pub fn __copy__(&self) -> Self {
            self.clone()
        }

        pub fn __deepcopy__(&self, _memo: &Bound<PyDict>) -> Self {
            // fast bitwise copy instead of python's pickling process
            self.clone()
        }
    }

    /// The namespace of a name-based UUID: a fastuuid or standard library UUID.
    fn namespace(namespace: &Bound<PyAny>) -> PyResult<Uuid> {
        uuid_value(namespace)?
            .map(Uuid::from_u128)
            .ok_or_else(|| PyTypeError::new_err("namespace must be a UUID"))
    }

    /// The name of a name-based UUID: `str`, encoded as UTF-8 as the uuid module does, or bytes-like.
    fn name<'a>(name: &'a Bound<PyAny>) -> PyResult<Cow<'a, [u8]>> {
        if let Ok(name) = name.cast::<PyString>() {
            return Ok(Cow::Owned(name.to_str()?.as_bytes().to_vec()));
        }
        if let Ok(name) = name.cast::<PyBytes>() {
            return Ok(Cow::Borrowed(name.as_bytes()));
        }
        Ok(Cow::Owned(PyBuffer::<u8>::get(name)?.to_vec(name.py())?))
    }

    /// Make a version 3 UUID from a namespace UUID and a name, hashed with MD5. `name` is `str` or bytes.
    #[pyfunction]
    fn uuid3(namespace: &Bound<PyAny>, name: &Bound<PyAny>) -> PyResult<UUID> {
        Ok(Uuid::new_v3(&self::namespace(namespace)?, &self::name(name)?).into())
    }

    /// Make a version 5 UUID from a namespace UUID and a name, hashed with SHA-1. `name` is `str` or bytes.
    #[pyfunction]
    fn uuid5(namespace: &Bound<PyAny>, name: &Bound<PyAny>) -> PyResult<UUID> {
        Ok(Uuid::new_v5(&self::namespace(namespace)?, &self::name(name)?).into())
    }

    /// Make a random version 4 UUID.
    #[pyfunction]
    fn uuid4() -> PyResult<UUID> {
        Ok(new_v4(os_random()?).into())
    }

    /// Make `n` random version 4 UUIDs, without holding the GIL while generating them.
    #[pyfunction]
    fn uuid4_bulk(py: Python, n: usize) -> PyResult<Vec<UUID>> {
        bulk(py, n, |random| new_v4(random).into())
    }

    /// Make `n` random version 4 UUIDs as 32-character lowercase hex strings without hyphens, without holding the
    /// GIL while generating them.
    #[pyfunction]
    fn uuid4_as_strings_bulk(py: Python, n: usize) -> PyResult<Vec<String>> {
        bulk(py, n, |random| simple_hex(new_v4(random)))
    }

    /// Make a version 1 UUID from the current time, a clock sequence and a node.
    ///
    /// Without `node`, uses `uuid.getnode()`: normally this machine's MAC address, which anyone seeing the UUID can
    /// read. `uuid_v1mc()` uses a random node instead. Without `clock_seq`, picks a random one.
    #[pyfunction]
    #[pyo3(signature = (node=None, clock_seq=None))]
    fn uuid1(
        py: Python,
        node: Option<&Bound<PyAny>>,
        clock_seq: Option<&Bound<PyAny>>,
    ) -> PyResult<UUID> {
        // As uuid.uuid1(): a node outside 48 bits is an error, not cut down to fit
        let node = match node {
            Some(node) => {
                Some(bounded(node, 48, "field 6 out of range (need a 48-bit value)")? as u64)
            }
            None => None,
        };
        let (node, clock_seq) = node_and_clock_seq(py, node, clock_seq)?;
        Ok(new_v1(clock_seq, &node).into())
    }

    /// Make a version 1 UUID with a random node (multicast bit set) instead of this machine's MAC address, like
    /// Postgres' uuid_generate_v1mc(): time-based without identifying the machine.
    // Further reading:
    //   - https://www.postgresql.org/docs/current/uuid-ossp.html
    //   - https://supabase.com/blog/choosing-a-postgres-primary-key#uuidv1
    #[pyfunction]
    fn uuid_v1mc() -> PyResult<UUID> {
        Ok(new_v1(random_clock_seq()?, &random_node_id()?).into())
    }

    /// Make a version 6 UUID: version 1's fields with the timestamp's most significant bits first, so UUIDs sort by
    /// creation time. Defaults as `uuid1()`: `node` from `uuid.getnode()`, a random `clock_seq`.
    #[pyfunction]
    #[pyo3(signature = (node=None, clock_seq=None))]
    fn uuid6(
        py: Python,
        node: Option<&Bound<PyAny>>,
        clock_seq: Option<&Bound<PyAny>>,
    ) -> PyResult<UUID> {
        // As uuid.uuid6(), unlike uuid1(): the node keeps its low 48 bits, whatever the int
        let node = match node {
            Some(node) => Some(masked(node, 0xFFFF_FFFF_FFFF)?),
            None => None,
        };
        let (node, clock_seq) = node_and_clock_seq(py, node, clock_seq)?;
        // The same never-repeating timestamp sequence as version 1, as CPython keeps one for version 6
        let ts = Timestamp::from_gregorian_time(next_v1_ticks(), clock_seq);
        Ok(Uuid::new_v6(ts, &node).into())
    }

    /// Make a time-ordered version 7 UUID. UUIDs from one process increase in creation order, across all threads.
    #[pyfunction]
    fn uuid7() -> PyResult<UUID> {
        Ok(new_v7(os_random()?).into())
    }

    /// Make `n` time-ordered version 7 UUIDs, without holding the GIL while generating them.
    #[pyfunction]
    fn uuid7_bulk(py: Python, n: usize) -> PyResult<Vec<UUID>> {
        bulk(py, n, |random| new_v7(random).into())
    }

    /// Make `n` time-ordered version 7 UUIDs as 32-character lowercase hex strings without hyphens, without holding
    /// the GIL while generating them.
    #[pyfunction]
    fn uuid7_as_strings_bulk(py: Python, n: usize) -> PyResult<Vec<String>> {
        bulk(py, n, |random| simple_hex(new_v7(random)))
    }

    /// Make a version 8 UUID from three custom blocks, as `uuid.uuid8()`: `a` fills the first 48 bits, `b` the next
    /// 12 and `c` the last 62, each masked to its width. A block not given is random.
    #[pyfunction]
    #[pyo3(signature = (a=None, b=None, c=None))]
    fn uuid8(
        a: Option<&Bound<PyAny>>,
        b: Option<&Bound<PyAny>>,
        c: Option<&Bound<PyAny>>,
    ) -> PyResult<UUID> {
        // Random bits for the blocks not given, from one call to the OS
        let random = if a.is_none() || b.is_none() || c.is_none() {
            u128::from_be_bytes(os_random()?)
        } else {
            0
        };
        // A given block is masked in Python, as uuid.uuid8() does, so any int is accepted (negative or wider than
        // the block); a missing one takes its bits from `random`.
        let block = |value: Option<&Bound<PyAny>>, mask: u64, shift: u32| -> PyResult<u128> {
            let bits = match value {
                Some(value) => masked(value, mask)?,
                None => (random >> shift) as u64 & mask,
            };
            Ok(u128::from(bits) << shift)
        };
        let int = block(a, 0xFFFF_FFFF_FFFF, 80)?
            | block(b, 0xFFF, 64)?
            | block(c, 0x3FFF_FFFF_FFFF_FFFF, 0)?;
        let mut builder = Builder::from_u128(int);
        builder
            .set_variant(Variant::RFC4122)
            .set_version(Version::Custom);
        Ok(builder.into_uuid().into())
    }
}
