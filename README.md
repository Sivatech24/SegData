# SegData Archive 0.3.0

Incremental document ingestion for large corpora, with two outputs:

- `training/*.jsonl`: UTF-8 JSONL shards for sequential ML training reads.
- `archive/segments/*.zst`: independent Zstandard-compressed archival shards (default level 19; max level 22).
- `state.sqlite3`: persistent incremental index and transaction state (SQLite WAL + FULL synchronous commits).
- `reports/`: per-file outcome reports and human-readable failure/skip list.
- `logs/`: operational logs.

Supported inputs: PDF, EPUB, DOCX, HTML, JSON, CSV, Markdown, plain text, and common source/config formats.

## Incremental use

Always reuse the same output directory to extend an existing dataset:

```bash
segdata ingest /data/documents /data/segdata-output
# Later, add files to /data/documents and run the exact same command again.
segdata ingest /data/documents /data/segdata-output
```

By default, SegData skips previously processed files when relative path, size, and nanosecond mtime match. This avoids reading/parsing large unchanged documents and is optimized for speed. New or changed files are content-hashed with SHA-256 and processed. If you need to detect edits that preserve both file size and mtime, use:

```bash
segdata ingest /data/documents /data/segdata-output --verify-existing-hashes
```

That option re-reads every existing file to compare SHA-256, so it is safer for adversarial or unusual filesystems but slower for multi-terabyte scans.

If a source file changes, its previous records remain in immutable historical shards. Export only the current version of each source for training:

```bash
segdata export-active /data/segdata-output /data/training/current.jsonl
```

This verifies each training shard and filters out records whose source SHA-256 is no longer the active indexed version. Do not concatenate all historical shards blindly after modifying source files.

## Install

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install segdata-archive
```

For local development:

```bash
pip install -e ".[dev]"
pytest -q
```

The default package is a portable Python wheel and uses `python-zstandard` (which itself uses native code). The optional C++17 wrapper in `native/codec.cpp` is experimental and disabled by default. To try compiling it, install `pybind11` and system `libzstd` development headers, then run `pip install pybind11` followed by `SEGDATA_BUILD_NATIVE=1 pip install --no-build-isolation .`.

## CLI

```bash
segdata ingest INPUT_FOLDER OUTPUT_FOLDER \
  --workers 6 --segment-files 8 --chunk-chars 12000 --zstd-level 19 \
  --backup-local /backup/segdata

segdata verify OUTPUT_FOLDER
segdata recover OUTPUT_FOLDER
segdata export-active OUTPUT_FOLDER /path/to/current-training.jsonl
```

Use `--zstd-level 22` for maximum compression (slower). Level 19 is the recommended speed/ratio compromise. JSONL training shards remain uncompressed for fast reads.

## Per-file status

Every discovered file gets a status row: `processed`, `unchanged`, `empty`, `unsupported`, or `failed`. The reports include `reports/file_status.jsonl`, `reports/summary.json`, and `reports/failures_and_skips.txt`. Full tracebacks are written to `logs/segdata.log`. Failed files are retried on the next run; unchanged successful/empty/unsupported files are not repeatedly parsed.

## Backup

`--backup-local` mirrors immutable archive and training shards, writes a consistent SQLite snapshot using SQLite's backup API, and copies the journal/reports. A backup failure is logged and causes the command to fail; rerunning the same command retries synchronization even if no new source files were added.

Cloud replication is deliberately provider-neutral in this package. Use a separate object-store replication job with immutable/versioned objects, server-side encryption, retries, checksum verification, and scheduled restore tests. Do not store cloud credentials in the repository or logs.

## GitHub Actions and PyPI releases

This repository includes:

- `.github/workflows/ci.yml`: tests on Python 3.10–3.13 and builds distributions.
- `.github/workflows/testpypi.yml`: manual TestPyPI publishing using OIDC.
- `.github/workflows/release.yml`: tag-triggered PyPI publishing using OIDC Trusted Publishing.
- `.github/dependabot.yml`: monthly dependency and Actions update PRs.

### Configure PyPI Trusted Publishing

1. Create the PyPI project (or configure a pending publisher) at PyPI.
2. In PyPI project settings → Publishing, add a GitHub publisher with your exact GitHub owner, repository, workflow filename `release.yml`, and environment `pypi`.
3. In GitHub repository Settings → Environments, create `pypi`; require approval from trusted maintainers and restrict deployment to release tags/approved branches.
4. For TestPyPI, separately configure a trusted publisher with workflow `testpypi.yml` and environment `testpypi` on TestPyPI.
5. Never add a PyPI API token to GitHub secrets. The workflow uses GitHub OIDC and short-lived publishing credentials.

The release workflow builds and validates distributions in a job without OIDC permissions, transfers the artifacts, and publishes them in a separate minimal job. All third-party Actions are pinned to full commit SHAs. Keep those pins updated through reviewed Dependabot PRs.

### Release versioning

Update the version in `pyproject.toml` and `segdata/__init__.py` together. Commit, create a signed/protected tag matching the version, and push it:

```bash
git tag -s v0.3.0 -m "SegData 0.3.0"
git push origin v0.3.0
```

The workflow rejects tags whose version does not match `pyproject.toml`. Never reuse or overwrite a version already published to PyPI.

Recommended SemVer policy: patch = compatible bug fixes; minor = backward-compatible features; major = breaking changes. Protect `main` and `v*` tags, require CI, review release diffs, and enable 2FA for maintainers.

## Data integrity and limitations

- Every segment has CRC32 and SHA-256 checks; `verify` checks compressed archive and matching JSONL payloads.
- Segment files are immutable and independently compressed. One corrupt segment should not prevent other segments from being read/verified.
- SQLite's transaction is authoritative for committed segments. `recover` removes temp files and reports orphan files; it never deletes orphan data automatically.
- Checksums detect damage but cannot reconstruct it. Maintain independent backup copies and regularly test restores.
- This is an early implementation, not a certified 1-TB production system. Test on copies and benchmark with representative files before large-scale use.
- PDF text extraction does not OCR scanned PDFs. EPUB extracts chapter text. The current extractors flatten some layout/formatting.
- A single very large document is currently parsed into memory before chunking. Add page/chapter streaming before processing exceptionally large individual documents.
- Batches are limited by file count, not byte size. Use small `--segment-files` (e.g. 4–8) when documents are large. A byte-targeted streaming batcher is a key next hardening task.
- Do not run multiple writers against the same output directory simultaneously.
- CUDA is not enabled: general document parsing and storage are usually I/O/CPU bound; GPU transfer overhead often outweighs any benefit.
