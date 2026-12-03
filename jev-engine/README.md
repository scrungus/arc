# Jev development engine

Build from this directory with Rust 1.91.1, using `cargo build --release --locked`.
The verified static Linux x86-64 binary was built with
`rust@sha256:45c1c35cd364b8055e9e86f8ecd3e8c874b2dcb658d8a4f94b5d111aa0d651a2`.
Copy it to `dist/jev-engine` and check its SHA-256 against `jev-engine.sha256`.
The lockfile pins the bundled SQLite library and crate checksums. Run
`cargo test --release --locked` for rollback, failure and negative-result tests.

From the extracted directory, run a local smoke check:
```sh
echo '{"op":"stats","scope":"demo"}' | ./dist/jev-engine demo.sqlite
```
For scored searches, provision the pinned Winnow backend on loopback port 11435 inside the scorer environment. Mount adapter/engine_adapter.py and adapter/trial.py read-only under /code, with /usr/bin/python3 available. Send one JSON request per invocation:
```sh
echo '{"op":"upsert","scope":"demo","id":"1","text":"The box contains a key."}' | ./dist/jev-engine demo.sqlite
echo '{"op":"search","scope":"demo","query":"There is a key in the box.","predicate":"is supported by","top_k":1}' | ./dist/jev-engine demo.sqlite
```
The network-free fault-injection harness expects the executable at /code/jev-engine and tests/fixture_adapter.py at /code/engine_adapter.py inside an isolated test container. Run tests/packaged.py there with Python 3.
