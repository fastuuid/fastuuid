use pyo3::class::basic::CompareOp;
use pyo3::exceptions::{PyOSError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBytes, PyDict, PyInt, PyTuple};
use std::collections::hash_map::DefaultHasher;
use std::hash::{Hash, Hasher};
use std::iter;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};
use uuid::{Builder, Timestamp, Uuid, Variant, Version};

/// 100ns intervals between the Gregorian epoch of version 1 UUIDs (15 October 1582) and the Unix epoch.
const GREGORIAN_TO_UNIX_TICKS: u64 = 0x01B2_1DD2_1381_4000;

/// The timestamp of the last `uuid1()` given a clock_seq, in 100ns ticks since the Gregorian epoch. One per process,
/// shared by every thread, so that no two such calls use the same timestamp.
static LAST_V1_TICKS: AtomicU64 = AtomicU64::new(0);

/// The node `uuid1()` uses when it is given none: Python's `uuid.getnode()`, looked up on first use. A `PyOnceLock`
/// rather than `std::sync::OnceLock`, because filling it calls into Python: with the GIL, a thread waiting on a std
/// lock while holding the GIL could deadlock with the thread filling it.
static MACHINE_NODE: PyOnceLock<[u8; 6]> = PyOnceLock::new();

/// The timestamp for a `uuid1()` with a caller-chosen clock_seq: the current time, or one tick after the previous
/// such call if the clock has not moved on (or went backwards). This is the rule CPython's `uuid.uuid1()` applies to
/// every call; here it covers only calls that pass a clock_seq. Calls without one get a fresh clock sequence from
/// the uuid crate's shared, incrementing counter instead, which already tells same-tick UUIDs apart.
///
/// The caller fixes the clock_seq and node, so the timestamp is all that tells two such UUIDs apart. Without this,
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

/// Generate a random node ID.
/// In hope to be compliant with RFC4122, we set the multicast bit to 1.
/// https://www.rfc-editor.org/rfc/rfc4122.html#section-4.5
///
/// The "multicast bit" of a MAC address is defined to be "the least
/// significant bit of the first octet". This works out to be the 41st bit
/// counting from 1 being the least significant bit, or 1<<40.
///
/// The bytes come from the operating system (getrandom), as uuid4() does, not from a user-space generator such as
/// rand's ThreadRng: from rand 0.9 that is not reseeded after fork(), so a forked child (multiprocessing, gunicorn,
/// celery) would repeat its parent's nodes.
#[inline]
fn random_node_id() -> PyResult<[u8; 6]> {
    let mut bytes = [0u8; 6];
    getrandom::fill(&mut bytes)
        .map_err(|err| PyOSError::new_err(format!("could not get random bytes: {err}")))?;
    bytes[0] |= 0x01; // set multicast bit
    Ok(bytes)
}

// The freelist keeps up to 1000 freed UUID objects for reuse, which speeds up allocation with the GIL. In PyO3 a
// freelist sits behind one process-wide lock, so on free-threaded Python every thread making or freeing a UUID queues
// on it: 8 threads ran about 5x slower than 1. Free-threaded builds go without it.
//
// UUID is defined here rather than inside the module below because `#[pymodule]` only exports a class whose
// `#[pyclass]` it can see, and it cannot see one inside `cfg_attr`. `module` keeps `UUID.__module__` as "fastuuid",
// which pickle needs.
#[cfg_attr(
    not(Py_GIL_DISABLED),
    pyclass(module = "fastuuid", subclass, freelist = 1000, from_py_object)
)]
#[cfg_attr(
    Py_GIL_DISABLED,
    pyclass(module = "fastuuid", subclass, from_py_object)
)]
/// A UUID, with the same constructor, properties and comparisons as `uuid.UUID`, though not a subclass of it.
///
/// Give exactly one of `hex`, `bytes`, `bytes_le`, `fields` or `int`; `version` then sets the version and variant.
#[derive(Clone)]
#[allow(clippy::upper_case_acronyms)]
struct UUID {
    handle: Uuid,
}

// No GIL needed: UUID is immutable apart from __setstate__, which PyO3's borrow checking guards.
#[pymodule(gil_used = false)]
mod fastuuid {
    use super::*;

    // Defined above, outside this module: see the comment there.
    #[pymodule_export]
    use super::UUID;

    #[pymethods]
    impl UUID {
        #[new]
        #[pyo3(signature = (hex=None, bytes=None, bytes_le=None, fields=None, int=None, version=None))]
        #[allow(clippy::too_many_arguments)]
        fn new(
            hex: Option<&str>,
            bytes: Option<&Bound<PyBytes>>,
            bytes_le: Option<&Bound<PyBytes>>,
            fields: Option<&Bound<PyTuple>>,
            int: Option<u128>,
            version: Option<u8>,
        ) -> PyResult<Self> {
            let version = match version {
                Some(1) => Ok(Some(Version::Mac)),
                Some(2) => Ok(Some(Version::Dce)),
                Some(3) => Ok(Some(Version::Md5)),
                Some(4) => Ok(Some(Version::Random)),
                Some(5) => Ok(Some(Version::Sha1)),
                // 6 to 8 are RFC 9562's, which uuid.UUID accepts from Python 3.14
                Some(6) => Ok(Some(Version::SortMac)),
                Some(7) => Ok(Some(Version::SortRand)),
                Some(8) => Ok(Some(Version::Custom)),
                None => Ok(None),
                _ => Err(PyErr::new::<PyValueError, &str>("illegal version number")),
            }?;

            let result: PyResult<Uuid> = match (hex, bytes, bytes_le, fields, int) {
                (Some(hex), None, None, None, None) => {
                    if let Ok(uuid) = Uuid::parse_str(hex) {
                        Ok(uuid)
                    } else {
                        // TODO: Provide more context to why the string wasn't parsed correctly.
                        Err(PyErr::new::<PyValueError, &str>(
                            "badly formed hexadecimal UUID string",
                        ))
                    }
                }
                (None, Some(bytes), None, None, None) => {
                    let builder = Builder::from_slice(bytes.as_bytes());

                    match builder {
                        Ok(builder) => Ok(builder.into_uuid()),
                        Err(_) => Err(PyErr::new::<PyValueError, &str>(
                            "bytes is not a 16-char string",
                        )),
                    }
                }
                (None, None, Some(bytes_le), None, None) => {
                    if bytes_le.len()? != 16 {
                        Err(PyErr::new::<PyValueError, &str>(
                            "bytes_le is not a 16-char string",
                        ))
                    } else {
                        let b = bytes_le.as_bytes();
                        let mut a: [u8; 16] = Default::default();
                        a.copy_from_slice(&b[0..16]);
                        // Convert little endian to big endian
                        a[0..4].reverse();
                        a[4..6].reverse();
                        a[6..8].reverse();

                        Ok(Builder::from_bytes(a).into_uuid())
                    }
                }
                (None, None, None, Some(fields), None) => {
                    let f = fields;
                    if f.len() != 6 {
                        Err(PyErr::new::<PyValueError, &str>("fields is not a 6-tuple"))
                    } else {
                        let time_low = match f.get_item(0)?.cast::<PyInt>()?.extract::<u32>() {
                            Ok(time_low) => Ok(u128::from(time_low)),
                            Err(_) => Err(PyErr::new::<PyValueError, &str>(
                                "field 1 out of range (need a 32-bit value)",
                            )),
                        };

                        let time_low = time_low?;

                        let time_mid = match f.get_item(1)?.cast::<PyInt>()?.extract::<u16>() {
                            Ok(time_mid) => Ok(u128::from(time_mid)),
                            Err(_) => Err(PyErr::new::<PyValueError, &str>(
                                "field 2 out of range (need a 16-bit value)",
                            )),
                        };

                        let time_mid = time_mid?;

                        let time_high_version =
                            match f.get_item(2)?.cast::<PyInt>()?.extract::<u16>() {
                                Ok(time_high_version) => Ok(u128::from(time_high_version)),
                                Err(_) => Err(PyErr::new::<PyValueError, &str>(
                                    "field 3 out of range (need a 16-bit value)",
                                )),
                            };

                        let time_high_version = time_high_version?;

                        let clock_seq_hi_variant =
                            match f.get_item(3)?.cast::<PyInt>()?.extract::<u8>() {
                                Ok(clock_seq_hi_variant) => Ok(u128::from(clock_seq_hi_variant)),
                                Err(_) => Err(PyErr::new::<PyValueError, &str>(
                                    "field 4 out of range (need a 8-bit value)",
                                )),
                            };

                        let clock_seq_hi_variant = clock_seq_hi_variant?;

                        let clock_seq_low = match f.get_item(4)?.cast::<PyInt>()?.extract::<u8>() {
                            Ok(clock_seq_low) => Ok(u128::from(clock_seq_low)),
                            Err(_) => Err(PyErr::new::<PyValueError, &str>(
                                "field 5 out of range (need a 8-bit value)",
                            )),
                        };

                        let clock_seq_low = clock_seq_low?;

                        let node = f.get_item(5)?.cast::<PyInt>()?.extract::<u128>()?;
                        if node >= (1 << 48) {
                            return Err(PyErr::new::<PyValueError, &str>(
                                "field 6 out of range (need a 48-bit value)",
                            ));
                        }

                        let clock_seq = clock_seq_hi_variant.wrapping_shl(8) | clock_seq_low;
                        let time_low = time_low.wrapping_shl(96);
                        let time_mid = time_mid.wrapping_shl(80);
                        let time_high_version = time_high_version.wrapping_shl(64);
                        let clock_seq = clock_seq.wrapping_shl(48);
                        let int = time_low | time_mid | time_high_version | clock_seq | node;
                        Ok(Uuid::from_u128(int))
                    }
                }
                (None, None, None, None, Some(int)) => Ok(Uuid::from_u128(int)),
                _ => Err(PyErr::new::<PyTypeError, &str>(
                    "one of the hex, bytes, bytes_le, fields, or int arguments must be given",
                )),
            };

            // As uuid.UUID does: a version, whichever form the value came in, overwrites the version bits and sets
            // the variant to RFC 4122's.
            let handle = match version {
                Some(v) => {
                    let mut builder = Builder::from_u128(result?.as_u128());
                    builder.set_variant(Variant::RFC4122).set_version(v);
                    builder.into_uuid()
                }
                None => result?,
            };
            Ok(UUID { handle })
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
            // Convert big endian to little endian
            b[0..4].reverse();
            b[4..6].reverse();
            b[6..8].reverse();
            PyBytes::new(py, &b)
        }

        #[getter]
        fn hex(&self) -> String {
            self.handle
                .simple()
                .encode_lower(&mut Uuid::encode_buffer())
                .to_string()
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
            let int = self.int();
            int.wrapping_shr(96) as u32
        }

        #[getter]
        fn time_mid(&self) -> u16 {
            let int = self.int();
            (int.wrapping_shr(80) & 0xffff) as u16
        }

        #[getter]
        fn time_hi_version(&self) -> u16 {
            let int = self.int();
            (int.wrapping_shr(64) & 0xffff) as u16
        }

        #[getter]
        fn clock_seq_hi_variant(&self) -> u8 {
            let int = self.int();
            (int.wrapping_shr(56) & 0xff) as u8
        }

        #[getter]
        fn clock_seq_low(&self) -> u8 {
            let int = self.int();
            (int.wrapping_shr(48) & 0xff) as u8
        }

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
            (self.int() & 0xffffffffffff) as u64
        }

        fn __str__(&self) -> PyResult<String> {
            Ok(self
                .handle
                .hyphenated()
                .encode_lower(&mut Uuid::encode_buffer())
                .to_string())
        }

        fn __repr__(&self) -> PyResult<String> {
            let s = self.__str__()?;
            Ok(format!("UUID('{}')", s))
        }

        fn __richcmp__(&self, other: UUID, op: CompareOp) -> PyResult<bool> {
            match op {
                CompareOp::Eq => Ok(self.handle == other.handle),
                CompareOp::Ne => Ok(self.handle != other.handle),
                CompareOp::Lt => Ok(self.handle < other.handle),
                CompareOp::Gt => Ok(self.handle > other.handle),
                CompareOp::Le => Ok(self.handle <= other.handle),
                CompareOp::Ge => Ok(self.handle >= other.handle),
            }
        }

        fn __hash__(&self) -> PyResult<isize> {
            let mut s = DefaultHasher::new();
            self.handle.hash(&mut s);
            let result = s.finish() as isize;

            Ok(result)
        }

        fn __int__(&self) -> PyResult<u128> {
            Ok(self.int())
        }

        pub fn __getstate__<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
            Ok(PyBytes::new(py, self.bytes()))
        }

        pub fn __setstate__(&mut self, py: Python, state: Py<PyAny>) -> PyResult<()> {
            let bytes_state = state.extract::<Bound<'_, PyBytes>>(py)?;
            let uuid_builder = Builder::from_slice(bytes_state.as_bytes());

            match uuid_builder {
                Ok(builder) => {
                    self.handle = builder.into_uuid();
                    Ok(())
                }
                Err(_) => Err(PyErr::new::<PyValueError, &str>(
                    "bytes is not a 16-char string",
                )),
            }
        }

        #[allow(clippy::type_complexity)]
        pub fn __getnewargs__<'py>(
            &self,
        ) -> PyResult<(
            Option<&str>,
            Option<&Bound<'py, PyBytes>>,
            Option<&Bound<'py, PyBytes>>,
            Option<&Bound<'py, PyTuple>>,
            Option<u128>,
            Option<u8>,
        )> {
            // hex, bytes, bytes_le, fields, int, version. The cheapest to compute valid call to new. The actual value
            // will be set by __setstate__ as part of unpickling.
            Ok((None, None, None, None, Some(0u128), None))
        }

        pub fn __copy__(&self) -> Self {
            self.clone()
        }

        pub fn __deepcopy__(&self, _memo: &Bound<PyDict>) -> Self {
            // fast bitwise copy instead of python's pickling process
            self.clone()
        }
    }

    /// Make a version 3 UUID from a namespace UUID and a name, hashed with MD5. `name` is bytes.
    #[pyfunction]
    fn uuid3(namespace: &UUID, name: &Bound<PyBytes>) -> UUID {
        UUID {
            handle: Uuid::new_v3(&namespace.handle, name.as_bytes()),
        }
    }

    /// Make a version 5 UUID from a namespace UUID and a name, hashed with SHA-1. `name` is bytes.
    #[pyfunction]
    fn uuid5(namespace: &UUID, name: &Bound<PyBytes>) -> UUID {
        UUID {
            handle: Uuid::new_v5(&namespace.handle, name.as_bytes()),
        }
    }

    /// Make `n` random version 4 UUIDs, without holding the GIL while generating them.
    #[pyfunction]
    fn uuid4_bulk(py: Python, n: usize) -> Vec<UUID> {
        py.detach(|| {
            iter::repeat_with(|| UUID {
                handle: Uuid::new_v4(),
            })
            .take(n)
            .collect()
        })
    }

    /// Make `n` random version 4 UUIDs as 32-character lowercase hex strings without hyphens, without holding the
    /// GIL while generating them.
    #[pyfunction]
    fn uuid4_as_strings_bulk(py: Python, n: usize) -> Vec<String> {
        py.detach(|| {
            iter::repeat_with(|| {
                (*Uuid::new_v4()
                    .simple()
                    .encode_lower(&mut Uuid::encode_buffer()))
                .to_string()
            })
            .take(n)
            .collect()
        })
    }

    /// Make a random version 4 UUID.
    #[pyfunction]
    fn uuid4() -> UUID {
        UUID {
            handle: Uuid::new_v4(),
        }
    }

    /// Make a version 1 UUID from the current time, a clock sequence and a node.
    ///
    /// Without `node`, uses `uuid.getnode()`: normally this machine's MAC address, which anyone seeing the UUID can
    /// read. `uuid_v1mc()` uses a random node instead. Without `clock_seq`, takes it from a process-wide counter.
    #[pyfunction]
    #[pyo3(signature = (node=None, clock_seq=None))]
    fn uuid1(py: Python, node: Option<u64>, clock_seq: Option<u16>) -> PyResult<UUID> {
        let node = match node {
            Some(node) => {
                let bytes = node.to_be_bytes();
                [bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7]]
            }
            _ => *MACHINE_NODE.get_or_try_init(py, || -> PyResult<[u8; 6]> {
                // Python's uuid.getnode(): this machine's MAC address, or a random 48-bit value if it has none.
                // It does not change while the process runs (CPython caches it too), so look it up once rather
                // than calling into Python on every uuid1().
                let node = PyModule::import(py, "uuid")?
                    .getattr("getnode")?
                    .call0()?
                    .extract::<u64>()?;
                let bytes = node.to_be_bytes();
                Ok([bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7]])
            })?,
        };
        Ok(match clock_seq {
            Some(clock_seq) => {
                // clock_seq is 14 bits in a version 1 UUID; the top two bits of the field hold the variant.
                let ts = Timestamp::from_gregorian_time(next_v1_ticks(), clock_seq & 0x3FFF);
                UUID {
                    handle: Uuid::new_v1(ts, &node),
                }
            }
            _ => UUID {
                handle: Uuid::now_v1(&node),
            },
        })
    }

    /// Make a version 1 UUID with a random node (multicast bit set) instead of this machine's MAC address, like
    /// Postgres' uuid_generate_v1mc(): time-based without identifying the machine.
    // Further reading:
    //   - https://www.postgresql.org/docs/current/uuid-ossp.html
    //   - https://supabase.com/blog/choosing-a-postgres-primary-key#uuidv1
    #[pyfunction]
    fn uuid_v1mc() -> PyResult<UUID> {
        Ok(UUID {
            handle: Uuid::now_v1(&random_node_id()?),
        })
    }

    /// Make `n` time-ordered version 7 UUIDs, without holding the GIL while generating them.
    #[pyfunction]
    fn uuid7_bulk(py: Python, n: usize) -> Vec<UUID> {
        py.detach(|| {
            iter::repeat_with(|| UUID {
                handle: Uuid::now_v7(),
            })
            .take(n)
            .collect()
        })
    }

    /// Make `n` time-ordered version 7 UUIDs as 32-character lowercase hex strings without hyphens, without holding
    /// the GIL while generating them.
    #[pyfunction]
    fn uuid7_as_strings_bulk(py: Python, n: usize) -> Vec<String> {
        py.detach(|| {
            iter::repeat_with(|| {
                (*Uuid::now_v7()
                    .simple()
                    .encode_lower(&mut Uuid::encode_buffer()))
                .to_string()
            })
            .take(n)
            .collect()
        })
    }

    /// Make a time-ordered version 7 UUID. UUIDs from one process increase in creation order, across all threads.
    #[pyfunction]
    fn uuid7() -> UUID {
        UUID {
            handle: Uuid::now_v7(),
        }
    }
}
