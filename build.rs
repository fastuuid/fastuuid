// Makes PyO3's configuration flags, such as `Py_GIL_DISABLED` for free-threaded Python, visible to this crate's
// `#[cfg]` attributes.
fn main() {
    pyo3_build_config::use_pyo3_cfgs();
}
