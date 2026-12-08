fastuuid
========

.. image:: https://github.com/fastuuid/fastuuid/actions/workflows/ci-cd.yml/badge.svg
    :target: https://github.com/fastuuid/fastuuid/actions/workflows/ci-cd.yml

fastuuid is a fast replacement for most of Python's ``uuid`` module, written in Rust on top of the
`uuid <https://crates.io/crates/uuid>`_ crate. It makes and parses UUIDs of versions 1, 3, 4, 5 and 7, typically
4-20 times faster than the standard library, and adds bulk functions for making many at once.

Its ``UUID`` class has the same constructor, properties and comparisons as ``uuid.UUID``, but it is a separate
class, not a subclass: see `Differences from the uuid module`_ before swapping it in.

Supported on CPython 3.11 to 3.15, including the free-threaded builds of 3.14 and 3.15.

Install
-------

.. code-block:: bash

    pip install fastuuid

Wheels are published for Linux (x86-64, i686, aarch64 and armv7; glibc and musl 1.2+), macOS (Intel, Apple
silicon and universal2) and Windows (x64, x86 and Arm64). Elsewhere pip builds from source, which needs Rust 1.89
or newer.

Usage
-----

.. code-block:: python

    from fastuuid import UUID, uuid4, uuid7, uuid5

    u = uuid4()
    str(u)                          # '9b1c6e0a-...'
    u.hex, u.int, u.bytes, u.version

    UUID("12345678-1234-5678-1234-567812345678")
    UUID(int=0x12345678123456781234567812345678)

    uuid7()                         # time-ordered: sorts by creation time
    uuid5(UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8"), b"example.org")  # name as bytes

    # Many at once: generated without holding the GIL
    from fastuuid import uuid4_bulk, uuid4_as_strings_bulk
    uuid4_bulk(10_000)              # list of UUID
    uuid4_as_strings_bulk(10_000)   # list of 32-character hex strings, no hyphens

API
---

``UUID(hex=None, bytes=None, bytes_le=None, fields=None, int=None, version=None)``
    As ``uuid.UUID``: exactly one of ``hex``, ``bytes``, ``bytes_le``, ``fields`` or ``int``. Properties ``hex``,
    ``int``, ``bytes``, ``bytes_le``, ``urn``, ``fields``, ``time_low``, ``time_mid``, ``time_hi_version``,
    ``clock_seq_hi_variant``, ``clock_seq_low``, ``time``, ``node``, ``variant`` and ``version``. Hashable,
    orderable, copyable and picklable.

``uuid1(node=None, clock_seq=None)``
    Version 1: timestamp, clock sequence and node. Without ``node``, the node is ``uuid.getnode()``, normally this
    machine's MAC address, so anyone who sees the UUID can identify the machine. Use ``uuid_v1mc()`` to avoid that.

``uuid_v1mc()``
    Version 1 with a random node (multicast bit set), like Postgres' ``uuid_generate_v1mc()``: time-based, without
    exposing the MAC address.

``uuid3(namespace, name)``, ``uuid5(namespace, name)``
    Name-based versions 3 (MD5) and 5 (SHA-1). ``namespace`` is a ``fastuuid.UUID``; ``name`` is ``bytes``.

``uuid4()``, ``uuid4_bulk(n)``, ``uuid4_as_strings_bulk(n)``
    Random. The bulk functions return a list of ``n``, as ``UUID`` objects or as 32-character lowercase hex strings
    without hyphens.

``uuid7()``, ``uuid7_bulk(n)``, ``uuid7_as_strings_bulk(n)``
    Unix-time ordered, as in RFC 9562. UUIDs from one process increase in creation order, across all threads.

Differences from the uuid module
--------------------------------

- **Not a subclass of** ``uuid.UUID``. ``isinstance(u, uuid.UUID)`` is ``False``, and a ``fastuuid.UUID`` never
  equals a ``uuid.UUID`` with the same value; ordering comparisons between them raise ``TypeError``. Libraries
  that check for ``uuid.UUID``, such as Django's ``UUIDField`` and SQLAlchemy's ``Uuid``, reject it. Convert where
  needed with ``uuid.UUID(int=u.int)``.
- ``uuid3()`` and ``uuid5()`` take ``name`` as ``bytes``, not ``str``: encode first.
- Hex strings must have hyphens in the standard places, if any: ``uuid.UUID`` drops hyphens wherever they are.
  Upper-case ``URN:UUID:`` prefixes are accepted; ``urn:uuid:`` combined with braces is not.
- ``uuid1()`` without ``clock_seq`` takes the clock sequence from a process-wide counter that starts at a random
  value, rather than picking a random one per call.
- ``version=`` accepts 1 to 8 on every Python; ``uuid.UUID`` accepts 6 to 8 only from Python 3.14.
- Not provided: ``is_safe``, ``clock_seq``, ``getnode()``, ``uuid6()``, ``uuid8()``, and the ``NAMESPACE_*``,
  ``NIL`` and ``MAX`` constants (use ``fastuuid.UUID(str(uuid.NAMESPACE_DNS))`` and so on).
- ``hash(u)`` differs from the standard library's for the same value.

Threads and free-threaded Python
--------------------------------

All functions are safe to call from many threads at once. On the free-threaded builds (``python3.14t``,
``python3.15t``) fastuuid runs without the GIL, so calls on different threads run in parallel. The bulk
functions release the GIL on the standard builds while they generate.

Random values come from the operating system, so a process forked by ``multiprocessing``, gunicorn or celery
does not repeat its parent's UUIDs.

Performance
-----------

Time per call, CPython 3.15.2 on Windows x86-64, standard library ``uuid`` against fastuuid 0.15.0:

====================  ==========  ==========  ========
Operation             uuid        fastuuid    Speed-up
====================  ==========  ==========  ========
``uuid4()``           597 ns      77 ns       7.7x
``uuid7()``           1067 ns     120 ns      8.9x
``uuid1()``           1627 ns     81 ns       20x
``uuid5(ns, name)``   1550 ns     139 ns      11x
``UUID(hex_string)``  700 ns      68 ns       10x
``str(u)``            354 ns      82 ns       4.3x
``u.bytes``           63 ns       29 ns       2.2x
====================  ==========  ==========  ========

The benchmark suite compares the two on your machine: ``uv run pytest tests/test_benchmarks.py`` (see below).

Contributing
------------

Every pull request is tested on Linux, macOS and Windows for each supported Python, and the wheels are built for
every platform. PRs are welcome.

Development needs Rust and `uv <https://docs.astral.sh/uv/>`_. ``uv run`` builds the extension, rebuilding when
the Rust sources change, and installs the development tools:

.. code-block:: bash

    uv run pytest                              # all tests, including benchmarks
    uv run pytest --benchmark-disable          # skip the benchmark timing
    uv run --python 3.15t pytest               # another Python: 3.11 to 3.15, or 3.14t/3.15t free-threaded
    uv run ruff format . && uv run ruff check .
    uv run ty check                            # type-checks the tests against fastuuid.pyi
    cargo fmt && cargo clippy --all-targets -- -D warnings

To test every supported Python, as CI does, install them, then give each its own environment so switching does not
rebuild one shared ``.venv`` each time. ``+gil`` asks for the standard build, as a plain ``3.14`` may find a
free-threaded one; uv does not download for ``+gil``, hence the install:

.. code-block:: bash

    uv python install 3.11 3.12 3.13 3.14 3.14t 3.15 3.15t
    for v in 3.11+gil 3.12+gil 3.13+gil 3.14+gil 3.14t 3.15+gil 3.15t; do
        UV_PROJECT_ENVIRONMENT=.venv-$v uv run --python $v pytest --benchmark-disable || break
    done

The property-based tests run 2,000 examples each by default (the ``ci`` Hypothesis profile). Set
``HYPOTHESIS_PROFILE=dev`` for 100 while iterating.

The Rust code is in ``src/lib.rs``; ``fastuuid.pyi`` holds the type hints and must be kept in step with it.
``build.rs`` exposes PyO3's ``Py_GIL_DISABLED`` setting to the code, for the parts that differ on free-threaded
Python.

Releasing
---------

1. Update dependencies if due: ``cargo update`` and ``uv lock --upgrade``, then run the checks above.
2. Set the new version in ``Cargo.toml`` (the package takes its version from there), give its ``CHANGELOG.md``
   section the release date, and merge to ``master``. Note changes in ``CHANGELOG.md`` as they are merged, under
   the next version.
3. Tag the merge commit with the bare version number, for example ``0.15.0``, and push the tag. CI builds every
   wheel and the sdist, and publishes them to PyPI once all of them have built.
4. Create the GitHub release for the tag, with that version's ``CHANGELOG.md`` section as its notes.
