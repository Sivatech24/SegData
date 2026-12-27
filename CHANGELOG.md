# Changelog

## 0.3.0

- Added incremental scanning: existing unchanged files are skipped before document parsing.
- Added optional full re-hashing of unchanged files for strict source verification.
- Added active JSONL export to filter historical records from superseded source versions.
- Added CI, TestPyPI, PyPI Trusted Publishing release workflows, action SHA pinning, and Dependabot configuration.
- Made the C++ extension opt-in so default wheels remain portable; Python zstandard remains the default native compression path.
