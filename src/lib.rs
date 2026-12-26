use pyo3::class::basic::CompareOp;
use pyo3::exceptions::{
    PyBufferError, PyImportError, PyMemoryError, PyOSError, PyOverflowError, PyRuntimeError,
    PyTypeError, PyValueError,
};
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::type_object::PyTypeInfo;
use pyo3::types::{PyBool, PyByteArray, PyBytes, PyDict, PyInt, PyList, PyString, PyTuple, PyType};
use std::sync::OnceLock;
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU64, Ordering};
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
///
/// Not the uuid crate's `Timestamp::now(context)`: it panics when the clock reads before 1970, it does not keep the
/// timestamps of a process apart (its `ContextV1` varies the clock sequence instead, which a caller's fixed
/// `clock_seq` overrides), and that context is a process-wide counter that forked children continue.
fn next_v1_ticks() -> u64 {
    // A clock set before 1970 is still well after the Gregorian epoch of 1582, so count back from the offset rather
    // than failing: CPython's uuid1() works there too.
    let now = match SystemTime::now().duration_since(UNIX_EPOCH) {
        Ok(after) => GREGORIAN_TO_UNIX_TICKS + (after.as_nanos() / 100) as u64,
        Err(before) => {
            GREGORIAN_TO_UNIX_TICKS.saturating_sub((before.duration().as_nanos() / 100) as u64)
        }
    };
    advance_v1(&LAST_V1_TICKS, now)
}

/// Move `last_ticks` on to `now`, or one tick past it if `now` is not later, and return the new value. Separate
/// from the clock so that tests can drive it.
fn advance_v1(last_ticks: &AtomicU64, now: u64) -> u64 {
    // Ticks fit 60 bits for thousands of years yet, so adding one cannot overflow 64
    advance(last_ticks, |last| now.max(last + 1))
}

/// Replace the value of `atomic` with `next` applied to it, and return the new value. A compare-and-swap loop: if
/// another thread changed the value since it was read, read it again and retry, so that threads racing here each get
/// their own value. Relaxed: the value is the only data shared.
fn advance(atomic: &AtomicU64, next: impl Fn(u64) -> u64) -> u64 {
    let mut last = atomic.load(Ordering::Relaxed);
    loop {
        let value = next(last);
        match atomic.compare_exchange_weak(last, value, Ordering::Relaxed, Ordering::Relaxed) {
            Ok(_) => return value,
            Err(current) => last = current,
        }
    }
}

/// The timestamp of the next version 1 or 6 UUID, with its 14-bit clock sequence.
fn next_v1_timestamp(clock_seq: u16) -> Timestamp {
    Timestamp::from_gregorian_time(next_v1_ticks(), clock_seq)
}

/// A random 14-bit clock sequence, new for every call, as CPython's `uuid.uuid1()` picks one. A process-wide counter
/// would be copied into forked children, which would then continue the parent's sequence.
fn random_clock_seq() -> PyResult<u16> {
    Ok(u16::from_be_bytes(os_random::<2>()?) & 0x3FFF)
}

/// A random clock sequence and a random node, from one call to the OS. The node has the multicast bit (the least
/// significant bit of the first octet) set, as RFC 9562 section 6.10 asks of a node that is not a real MAC address.
fn random_clock_seq_and_node() -> PyResult<(u16, [u8; 6])> {
    let [seq_hi, seq_lo, n0, n1, n2, n3, n4, n5] = os_random::<8>()?;
    let clock_seq = u16::from_be_bytes([seq_hi, seq_lo]) & 0x3FFF;
    Ok((clock_seq, [n0 | 0x01, n1, n2, n3, n4, n5]))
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

/// The clock sequence of a version 1 or 6 UUID: a given one keeps its low 14 bits, as in the `uuid` module; a
/// missing one is random.
fn clock_seq_or_random(clock_seq: Option<&Bound<PyAny>>) -> PyResult<u16> {
    match clock_seq {
        Some(clock_seq) => Ok(masked(clock_seq, 0x3FFF)? as u16),
        None => random_clock_seq(),
    }
}

// ---------------------------------------------------------------------------------------------------------------
// Version 7: Unix time in milliseconds, a counter, random bits
// ---------------------------------------------------------------------------------------------------------------

/// The millisecond and counter of the last version 7 UUID, as `millis << 16 | counter`. One per process, shared by
/// every thread, so that version 7 UUIDs from the process increase in the order they are made.
///
/// An atomic rather than a lock: a lock taken while another thread forks stays taken in the child, whose next
/// uuid7() would then wait forever.
///
/// For that reason, not the uuid crate's `Uuid::now_v7()`, whose shared `ContextV7` sits behind a `Mutex`. It also
/// panics when the clock reads before 1970, and takes random bytes for each UUID itself, where the bulk functions
/// fetch them from the OS a chunk at a time.
static LAST_V7: AtomicU64 = AtomicU64::new(V7_UNSET);
/// No version 7 UUID made yet. Not a state that can occur before the year 10889.
const V7_UNSET: u64 = u64::MAX;

/// Milliseconds since the Unix epoch, in the 48 bits version 7 has for them. A clock before 1970 gives 0: version 7
/// has no way to write an earlier time, and the counter then still keeps UUIDs in order.
fn unix_millis() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |since| since.as_millis() as u64)
        & 0xFFFF_FFFF_FFFF
}

/// The bulk functions read the clock for version 7 once every this many UUIDs rather than for each, which made reading
/// it a third of their cost. Making 64 takes a few microseconds, far below the millisecond the timestamp counts, and
/// `LAST_V7` still puts each UUID after every one made before it.
const V7_BULK_CLOCK_EVERY: usize = 64;

/// The clock for one bulk call's version 7 UUIDs: `unix_millis()`, read again every `V7_BULK_CLOCK_EVERY` calls.
#[derive(Default)]
struct BulkMillis {
    calls: std::cell::Cell<usize>,
    millis: std::cell::Cell<u64>,
}

impl BulkMillis {
    fn now(&self) -> u64 {
        let calls = self.calls.get();
        if calls.is_multiple_of(V7_BULK_CLOCK_EVERY) {
            self.millis.set(unix_millis());
        }
        self.calls.set(calls + 1);
        self.millis.get()
    }
}

/// Move `last_state` on to the millisecond and counter of the next version 7 UUID, and return them as
/// `millis << 16 | counter`. RFC 9562 section 6.2's method 1 ("fixed bit-length dedicated counter"), with a 16-bit
/// counter:
/// - In a new millisecond the counter starts at `seed`, a random value below 2^15: random so that it does not reveal
///   how many UUIDs were made, and below 2^15 so that at least 32768 follow before it runs out.
/// - Within the same millisecond, or if the clock went back, the counter goes up by one.
/// - When the counter runs out, adding one carries into the millisecond: the timestamp moves a millisecond ahead of
///   the clock until the clock catches up, so the order still holds.
fn advance_v7(last_state: &AtomicU64, millis: u64, seed: u16) -> u64 {
    let now = millis << 16 | u64::from(seed & 0x7FFF);
    advance(last_state, |last| {
        if last == V7_UNSET || now >> 16 > last >> 16 {
            now
        } else {
            last.wrapping_add(1)
        }
    })
}

/// Make a version 7 UUID at `millis` from 16 random bytes: 15 bits seed the counter if a new millisecond starts, and
/// 58 fill the end of the UUID. RFC 9562's layout: 48 bits of milliseconds, the version, `rand_a` (12 bits), the
/// variant and `rand_b` (62 bits). The 16-bit counter fills `rand_a` and continues into the first 4 bits of `rand_b`.
fn new_v7(random: [u8; 16], millis: u64) -> Uuid {
    let random = u128::from_be_bytes(random);
    let state = advance_v7(&LAST_V7, millis, (random >> 112) as u16);
    let millis = u128::from(state >> 16);
    let counter = u128::from(state & 0xFFFF);
    with_version(
        millis << 80 | (counter >> 4) << 64 | (counter & 0xF) << 58 | random & ((1 << 58) - 1),
        7,
    )
}

/// `int` with the version bits set to `version` and the variant to RFC 9562's, as `uuid.UUID(..., version=)` sets
/// them.
fn with_version(int: u128, version: u8) -> Uuid {
    Uuid::from_u128(int & !(0xF << 76 | 0b11 << 62) | u128::from(version) << 76 | 0b10 << 62)
}

/// Make a version 4 UUID from 16 random bytes.
fn new_v4(random: [u8; 16]) -> Uuid {
    Builder::from_random_bytes(random).into_uuid()
}

/// Make a version 8 UUID from `int`: the uuid crate sets the version to 8 and the variant to RFC 9562's. Not the
/// crate's `Uuid::new_v8`, which does the same but needs its `v8` feature enabled in Cargo.toml.
fn new_v8(int: u128) -> Uuid {
    Builder::from_custom_bytes(int.to_be_bytes()).into_uuid()
}

// ---------------------------------------------------------------------------------------------------------------
// Randomness, arguments, bulk
// ---------------------------------------------------------------------------------------------------------------

/// Random bytes from the operating system (getrandom). Not from a user-space generator such as rand's ThreadRng (the
/// uuid crate's `rng-rand` feature): from rand 0.9 that is not reseeded after fork(), so a forked child
/// (multiprocessing, gunicorn, celery) would repeat its parent's values. Called directly rather than through the uuid
/// crate's `rng` feature, so that the bulk functions can fetch many UUIDs' bytes in one call, and a failure is an
/// `OSError`, not a panic, which Python would see as a `BaseException`.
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

/// A list of `n` objects made by `make` from 16 random bytes each.
///
/// Every allocation can fail without crashing: the list is made first at its full length (`MemoryError` if Python
/// cannot), then filled, and each object `make` makes can fail with `MemoryError` too, which drops what was made.
/// Objects go straight into the list, with no intermediate Rust copy of them all. The random bytes come from the OS
/// a chunk at a time (detached from the interpreter on free-threaded Python only), and Ctrl-C is checked between
/// chunks.
fn bulk<'py>(
    py: Python<'py>,
    n: usize,
    make: impl Fn(Python<'py>, [u8; 16]) -> PyResult<Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyList>> {
    let length = isize::try_from(n)
        .map_err(|_| PyMemoryError::new_err(format!("cannot make {n} UUIDs at once")))?;
    // SAFETY: PyList_New returns a new reference to a list, or NULL with an exception set; from_owned_ptr_or_err
    // takes either.
    let list = unsafe {
        Bound::from_owned_ptr_or_err(py, ffi::PyList_New(length))?.cast_into_unchecked::<PyList>()
    };
    // The garbage collector tracks the list from the start, so Python code can reach it through gc.get_objects()
    // before it is returned, and Python code runs while it is filled: another thread on free-threaded Python, a
    // signal handler, a GC callback. An empty (NULL) slot would crash that code, so every slot holds
    // None before anything else runs. Nothing in this loop lets other Python code run.
    for index in 0..length {
        // SAFETY: index is within the list's length and its slot is empty; SET_ITEM takes over the new reference
        unsafe { ffi::PyList_SET_ITEM(list.as_ptr(), index, py.None().into_ptr()) };
    }
    let mut random = vec![[0u8; 16]; n.min(BULK_CHUNK)];
    let mut index = 0;
    while index < n {
        let chunk = &mut random[..(n - index).min(BULK_CHUNK)];
        // With the GIL, the GIL is kept: reading 16 KiB from the OS takes microseconds, while giving the GIL up for
        // each chunk made a call wait for it back about a thousand times per million UUIDs, up to 5 ms each time
        // when another thread was busy (18 times slower). Free-threaded Python detaches, so that a stop-the-world
        // pause, such as a collection started by another thread, need not wait for the system call.
        #[cfg(Py_GIL_DISABLED)]
        py.detach(|| fill_random(chunk.as_flattened_mut()))?;
        #[cfg(not(Py_GIL_DISABLED))]
        fill_random(chunk.as_flattened_mut())?;
        for bytes in chunk.iter() {
            list.set_item(index, make(py, *bytes)?)?;
            index += 1;
        }
        py.check_signals()?;
    }
    Ok(list)
}

/// A new `UUID` object, or `MemoryError`.
fn uuid_object(py: Python<'_>, uuid: Uuid) -> PyResult<Bound<'_, PyAny>> {
    Ok(Bound::new(py, UUID::from(uuid))?.into_any())
}

/// A new `str` of the lowercase hex digits of `uuid` without hyphens, or `MemoryError`.
fn hex_object(py: Python<'_>, uuid: Uuid) -> PyResult<Bound<'_, PyAny>> {
    Ok(ascii_object(
        py,
        uuid.simple()
            .encode_lower(&mut Uuid::encode_buffer())
            .as_bytes(),
    )?
    .into_any())
}

/// A new `str` of `text`, or `MemoryError`. Made straight from the text, which the UUID's string forms are formatted
/// into on the stack: going through a Rust `String` first, as returning one from a method does, added a heap
/// allocation that doubled the time of `str(u)`.
fn ascii_object<'py>(py: Python<'py>, text: &[u8]) -> PyResult<Bound<'py, PyString>> {
    // SAFETY: the call reads `text` as UTF-8 of the length given (raising for anything else), and returns a new
    // reference to a str, or NULL with an exception set (PyString::new would panic on NULL)
    unsafe {
        Ok(Bound::from_owned_ptr_or_err(
            py,
            ffi::PyUnicode_FromStringAndSize(text.as_ptr().cast(), text.len() as isize),
        )?
        .cast_into_unchecked())
    }
}

/// An int argument that must fit `T`, reported as `uuid.UUID` reports one out of range: a `ValueError` with
/// `message`. The argument becomes an int first (`operator.index`), and any error doing so passes through as it is:
/// a `TypeError` for what is not an int, or whatever an `__index__` method raised. Converting that int can then only
/// fail because it does not fit.
fn in_range<'py, T>(
    value: &Bound<'py, PyAny>,
    extract: impl FnOnce(&Bound<'py, PyAny>) -> PyResult<T>,
    message: &str,
) -> PyResult<T> {
    // SAFETY: PyNumber_Index returns a new reference, or NULL with an exception set
    let int =
        unsafe { Bound::from_owned_ptr_or_err(value.py(), ffi::PyNumber_Index(value.as_ptr()))? };
    extract(&int).map_err(|_| PyValueError::new_err(message.to_owned()))
}

/// An int argument of at most `bits` bits, or `ValueError(message)`.
fn bounded(value: &Bound<PyAny>, bits: u32, message: &str) -> PyResult<u128> {
    let value = in_range(value, |int| int.extract::<u128>(), message)?;
    if bits < 128 && value >> bits != 0 {
        return Err(PyValueError::new_err(message.to_owned()));
    }
    Ok(value)
}

/// The fields of `UUID(fields=...)`: their widths, and uuid.UUID's message for a value outside one.
const FIELDS: [(u32, &str); 6] = [
    (32, "field 1 out of range (need a 32-bit value)"),
    (16, "field 2 out of range (need a 16-bit value)"),
    (16, "field 3 out of range (need a 16-bit value)"),
    (8, "field 4 out of range (need an 8-bit value)"),
    (8, "field 5 out of range (need an 8-bit value)"),
    (48, "field 6 out of range (need a 48-bit value)"),
];

/// `value & mask` computed in Python, so that any int is accepted, negative or wider than the mask, as the `uuid`
/// module masks `clock_seq`, `uuid6()`'s node and `uuid8()`'s blocks.
fn masked(value: &Bound<PyAny>, mask: u64) -> PyResult<u64> {
    value.bitand(mask)?.extract::<u64>()
}

// ---------------------------------------------------------------------------------------------------------------
// The standard library objects and attribute names fastuuid uses, looked up once when it is imported
// ---------------------------------------------------------------------------------------------------------------

/// Interned attribute names, for what `intern!` would do on first use: see `IMPORTS`.
struct Names {
    int: Py<PyString>,
    bytes: Py<PyString>,
    name: Py<PyString>,
    eq: Py<PyString>,
    init: Py<PyString>,
    getstate: Py<PyString>,
    getnewargs_ex: Py<PyString>,
    getnewargs: Py<PyString>,
    dict: Py<PyString>,
    reduce_ex: Py<PyString>,
}

struct Imports {
    names: Names,
    /// `uuid.UUID`
    stdlib_uuid: Py<PyType>,
    /// `uuid.SafeUUID`
    safe_uuid: Py<PyType>,
    /// `uuid.RESERVED_NCS`, `RFC_4122`, `RESERVED_MICROSOFT` and `RESERVED_FUTURE`: the very strings, so that
    /// `u.variant is uuid.RFC_4122` holds, as it does for `uuid.UUID`
    variants: [Py<PyAny>; 4],
    /// `copyreg.__newobj__` and `copyreg.__newobj_ex__`, for pickling
    newobj: Py<PyAny>,
    newobj_ex: Py<PyAny>,
    /// `copyreg.dispatch_table` (the dict itself, which `copyreg.pickle()` adds to), for copying subclass instances
    dispatch_table: Py<PyDict>,
}

// Filled by the module's init, never on a call. PyO3's once-cells (`PyOnceLock`, and so `intern!`) detach from the
// interpreter while they are filled: a fork by another thread then leaves the cell half-filled in the child, which
// would wait for it forever. So no `intern!` (clippy.toml), and the init also fills PyO3's own cells that our calls
// reach (those for UUID's type and freelist by making the constants).
static IMPORTS: PyOnceLock<Imports> = PyOnceLock::new();

fn imports(py: Python<'_>) -> PyResult<&Imports> {
    IMPORTS
        .get(py)
        .ok_or_else(|| PyRuntimeError::new_err("fastuuid was not initialised"))
}

/// The ID of the interpreter that imported fastuuid first; IDs are not used twice.
static INTERPRETER: AtomicI64 = AtomicI64::new(NO_INTERPRETER);
const NO_INTERPRETER: i64 = -1;

/// `ImportError` in any interpreter but the first to import fastuuid. The statics, `IMPORTS` and UUID's type among
/// them, hold that one's objects: in another, comparing with its `uuid.UUID` gave wrong results. PyO3 checks this for
/// submodules only, and CPython (from 3.12) refuses only subinterpreters with their own GIL.
fn refuse_other_interpreters() -> PyResult<()> {
    // SAFETY: called from the module's init, so attached to an interpreter
    let current = unsafe { ffi::PyInterpreterState_GetID(ffi::PyInterpreterState_Get()) };
    match INTERPRETER.compare_exchange(
        NO_INTERPRETER,
        current,
        Ordering::Relaxed,
        Ordering::Relaxed,
    ) {
        Err(first) if first != current => Err(PyImportError::new_err(
            "fastuuid does not support subinterpreters: another interpreter in this process has imported it",
        )),
        _ => Ok(()),
    }
}

/// The value of `other` if it is a UUID, fastuuid's or the standard library's (or a subclass of either).
fn uuid_value(other: &Bound<PyAny>) -> PyResult<Option<u128>> {
    if let Ok(other) = other.cast::<UUID>() {
        return Ok(Some(other.get().int()));
    }
    let py = other.py();
    if other.is_instance(imports(py)?.stdlib_uuid.bind(py))? {
        // Something that only claims to be a uuid.UUID, such as Mock(spec=uuid.UUID), may have an `int` that is no
        // 128-bit int: not a UUID then
        let int = other.getattr(&imports(py)?.names.int)?;
        // Checked by type first: a MagicMock has an `__index__`, which would read as 1
        if !int.is_instance_of::<PyInt>() {
            return Ok(None);
        }
        return int.extract::<u128>().map(Some).or_else(|err| {
            let not_128_bits = err.is_instance_of::<PyTypeError>(py)
                || err.is_instance_of::<PyOverflowError>(py)
                || err.is_instance_of::<PyValueError>(py); // a negative int, from Python 3.14
            if not_128_bits { Ok(None) } else { Err(err) }
        });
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
//
// `frozen`: no `&mut self`, so no borrow flag to check on every call. A thread mutating a UUID that another was
// reading made those calls fail with PanicException. The value is two atomics only so that `__setstate__` can still
// load pickles made by fastuuid 0.14 and earlier, which set it after making the object; see there.
#[cfg_attr(
    not(Py_GIL_DISABLED),
    pyclass(module = "fastuuid", subclass, weakref, frozen, freelist = 1000)
)]
#[cfg_attr(
    Py_GIL_DISABLED,
    pyclass(module = "fastuuid", subclass, weakref, frozen)
)]
/// A UUID, with the same constructor, properties and comparisons as `uuid.UUID`, though not a subclass of it. It
/// equals, sorts and hashes with a `uuid.UUID` of the same value. Immutable, as `uuid.UUID` is.
///
/// Give exactly one of `hex`, `bytes`, `bytes_le`, `fields` or `int`; `version` then sets the version and variant.
#[allow(clippy::upper_case_acronyms)]
struct UUID {
    high: AtomicU64,
    low: AtomicU64,
    is_safe: Safety,
    /// Made as pickles from fastuuid 0.14 make it, `UUID(None, None, None, None, 0, None)`, and not yet given its
    /// value by `__setstate__`.
    awaiting_state: AtomicBool,
}

impl From<Uuid> for UUID {
    fn from(uuid: Uuid) -> Self {
        UUID::new_value(uuid, Safety::Unknown, false)
    }
}

impl UUID {
    fn new_value(uuid: Uuid, is_safe: Safety, awaiting_state: bool) -> Self {
        let (high, low) = uuid.as_u64_pair();
        UUID {
            high: AtomicU64::new(high),
            low: AtomicU64::new(low),
            is_safe,
            awaiting_state: AtomicBool::new(awaiting_state),
        }
    }

    /// The value. Relaxed loads, plain loads on every platform fastuuid is built for: the value changes only in
    /// `__setstate__`, while the unpickler that made the object still has it to itself.
    fn handle(&self) -> Uuid {
        Uuid::from_u64_pair(
            self.high.load(Ordering::Relaxed),
            self.low.load(Ordering::Relaxed),
        )
    }

    fn int(&self) -> u128 {
        self.handle().as_u128()
    }
}

/// Whether `slf` is a subclass instance rather than a `fastuuid.UUID` itself.
fn is_subclass_instance(slf: &Bound<'_, UUID>) -> bool {
    !slf.get_type().is(slf.py().get_type::<UUID>())
}

/// The state a subclass instance adds: what its `__getstate__` gives, by default `object.__getstate__`'s `__dict__`,
/// `__slots__` values, or None. A `fastuuid.UUID` itself has none.
fn subclass_state<'py>(slf: &Bound<'py, UUID>) -> PyResult<Bound<'py, PyAny>> {
    let py = slf.py();
    if !is_subclass_instance(slf) {
        return Ok(py.None().into_bound(py));
    }
    slf.call_method0(&imports(py)?.names.getstate)
}

/// The `tp_alloc` UUID's type had before `alloc_untracked` replaced it.
static TYPE_ALLOC: OnceLock<ffi::allocfunc> = OnceLock::new();

/// Stop the garbage collector from tracking new `UUID` objects, as it did not track fastuuid 0.14's: tracked, a
/// million live UUIDs made each full collection walk them all. Every way of making one allocates through the type's
/// `tp_alloc`, so that is wrapped, once per process: a later call does not wrap the wrapper.
fn untrack_new_uuids(uuid_type: &Bound<'_, PyType>) {
    let uuid_type = uuid_type.as_type_ptr();
    // SAFETY: a valid type object, written by the first call only, from the module's first init, before any other code
    // has the type, so nothing allocates meanwhile. TYPE_ALLOC is set before the slot calls alloc_untracked.
    unsafe {
        if let Some(alloc) = (*uuid_type).tp_alloc
            && TYPE_ALLOC.set(alloc).is_ok()
        {
            (*uuid_type).tp_alloc = Some(alloc_untracked);
            // Its own tp_free, so that CPython refuses to change an instance's `__class__` to a subclass, which would
            // leave an untracked subclass instance. With the GIL, PyO3's freelist gives the type its own already.
            #[cfg(Py_GIL_DISABLED)]
            {
                (*uuid_type).tp_free = Some(free);
            }
        }
    }
}

/// UUID's `tp_free` on free-threaded Python: see `untrack_new_uuids`.
#[cfg(Py_GIL_DISABLED)]
unsafe extern "C" fn free(object: *mut std::ffi::c_void) {
    // SAFETY: the type's tp_dealloc passes the object it is done with, which its tp_alloc allocated for the collector
    unsafe { ffi::PyObject_GC_Del(object) }
}

/// UUID's `tp_alloc`: the original one, then, for an exact `UUID`, `PyObject_GC_UnTrack`. A Python subclass gets
/// `PyType_GenericAlloc` from CPython and stays tracked; the check is for a C subclass, which would inherit this.
unsafe extern "C" fn alloc_untracked(
    subtype: *mut ffi::PyTypeObject,
    nitems: ffi::Py_ssize_t,
) -> *mut ffi::PyObject {
    let alloc = TYPE_ALLOC
        .get()
        .copied()
        .unwrap_or(ffi::PyType_GenericAlloc);
    // SAFETY: CPython and PyO3 call tp_alloc attached to the interpreter, with a valid type, and the original takes
    // the same arguments. The object is new, so only this thread has it. An exact UUID refers to no Python object but
    // its type, so it can be part of no cycle the collector must break. UnTrack does nothing to an untracked object,
    // as one from PyO3's freelist is, and as PyO3's dealloc relies on when it untracks one again.
    unsafe {
        let object = alloc(subtype, nitems);
        if !object.is_null() && subtype == UUID::type_object_raw(Python::assume_attached()) {
            ffi::PyObject_GC_UnTrack(object.cast());
        }
        object
    }
}

/// `UUID.__setattr__` and `UUID.__delattr__`: no attribute can be set, on subclasses too, as for `uuid.UUID`, or
/// deleted, which `uuid.UUID` does not prevent.
///
/// Set on the class by the module's init, not in `#[pymethods]`, which would fill the C slot `tp_setattro`: CPython
/// 3.11 and 3.12 refuse `object.__setattr__` on an object whose class fills that slot in C, so a subclass could not
/// set its attributes past this, as subclasses of `uuid.UUID` do. A builtin function does not bind to the instance,
/// so these get only the name (and value), which they ignore.
fn forbid_attribute_changes(uuid_type: &Bound<'_, PyType>) -> PyResult<()> {
    #[pyfunction]
    #[pyo3(name = "__setattr__", signature = (*_args))]
    fn set_attribute(_args: &Bound<'_, PyTuple>) -> PyResult<()> {
        Err(PyTypeError::new_err("UUID objects are immutable"))
    }

    #[pyfunction]
    #[pyo3(name = "__delattr__", signature = (*_args))]
    fn delete_attribute(_args: &Bound<'_, PyTuple>) -> PyResult<()> {
        Err(PyTypeError::new_err("UUID objects are immutable"))
    }

    let py = uuid_type.py();
    uuid_type.setattr("__setattr__", wrap_pyfunction!(set_attribute, py)?)?;
    uuid_type.setattr("__delattr__", wrap_pyfunction!(delete_attribute, py)?)
}

/// fastuuid: a fast replacement for most of Python's `uuid` module, in Rust.
// No GIL needed: UUID is frozen; its one change, __setstate__ on a new object, goes through atomics.
#[pymodule(gil_used = false)]
mod fastuuid {
    use super::*;

    // Defined above, outside this module: see the comment there.
    #[pymodule_export]
    use super::UUID;

    #[pymodule_init]
    fn init(m: &Bound<'_, PyModule>) -> PyResult<()> {
        // First, before anything is stored for the process
        refuse_other_interpreters()?;
        let py = m.py();
        // PyO3's own cells (see IMPORTS): the one for PanicException, which every PyErr::fetch looks at, and the one
        // for int conversions of u128 (Python 3.14 on). Two more are filled below, once UUID works.
        py.get_type::<pyo3::panic::PanicException>();
        u128::MAX.into_pyobject(py)?;
        // Where the getrandom system call is missing, the getrandom crate opens /dev/urandom on first use, behind a
        // lock that a fork can catch if the thread is detached, as `bulk` is on free-threaded Python only. An error
        // is left for the call that needs the bytes.
        #[cfg(Py_GIL_DISABLED)]
        let _ = os_random::<1>();
        let uuid_module = py.import("uuid")?;
        let copyreg = py.import("copyreg")?;
        let variant = |name| uuid_module.getattr(name).map(Bound::unbind);
        let intern = |name| PyString::intern(py, name).unbind();
        let imported = Imports {
            names: Names {
                int: intern("int"),
                bytes: intern("bytes"),
                name: intern("name"),
                eq: intern("__eq__"),
                init: intern("__init__"),
                getstate: intern("__getstate__"),
                getnewargs_ex: intern("__getnewargs_ex__"),
                getnewargs: intern("__getnewargs__"),
                dict: intern("__dict__"),
                reduce_ex: intern("__reduce_ex__"),
            },
            stdlib_uuid: uuid_module.getattr("UUID")?.cast_into::<PyType>()?.unbind(),
            safe_uuid: uuid_module
                .getattr("SafeUUID")?
                .cast_into::<PyType>()?
                .unbind(),
            variants: [
                variant("RESERVED_NCS")?,
                variant("RFC_4122")?,
                variant("RESERVED_MICROSOFT")?,
                variant("RESERVED_FUTURE")?,
            ],
            newobj: copyreg.getattr("__newobj__")?.unbind(),
            newobj_ex: copyreg.getattr("__newobj_ex__")?.unbind(),
            dispatch_table: copyreg
                .getattr("dispatch_table")?
                .cast_into::<PyDict>()?
                .unbind(),
        };
        // Imported now, so that copying a subclass instance does not import it for the first time
        py.import("copy")?;
        // A second init (a reload) finds them already set, to the same objects
        let _ = IMPORTS.set(py, imported);
        // Changes to the class, safe to make again, so that an import after a failed one still makes them all. Before
        // the constants are made, so that they are untracked as every UUID is.
        let uuid_type = py.get_type::<UUID>();
        untrack_new_uuids(&uuid_type);
        forbid_attribute_changes(&uuid_type)?;
        // An argument of the wrong type, for the last two cells: the name `add_note`, with which PyO3 notes the
        // argument's name on the error, and the `Once` it passes when it first makes such an error's object
        let _ = uuid_type.call1((0,));
        let imported = imports(py)?;

        m.add("__version__", env!("CARGO_PKG_VERSION"))?;
        m.add("SafeUUID", imported.safe_uuid.bind(py))?;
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
            "RESERVED_NCS",
            "RFC_4122",
            "RESERVED_MICROSOFT",
            "RESERVED_FUTURE",
        ]
        .into_iter()
        .zip(&imported.variants)
        {
            m.add(name, value.bind(py))?;
        }
        Ok(())
    }

    #[pymethods]
    impl UUID {
        // `version` is the sixth positional argument, as in uuid.UUID, and `is_safe` a keyword, but both are taken
        // through `*positional` and `**keywords`, so that the call pickles from fastuuid 0.14 and earlier make, six
        // positional arguments `(None, None, None, None, 0, None)` and no keywords, can be told from any other, even
        // one passing `version=None` or `is_safe=None`: see `awaiting_state`. It is also faster than PyO3 parsing
        // `version` and `is_safe` as keyword-only parameters, by about 10ns a call.
        #[new]
        #[pyo3(
            signature = (hex=None, bytes=None, bytes_le=None, fields=None, int=None, *positional, **keywords),
            text_signature = "(hex=None, bytes=None, bytes_le=None, fields=None, int=None, version=None, *, is_safe=None)"
        )]
        #[allow(clippy::too_many_arguments)]
        fn new(
            py: Python,
            hex: Option<&Bound<PyString>>,
            bytes: Option<&Bound<PyBytes>>,
            bytes_le: Option<&Bound<PyBytes>>,
            fields: Option<&Bound<PyAny>>,
            int: Option<&Bound<PyAny>>,
            positional: &Bound<PyTuple>,
            keywords: Option<&Bound<PyDict>>,
        ) -> PyResult<Self> {
            let mut version_keyword = None;
            let mut is_safe = None;
            if let Some(keywords) = keywords {
                for (name, value) in keywords.iter() {
                    match name.cast::<PyString>()?.to_str()? {
                        "version" => version_keyword = Some(value),
                        "is_safe" => is_safe = Some(value),
                        other => {
                            return Err(PyTypeError::new_err(format!(
                                "UUID() got an unexpected keyword argument '{other}'"
                            )));
                        }
                    }
                }
            }
            let (version, old_pickle) = match (positional.len(), version_keyword) {
                (0, version) => (version, false),
                (1, None) => {
                    let version = positional.get_item(0)?;
                    let old_pickle = version.is_none()
                        && keywords.is_none_or(|keywords| keywords.is_empty())
                        && hex.is_none()
                        && bytes.is_none()
                        && bytes_le.is_none()
                        && fields.is_none()
                        && int.is_some_and(|int| {
                            int.is_exact_instance_of::<PyInt>() && int.eq(0).unwrap_or(false)
                        });
                    (Some(version), old_pickle)
                }
                (1, Some(_)) => {
                    return Err(PyTypeError::new_err(
                        "UUID() got multiple values for argument 'version'",
                    ));
                }
                (count, _) => {
                    return Err(PyTypeError::new_err(format!(
                        "UUID() takes at most 6 positional arguments ({} given)",
                        count + 5
                    )));
                }
            };
            let version = version.filter(|version| !version.is_none());
            let value = match (hex, bytes, bytes_le, fields, int) {
                (Some(hex), None, None, None, None) => {
                    let badly_formed =
                        || PyValueError::new_err("badly formed hexadecimal UUID string");
                    // A string Python cannot encode as UTF-8 (a lone surrogate) is no UUID either
                    let hex = hex.to_str().map_err(|_| badly_formed())?;
                    // uuid.UUID also accepts the 32 digits without hyphens inside braces or after "urn:uuid:", which
                    // the uuid crate does not: unwrap those here.
                    let unwrapped = hex
                        .strip_prefix('{')
                        .and_then(|h| h.strip_suffix('}'))
                        .or_else(|| {
                            hex.get(..9)
                                .filter(|prefix| prefix.eq_ignore_ascii_case("urn:uuid:"))
                                .map(|_| &hex[9..])
                        });
                    let hex = match unwrapped {
                        Some(inner) if inner.len() == 32 => inner,
                        _ => hex,
                    };
                    Uuid::parse_str(hex).map_err(|_| badly_formed())?
                }
                (None, Some(bytes), None, None, None) => Builder::from_slice(bytes.as_bytes())
                    .map_err(|_| PyValueError::new_err("bytes is not a 16-char string"))?
                    .into_uuid(),
                (None, None, Some(bytes_le), None, None) => Uuid::from_bytes_le(
                    bytes_le
                        .as_bytes()
                        .try_into()
                        .map_err(|_| PyValueError::new_err("bytes_le is not a 16-char string"))?,
                ),
                (None, None, None, Some(fields), None) => {
                    // Any sequence of six ints, as uuid.UUID takes, not only a tuple. Its length first, as
                    // uuid.UUID checks it, before reading any of a sequence that may be huge.
                    if fields.len()? != 6 {
                        return Err(PyValueError::new_err("fields is not a 6-tuple"));
                    }
                    let mut items = fields.try_iter()?;
                    let mut value = 0u128;
                    for (bits, message) in FIELDS {
                        let field = items
                            .next()
                            .ok_or_else(|| PyValueError::new_err("fields is not a 6-tuple"))??;
                        value = value << bits | bounded(&field, bits, message)?;
                    }
                    if items.next().is_some() {
                        return Err(PyValueError::new_err(
                            "too many values to unpack (expected 6)",
                        ));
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
            // came in, overwrites the version bits and sets the variant to RFC 4122's. 6 to 8 are RFC 9562's, which
            // uuid.UUID accepts from Python 3.14.
            let handle = match version {
                None => value,
                Some(version) => {
                    let illegal = "illegal version number";
                    match in_range(&version, |int| int.extract::<u8>(), illegal)? {
                        version @ 1..=8 => with_version(value.as_u128(), version),
                        _ => return Err(PyValueError::new_err(illegal)),
                    }
                }
            };

            // uuid.SafeUUID(is_safe) takes its members or their values, and raises ValueError for anything else
            let is_safe = match is_safe.as_ref().filter(|is_safe| !is_safe.is_none()) {
                None => Safety::Unknown,
                Some(is_safe) => {
                    let member = imports(py)?.safe_uuid.bind(py).call1((is_safe,))?;
                    match member
                        .getattr(&imports(py)?.names.name)?
                        .extract::<String>()?
                        .as_str()
                    {
                        "safe" => Safety::Safe,
                        "unsafe" => Safety::Unsafe,
                        _ => Safety::Unknown,
                    }
                }
            };
            // Made by a pickle from fastuuid 0.14 or earlier, whose __setstate__ call gives the value next
            Ok(UUID::new_value(handle, is_safe, old_pickle))
        }

        /// Takes any arguments and changes nothing: the object is made by `__new__`. A subclass's `__init__` may call
        /// `super().__init__(...)` with the constructor's arguments, as with `uuid.UUID`.
        ///
        /// The value is fixed by then, so a subclass's `__init__` passing arguments that would give another one (or
        /// another `is_safe`) is an error, not ignored.
        #[pyo3(signature = (*args, **kwargs))]
        fn __init__(
            slf: &Bound<'_, Self>,
            args: &Bound<'_, PyTuple>,
            kwargs: Option<&Bound<'_, PyDict>>,
        ) -> PyResult<()> {
            if !is_subclass_instance(slf)
                || (args.is_empty() && kwargs.is_none_or(|kwargs| kwargs.is_empty()))
            {
                return Ok(());
            }
            // A subclass that overrides only __new__ gets here with that __new__'s arguments: ignore them
            let py = slf.py();
            let init = &imports(py)?.names.init;
            let uuid_type = py.get_type::<UUID>();
            if slf.get_type().getattr(init)?.is(&uuid_type.getattr(init)?) {
                return Ok(());
            }
            let given = uuid_type.call(args, kwargs)?;
            let given = given.cast::<UUID>()?.get();
            let this = slf.get();
            if given.int() != this.int() || given.is_safe != this.is_safe {
                return Err(PyTypeError::new_err(
                    "UUID.__init__() cannot change the value: \
                     a subclass that changes the arguments must override __new__",
                ));
            }
            Ok(())
        }

        /// The UUID as a 128-bit integer.
        #[getter(int)]
        fn int_value(&self) -> u128 {
            self.int()
        }

        /// The UUID as 16 bytes, most significant first.
        #[getter]
        fn bytes<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
            PyBytes::new(py, self.handle().as_bytes())
        }

        /// The UUID as 16 bytes, with its first three fields little-endian, as Microsoft's GUIDs store them.
        #[getter]
        fn bytes_le<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
            PyBytes::new(py, &self.handle().to_bytes_le())
        }

        /// The UUID as 32 lowercase hex digits, without hyphens.
        #[getter]
        fn hex<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyString>> {
            ascii_object(
                py,
                self.handle()
                    .simple()
                    .encode_lower(&mut Uuid::encode_buffer())
                    .as_bytes(),
            )
        }

        /// `"urn:uuid:"` and `str(self)`, as uuid.UUID makes it, a subclass's own `__str__` included.
        #[getter]
        fn urn<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyAny>> {
            let py = slf.py();
            if is_subclass_instance(slf) {
                // Joined in Python: Rust's format! replaces lone surrogates and drops errors
                return PyString::new(py, "urn:uuid:").add(slf.str()?);
            }
            let uuid = slf.get().handle();
            Ok(ascii_object(
                py,
                uuid.urn()
                    .encode_lower(&mut Uuid::encode_buffer())
                    .as_bytes(),
            )?
            .into_any())
        }

        /// The version bits, as uuid.UUID reads them: for the RFC 4122/9562 variant only, None for the others.
        #[getter]
        fn version(&self) -> Option<usize> {
            // The version bits are only meaningful for RFC 4122/9562 UUIDs.
            let handle = self.handle();
            match handle.get_variant() {
                Variant::RFC4122 => Some(handle.get_version_num()),
                _ => None,
            }
        }

        /// One of the uuid module's constants `RESERVED_NCS`, `RFC_4122`, `RESERVED_MICROSOFT` and
        /// `RESERVED_FUTURE`, read from the top bits of `clock_seq_hi_variant` as uuid.UUID reads them.
        #[getter]
        fn variant<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
            let index = match self.clock_seq_hi_variant() {
                bits if bits & 0x80 == 0 => 0,
                bits if bits & 0x40 == 0 => 1,
                bits if bits & 0x20 == 0 => 2,
                _ => 3,
            };
            Ok(imports(py)?.variants[index].bind(py).clone())
        }

        /// Whether the UUID was made safely for multiple processes: always `SafeUUID.unknown` unless given.
        #[getter]
        fn is_safe<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
            imports(py)?
                .safe_uuid
                .bind(py)
                .getattr(self.is_safe.member_name())
        }

        /// The six fields: `(time_low, time_mid, time_hi_version, clock_seq_hi_variant, clock_seq_low, node)`.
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

        /// The first 32 bits.
        #[getter]
        fn time_low(&self) -> u32 {
            (self.int() >> 96) as u32
        }

        /// The next 16 bits.
        #[getter]
        fn time_mid(&self) -> u16 {
            (self.int() >> 80 & 0xffff) as u16
        }

        /// The next 16 bits, holding the version.
        #[getter]
        fn time_hi_version(&self) -> u16 {
            (self.int() >> 64 & 0xffff) as u16
        }

        /// The next 8 bits, holding the variant.
        #[getter]
        fn clock_seq_hi_variant(&self) -> u8 {
            (self.int() >> 56 & 0xff) as u8
        }

        /// The next 8 bits.
        #[getter]
        fn clock_seq_low(&self) -> u8 {
            (self.int() >> 48 & 0xff) as u8
        }

        /// The 14-bit clock sequence of a version 1 or 6 UUID.
        #[getter]
        fn clock_seq(&self) -> u16 {
            u16::from(self.clock_seq_hi_variant() & 0x3f) << 8 | u16::from(self.clock_seq_low())
        }

        /// The timestamp, as uuid.UUID reads it from Python 3.14. Version 1 and 6: 100ns intervals since 15 October
        /// 1582. Version 7: milliseconds since 1970.
        #[getter]
        fn time(&self) -> u128 {
            let handle = self.handle();
            let int = handle.as_u128();
            let time_hi = int >> 64 & 0x0fff;
            let time_mid = int >> 80 & 0xffff;
            let time_lo = int >> 96;
            match (handle.get_variant(), handle.get_version()) {
                (Variant::RFC4122, Some(Version::SortMac)) => {
                    time_lo << 28 | time_mid << 12 | time_hi
                }
                (Variant::RFC4122, Some(Version::SortRand)) => int >> 80,
                _ => time_hi << 48 | time_mid << 32 | time_lo,
            }
        }

        /// The last 48 bits: a MAC address or a random node in version 1 and 6 UUIDs.
        #[getter]
        fn node(&self) -> u64 {
            (self.int() & 0xffff_ffff_ffff) as u64
        }

        fn __str__<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyString>> {
            ascii_object(
                py,
                self.handle()
                    .hyphenated()
                    .encode_lower(&mut Uuid::encode_buffer())
                    .as_bytes(),
            )
        }

        /// The class's name and `repr(str(self))`, as uuid.UUID makes it, a subclass's own name and `__str__`
        /// included.
        fn __repr__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyAny>> {
            let py = slf.py();
            if is_subclass_instance(slf) {
                // Formatted in Python, as in `urn`
                return PyString::new(py, "%s(%r)").rem((slf.get_type().name()?, slf.str()?));
            }
            let mut repr = *b"UUID('00000000-0000-0000-0000-000000000000')";
            slf.get()
                .handle()
                .hyphenated()
                .encode_lower(&mut repr[6..42]);
            Ok(ascii_object(py, &repr)?.into_any())
        }

        /// Compares by value with fastuuid's and the standard library's UUIDs alike; anything else is
        /// NotImplemented, so `==` is False and ordering raises TypeError, as for uuid.UUID.
        fn __richcmp__<'py>(
            slf: &Bound<'py, Self>,
            other: &Bound<'py, PyAny>,
            op: CompareOp,
        ) -> PyResult<Bound<'py, PyAny>> {
            let py = other.py();
            // As object.__ne__, which uuid.UUID inherits: `!=` inverts __eq__, a subclass's own included
            if matches!(op, CompareOp::Ne) && is_subclass_instance(slf) {
                let equal = slf.call_method1(&imports(py)?.names.eq, (other,))?;
                if equal.is(py.NotImplemented()) {
                    return Ok(equal);
                }
                return Ok(PyBool::new(py, !equal.is_truthy()?).to_owned().into_any());
            }
            let this = slf.get();
            Ok(match uuid_value(other)? {
                Some(other) => PyBool::new(py, op.matches(this.int().cmp(&other)))
                    .to_owned()
                    .into_any(),
                None => py.NotImplemented().into_bound(py),
            })
        }

        /// `hash(self.int)`, as uuid.UUID hashes, so that equal UUIDs of either kind hash alike.
        fn __hash__(&self) -> isize {
            // A set or dict relies on the hash, so the value is final from here on, even if `__setstate__` had yet
            // to give it. Unpickling never hashes between making the object and giving its state.
            if self.awaiting_state.load(Ordering::Relaxed) {
                self.awaiting_state.store(false, Ordering::Relaxed);
            }
            int_hash(self.int())
        }

        fn __int__(&self) -> u128 {
            self.int()
        }

        /// Pickle as `copyreg.__newobj__(cls, None, None, None, None, int)`: `cls.__new__` with the value as `int`,
        /// without calling `__init__` (a subclass's may take other arguments). Every pickle protocol supports that,
        /// and fastuuid 0.14 loads it too. A known `is_safe` goes as a keyword, through `copyreg.__newobj_ex__`,
        /// which fastuuid 0.14 cannot load.
        ///
        /// A subclass instance's state is what its `__getstate__` gives, and a subclass whose `__new__` takes other
        /// arguments gives them by `__getnewargs_ex__` or `__getnewargs__`, as for any Python object. Its arguments
        /// then replace the value and `is_safe`, which it must give itself.
        fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
            let py = slf.py();
            let this = slf.get();
            let imports = imports(py)?;
            let cls = slf.get_type().into_any();
            let state = subclass_state(slf)?;
            let newobj = |args: Bound<'py, PyTuple>| {
                let args: Vec<_> = std::iter::once(cls.clone()).chain(args).collect();
                let args = PyTuple::new(py, args)?;
                (imports.newobj.bind(py), args, &state).into_pyobject(py)
            };
            let newobj_ex = |args: Bound<'py, PyAny>, kwargs: Bound<'py, PyAny>| {
                (imports.newobj_ex.bind(py), (&cls, args, kwargs), &state).into_pyobject(py)
            };
            if is_subclass_instance(slf) {
                // Looked up on the class, as Python looks up special methods, so that a subclass's __getattr__ is
                // not asked for them
                let defines = |name| {
                    slf.get_type()
                        .getattr_opt(name)
                        .map(|found| found.is_some())
                };
                let getnewargs_ex = imports.names.getnewargs_ex.bind(py);
                if defines(getnewargs_ex)? {
                    let (args, kwargs) = slf.call_method0(getnewargs_ex)?.extract()?;
                    return newobj_ex(args, kwargs);
                }
                let getnewargs = imports.names.getnewargs.bind(py);
                if defines(getnewargs)? {
                    return newobj(slf.call_method0(getnewargs)?.cast_into::<PyTuple>()?);
                }
            }
            let none = py.None();
            let args = (&none, &none, &none, &none, this.int()).into_pyobject(py)?;
            if this.is_safe == Safety::Unknown {
                return newobj(args);
            }
            let kwargs = PyDict::new(py);
            kwargs.set_item("is_safe", this.is_safe(py)?)?;
            newobj_ex(args.into_any(), kwargs.into_any())
        }

        /// Two kinds of state:
        /// - 16 bytes: a pickle made by fastuuid 0.14 or earlier, which made the object with
        ///   `UUID(None, None, None, None, 0, None)` and gives the value here. Accepted once, and only by an object
        ///   made by that exact call and not hashed since, while the unpickler still has it to itself: no other UUID
        ///   changes value. The value the object has already is accepted, and changes nothing.
        /// - A subclass instance's attributes, in the forms of `object.__getstate__`, set as pickle sets them: the
        ///   `__dict__` part into the instance's `__dict__`, the `__slots__` part through the slots.
        pub fn __setstate__(slf: &Bound<'_, Self>, state: &Bound<'_, PyAny>) -> PyResult<()> {
            let py = slf.py();
            if let Ok(state) = state.cast::<PyBytes>() {
                let this = slf.get();
                let immutable = || PyTypeError::new_err("UUID objects are immutable");
                if !this.awaiting_state.load(Ordering::Relaxed) {
                    // Setting the value it has changes nothing
                    let same = state.as_bytes() == this.handle().as_bytes();
                    return if same { Ok(()) } else { Err(immutable()) };
                }
                let value = Builder::from_slice(state.as_bytes())
                    .map_err(|_| PyValueError::new_err("bytes is not a 16-char string"))?
                    .into_uuid();
                if this
                    .awaiting_state
                    .compare_exchange(true, false, Ordering::Relaxed, Ordering::Relaxed)
                    .is_err()
                {
                    return Err(immutable());
                }
                let (high, low) = value.as_u64_pair();
                this.high.store(high, Ordering::Relaxed);
                this.low.store(low, Ordering::Relaxed);
                return Ok(());
            }
            if state.is_none() {
                return Ok(());
            }
            // An old pickle of a subclass whose __getstate__ left the value out: without this it would load as the nil
            // UUID. 0.14 could not load it either.
            if slf.get().awaiting_state.load(Ordering::Relaxed) {
                return Err(PyTypeError::new_err(
                    "this pickle from fastuuid 0.14 or earlier does not hold the UUID's value",
                ));
            }
            // object.__getstate__ gives the __dict__, or (__dict__ or None, {slot: value})
            let (dict, slots) = match state.cast::<PyTuple>() {
                Ok(pair) if pair.len() == 2 => (pair.get_item(0)?, pair.get_item(1)?),
                _ => (state.clone(), py.None().into_bound(py)),
            };
            if !dict.is_none() && dict.len()? > 0 {
                let instance_dict = slf.getattr(&imports(py)?.names.dict)?;
                instance_dict
                    .cast::<PyDict>()?
                    .update(dict.cast::<PyDict>()?.as_mapping())?;
            }
            if !slots.is_none() {
                // Past UUID's own __setattr__, which refuses, through the C function object.__setattr__ calls.
                // Over a copy: setting a slot can run Python code, and PyO3 panics if that resizes the dict.
                for (name, value) in slots.cast::<PyDict>()?.copy()?.iter() {
                    let name = name.cast_into::<PyString>()?;
                    // SAFETY: valid object pointers held for the call; -1 means an exception is set
                    if unsafe {
                        ffi::PyObject_GenericSetAttr(slf.as_ptr(), name.as_ptr(), value.as_ptr())
                    } != 0
                    {
                        return Err(PyErr::fetch(py));
                    }
                }
            }
            Ok(())
        }

        /// A UUID cannot change, so its copy is itself, as for `int` or `str`. A subclass instance is copied with
        /// its attributes.
        pub fn __copy__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyAny>> {
            if !is_subclass_instance(slf) {
                return Ok(slf.clone().into_any());
            }
            copy_subclass_instance(slf, None)
        }

        pub fn __deepcopy__<'py>(
            slf: &Bound<'py, Self>,
            memo: &Bound<'py, PyDict>,
        ) -> PyResult<Bound<'py, PyAny>> {
            if !is_subclass_instance(slf) {
                return Ok(slf.clone().into_any());
            }
            copy_subclass_instance(slf, Some(memo))
        }
    }

    /// A copy of a subclass instance, deep if given the memo, made exactly as the `copy` module makes one of an
    /// object without `__copy__`: reduced by a reducer registered with `copyreg.pickle()`, or else by
    /// `__reduce_ex__(4)`, then rebuilt by `copy._reconstruct`. That function is private, but has kept its
    /// signature from Python 3.11 to 3.15 at least, and the tests would catch a change. It is looked up here, not
    /// when fastuuid is imported, so that a rename in a later Python does not break `import fastuuid`.
    fn copy_subclass_instance<'py>(
        slf: &Bound<'py, UUID>,
        memo: Option<&Bound<'py, PyDict>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = slf.py();
        let imports = imports(py)?;
        let reduced = match imports.dispatch_table.bind(py).get_item(slf.get_type())? {
            Some(reducer) => reducer.call1((slf,))?,
            None => slf.call_method1(&imports.names.reduce_ex, (4,))?,
        };
        if reduced.is_instance_of::<PyString>() {
            // A global's name: the object itself, as copy treats it
            return Ok(slf.clone().into_any());
        }
        let memo = memo.map_or_else(|| py.None().into_bound(py), |memo| memo.clone().into_any());
        let args: Vec<_> = [slf.clone().into_any(), memo]
            .into_iter()
            .chain(reduced.cast_into::<PyTuple>()?)
            .collect();
        let reconstruct = py.import("copy")?.getattr("_reconstruct")?;
        reconstruct.call1(PyTuple::new(py, args)?)
    }

    /// The namespace of a name-based UUID: the value of a `fastuuid.UUID` or `uuid.UUID`, read directly, or else the
    /// object's `bytes` attribute, a `bytes` or `bytearray` of 16, subclasses of the two UUIDs included, as the uuid
    /// module reads `namespace.bytes` (though it takes any length).
    fn namespace(namespace: &Bound<PyAny>) -> PyResult<Uuid> {
        let py = namespace.py();
        let imports = imports(py)?;
        let exact = namespace.is_exact_instance_of::<UUID>()
            || namespace.is_exact_instance(imports.stdlib_uuid.bind(py));
        if exact && let Some(value) = uuid_value(namespace)? {
            return Ok(Uuid::from_u128(value));
        }
        namespace
            .getattr_opt(&imports.names.bytes)?
            .and_then(|bytes| match bytes.cast::<PyByteArray>() {
                Ok(bytes) => Uuid::from_slice(&bytes.to_vec()).ok(),
                Err(_) => Uuid::from_slice(bytes.cast::<PyBytes>().ok()?.as_bytes()).ok(),
            })
            .ok_or_else(|| PyTypeError::new_err("namespace must be a UUID"))
    }

    /// `make` applied to the bytes of a name-based UUID's name: a `str` encoded as UTF-8, as the uuid module does,
    /// or the raw bytes of any object with the buffer protocol (bytes, bytearray, memoryview, array, ...), as the
    /// uuid module adds them to the namespace's bytes.
    fn with_name<R>(name: &Bound<PyAny>, make: impl FnOnce(&[u8]) -> R) -> PyResult<R> {
        if let Ok(name) = name.cast::<PyString>() {
            return Ok(make(name.to_str()?.as_bytes()));
        }
        if let Ok(name) = name.cast::<PyBytes>() {
            return Ok(make(name.as_bytes()));
        }
        // SAFETY: PyObject_GetBuffer fills `view`, or fails with an exception set. PyBUF_SIMPLE asks for contiguous
        // bytes of any item format, which `bytes + name` also takes. The buffer stays valid until released, and
        // `make` calls no Python.
        unsafe {
            let mut view = std::mem::MaybeUninit::<ffi::Py_buffer>::uninit();
            if ffi::PyObject_GetBuffer(name.as_ptr(), view.as_mut_ptr(), ffi::PyBUF_SIMPLE) != 0 {
                // A TypeError, as from the uuid module, for a buffer that is not contiguous (BufferError) or a
                // released memoryview (ValueError) too
                let err = PyErr::fetch(name.py());
                return Err(
                    if err.is_instance_of::<PyBufferError>(name.py())
                        || err.is_instance_of::<PyValueError>(name.py())
                    {
                        let type_error =
                            PyTypeError::new_err("name must be a str or contiguous bytes-like");
                        type_error.set_cause(name.py(), Some(err));
                        type_error
                    } else {
                        err
                    },
                );
            }
            let mut view = view.assume_init();
            let bytes = match view.len {
                0 => &[][..],
                len => std::slice::from_raw_parts(view.buf.cast::<u8>(), len as usize),
            };
            let made = make(bytes);
            ffi::PyBuffer_Release(&mut view);
            Ok(made)
        }
    }

    /// Make a version 3 UUID from a namespace UUID and a name, hashed with MD5. `name` is `str` or bytes-like.
    #[pyfunction]
    fn uuid3(namespace: &Bound<PyAny>, name: &Bound<PyAny>) -> PyResult<UUID> {
        let namespace = self::namespace(namespace)?;
        Ok(with_name(name, |name| Uuid::new_v3(&namespace, name))?.into())
    }

    /// Make a version 5 UUID from a namespace UUID and a name, hashed with SHA-1. `name` is `str` or bytes-like.
    #[pyfunction]
    fn uuid5(namespace: &Bound<PyAny>, name: &Bound<PyAny>) -> PyResult<UUID> {
        let namespace = self::namespace(namespace)?;
        Ok(with_name(name, |name| Uuid::new_v5(&namespace, name))?.into())
    }

    /// Make a random version 4 UUID.
    #[pyfunction]
    fn uuid4() -> PyResult<UUID> {
        Ok(new_v4(os_random()?).into())
    }

    /// Make a list of `n` random version 4 UUIDs. `MemoryError` if they do not fit in memory.
    #[pyfunction]
    fn uuid4_bulk(py: Python, n: usize) -> PyResult<Bound<PyList>> {
        bulk(py, n, |py, random| uuid_object(py, new_v4(random)))
    }

    /// Make a list of `n` random version 4 UUIDs as 32-character lowercase hex strings without hyphens.
    /// `MemoryError` if they do not fit in memory.
    #[pyfunction]
    fn uuid4_as_strings_bulk(py: Python, n: usize) -> PyResult<Bound<PyList>> {
        bulk(py, n, |py, random| hex_object(py, new_v4(random)))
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
        // In uuid.uuid1()'s order: the clock sequence, then the node. A node outside 48 bits is an error, not cut
        // down to fit.
        let clock_seq = clock_seq_or_random(clock_seq)?;
        let node = match node {
            Some(node) => {
                node_bytes(bounded(node, 48, "field 6 out of range (need a 48-bit value)")? as u64)
            }
            None => machine_node(py)?,
        };
        Ok(Uuid::new_v1(next_v1_timestamp(clock_seq), &node).into())
    }

    /// Make a version 1 UUID with a random node (multicast bit set) instead of this machine's MAC address, like
    /// Postgres' uuid_generate_v1mc(): time-based without identifying the machine.
    // Further reading:
    //   - https://www.postgresql.org/docs/current/uuid-ossp.html
    //   - https://supabase.com/blog/choosing-a-postgres-primary-key#uuidv1
    #[pyfunction]
    fn uuid_v1mc() -> PyResult<UUID> {
        let (clock_seq, node) = random_clock_seq_and_node()?;
        Ok(Uuid::new_v1(next_v1_timestamp(clock_seq), &node).into())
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
        // In uuid.uuid6()'s order: the clock sequence, then the node, which, unlike uuid1()'s, keeps its low 48
        // bits, whatever the int
        let clock_seq = clock_seq_or_random(clock_seq)?;
        let node = match node {
            Some(node) => node_bytes(masked(node, 0xFFFF_FFFF_FFFF)?),
            None => machine_node(py)?,
        };
        // The same never-repeating timestamp sequence as version 1, as CPython keeps one for version 6
        Ok(Uuid::new_v6(next_v1_timestamp(clock_seq), &node).into())
    }

    /// Make a time-ordered version 7 UUID. UUIDs from one process increase in creation order, across all threads.
    #[pyfunction]
    fn uuid7() -> PyResult<UUID> {
        Ok(new_v7(os_random()?, unix_millis()).into())
    }

    /// Make a list of `n` time-ordered version 7 UUIDs. `MemoryError` if they do not fit in memory.
    #[pyfunction]
    fn uuid7_bulk(py: Python, n: usize) -> PyResult<Bound<PyList>> {
        let clock = BulkMillis::default();
        bulk(py, n, |py, random| {
            uuid_object(py, new_v7(random, clock.now()))
        })
    }

    /// Make a list of `n` time-ordered version 7 UUIDs as 32-character lowercase hex strings without hyphens.
    /// `MemoryError` if they do not fit in memory.
    #[pyfunction]
    fn uuid7_as_strings_bulk(py: Python, n: usize) -> PyResult<Bound<PyList>> {
        let clock = BulkMillis::default();
        bulk(py, n, |py, random| {
            hex_object(py, new_v7(random, clock.now()))
        })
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
        Ok(new_v8(int).into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fresh_v7() -> AtomicU64 {
        AtomicU64::new(V7_UNSET)
    }

    #[test]
    fn v7_first_state_is_the_clock_and_seed() {
        // Before 1970 the clock reads 0 ms; the seed is still used
        assert_eq!(advance_v7(&fresh_v7(), 0, 1234), 1234);
        assert_eq!(advance_v7(&fresh_v7(), 5, 0xFFFF), 5 << 16 | 0x7FFF);
    }

    #[test]
    fn v7_same_millisecond_counts_up() {
        let last = fresh_v7();
        let first = advance_v7(&last, 100, 10);
        assert_eq!(advance_v7(&last, 100, 9999), first + 1);
        assert_eq!(advance_v7(&last, 100, 0), first + 2);
    }

    #[test]
    fn v7_new_millisecond_reseeds() {
        let last = fresh_v7();
        advance_v7(&last, 100, 10);
        assert_eq!(advance_v7(&last, 101, 20), 101 << 16 | 20);
    }

    #[test]
    fn v7_clock_going_back_keeps_counting() {
        let last = fresh_v7();
        let first = advance_v7(&last, 100, 10);
        assert_eq!(advance_v7(&last, 50, 3), first + 1);
        assert_eq!(advance_v7(&last, 0, 3), first + 2);
    }

    #[test]
    fn v7_counter_overflow_carries_into_the_millisecond() {
        let last = fresh_v7();
        advance_v7(&last, 100, 0x7FFF);
        let mut state = 0;
        for _ in 0..0x8001 {
            state = advance_v7(&last, 100, 0);
        }
        assert_eq!(state, 101 << 16); // ran out: a millisecond ahead, counter 0
        assert_eq!(advance_v7(&last, 101, 5), 101 << 16 | 1); // the clock reaching it does not go back
        assert_eq!(advance_v7(&last, 102, 5), 102 << 16 | 5);
    }

    #[test]
    fn v7_last_millisecond_of_48_bits() {
        let max = (1 << 48) - 1;
        assert_eq!(advance_v7(&fresh_v7(), max, 7) >> 16, max);
    }

    #[test]
    fn v7_layout() {
        let uuid = new_v7([0xFF; 16], 0).as_u128();
        assert_eq!(uuid >> 76 & 0xF, 7);
        assert_eq!(uuid >> 62 & 0b11, 0b10);
        assert_eq!(uuid & ((1 << 58) - 1), (1 << 58) - 1);
    }

    #[test]
    fn v7_counter_is_where_rfc_9562_puts_it() {
        // Seed 0x7FFF, every other random bit zero, in a millisecond later than any other test uses
        let mut random = [0; 16];
        (random[0], random[1]) = (0xFF, 0xFF);
        let millis = (1 << 47) + 1;
        assert_eq!(
            new_v7(random, millis).as_u128(),
            u128::from(millis) << 80 | 7 << 76 | 0x7FF << 64 | 0b10 << 62 | 0xF << 58
        );
    }

    #[test]
    fn v7_bulk_clock_is_read_again_after_enough_calls() {
        let clock = BulkMillis::default();
        let first = clock.now();
        std::thread::sleep(std::time::Duration::from_millis(5));
        for _ in 1..V7_BULK_CLOCK_EVERY {
            assert_eq!(clock.now(), first);
        }
        assert!(clock.now() > first);
    }

    #[test]
    fn with_version_replaces_the_bits_already_there() {
        assert_eq!(
            with_version(u128::MAX, 1).as_u128(),
            !(0xE << 76 | 0b01 << 62)
        );
    }

    #[test]
    fn v8_matches_with_version_and_the_rfc_9562_layout() {
        let check = |int: u128| {
            let uuid = new_v8(int).as_u128();
            assert_eq!(uuid, with_version(int, 8).as_u128(), "{int:#034x}");
            // RFC 9562 section 5.8: the version nibble is 8, the variant bits are 10, the rest as given
            assert_eq!(uuid >> 76 & 0xF, 8, "{int:#034x}");
            assert_eq!(uuid >> 62 & 0b11, 0b10, "{int:#034x}");
            let mask = 0xF << 76 | 0b11 << 62;
            assert_eq!(uuid & !mask, int & !mask, "{int:#034x}");
        };
        // Edge values: none, all, the two alternating patterns and each single bit
        let alternating = [
            0xAAAA_AAAA_AAAA_AAAA_AAAA_AAAA_AAAA_AAAA,
            0x5555_5555_5555_5555_5555_5555_5555_5555,
        ];
        for int in [0, u128::MAX].into_iter().chain(alternating) {
            check(int);
        }
        for bit in 0..128 {
            check(1 << bit);
        }
        // 200,000 values from a xorshift generator, from a fixed seed (u128 keeps its state non-zero)
        let mut state = 0x0123_4567_89AB_CDEF_FEDC_BA98_7654_3210u128;
        for _ in 0..200_000 {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            check(state);
        }
    }

    #[test]
    fn random_node_has_the_multicast_bit() {
        for _ in 0..64 {
            let (clock_seq, node) = random_clock_seq_and_node().unwrap();
            assert!(clock_seq <= 0x3FFF);
            assert_eq!(node[0] & 1, 1);
        }
    }

    #[test]
    fn v7_threads_get_distinct_increasing_states() {
        let last = fresh_v7();
        let per_thread: Vec<Vec<u64>> = std::thread::scope(|scope| {
            let handles: Vec<_> = (0..8)
                .map(|_| {
                    scope.spawn(|| {
                        (0..10_000)
                            .map(|i| advance_v7(&last, 100 + i / 1000, 0))
                            .collect()
                    })
                })
                .collect();
            handles
                .into_iter()
                .map(|handle| handle.join().unwrap())
                .collect()
        });
        for states in &per_thread {
            assert!(states.windows(2).all(|pair| pair[0] < pair[1]));
        }
        let mut all: Vec<u64> = per_thread.iter().flatten().copied().collect();
        all.sort_unstable();
        all.dedup();
        assert_eq!(all.len(), 80_000);
    }

    #[test]
    fn v1_ticks_always_move_forward() {
        let last = AtomicU64::new(0);
        assert_eq!(advance_v1(&last, 1000), 1000);
        assert_eq!(advance_v1(&last, 1000), 1001); // the same tick
        assert_eq!(advance_v1(&last, 10), 1002); // the clock went back
        assert_eq!(advance_v1(&last, 5000), 5000);
    }

    #[test]
    fn int_hash_is_the_value_modulo_pythons_prime() {
        #[cfg(target_pointer_width = "64")]
        const MODULUS: u128 = (1 << 61) - 1;
        #[cfg(not(target_pointer_width = "64"))]
        const MODULUS: u128 = (1 << 31) - 1;
        for value in [
            0,
            1,
            MODULUS - 1,
            MODULUS,
            MODULUS + 1,
            2 * MODULUS,
            u64::MAX as u128,
            u128::MAX,
        ] {
            assert_eq!(int_hash(value) as u128, value % MODULUS, "{value}");
        }
    }
}
