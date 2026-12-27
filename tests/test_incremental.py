import json
from pathlib import Path

from segdata.engine import Ingestor, verify_archive, export_active_jsonl


def run_ingest(source: Path, output: Path):
    engine = Ingestor(output, workers=2, segment_files=1, zstd_level=3)
    try:
        return engine.ingest(source)
    finally:
        engine.close()


def read_jsonl(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_incremental_addition_skips_existing_files(tmp_path):
    source = tmp_path / "input"
    output = tmp_path / "archive"
    source.mkdir()
    (source / "first.txt").write_text("first document", encoding="utf-8")

    first = run_ingest(source, output)
    assert first["processed"] == 1
    assert first["records"] == 1

    second = run_ingest(source, output)
    assert second["processed"] == 0
    assert second["unchanged"] == 1

    (source / "second.txt").write_text("second document", encoding="utf-8")
    third = run_ingest(source, output)
    assert third["processed"] == 1
    assert third["unchanged"] == 1
    assert third["records"] == 1

    report = verify_archive(output)
    assert not report["corrupt"]
    assert not report["missing"]
    assert len(report["valid"]) == 2


def test_changed_source_keeps_history_but_active_export_filters_old_version(tmp_path):
    source = tmp_path / "input"
    output = tmp_path / "archive"
    source.mkdir()
    doc = source / "notes.txt"
    doc.write_text("old content", encoding="utf-8")
    run_ingest(source, output)

    doc.write_text("new content with a different length", encoding="utf-8")
    result = run_ingest(source, output)
    assert result["processed"] == 1

    exported = tmp_path / "active.jsonl"
    stats = export_active_jsonl(output, exported)
    records = read_jsonl(exported)
    assert stats["exported_records"] == 1
    assert stats["excluded_historical_records"] == 1
    assert records[0]["text"] == "new content with a different length"


def test_unsupported_file_is_reported_not_silently_ignored(tmp_path):
    source = tmp_path / "input"
    output = tmp_path / "archive"
    source.mkdir()
    (source / "payload.bin").write_bytes(b"not a supported document")
    result = run_ingest(source, output)
    assert result["unsupported"] == 1
    report = (output / "reports" / "failures_and_skips.txt").read_text(encoding="utf-8")
    assert "payload.bin" in report
    assert "UNSUPPORTED" in report


def test_empty_text_is_reported(tmp_path):
    source = tmp_path / "input"
    output = tmp_path / "archive"
    source.mkdir()
    (source / "empty.txt").write_text("   \n", encoding="utf-8")
    result = run_ingest(source, output)
    assert result["empty"] == 1
    report = (output / "reports" / "failures_and_skips.txt").read_text(encoding="utf-8")
    assert "empty.txt" in report


def test_strict_hash_mode_detects_same_size_same_mtime_edit(tmp_path):
    source = tmp_path / "input"
    output = tmp_path / "archive"
    source.mkdir()
    doc = source / "same.txt"
    doc.write_text("aaaa", encoding="utf-8")
    run_ingest(source, output)
    original = doc.stat()
    doc.write_text("bbbb", encoding="utf-8")
    import os
    os.utime(doc, ns=(original.st_atime_ns, original.st_mtime_ns))

    # Speed-first mode trusts unchanged stat metadata. Strict mode hashes and catches it.
    fast = run_ingest(source, output)
    assert fast["unchanged"] == 1

    engine = Ingestor(output, workers=2, segment_files=1, zstd_level=3)
    try:
        strict = engine.ingest(source, verify_existing_hashes=True)
    finally:
        engine.close()
    assert strict["processed"] == 1
    exported = tmp_path / "strict-active.jsonl"
    export_active_jsonl(output, exported)
    records = read_jsonl(exported)
    assert len(records) == 1
    assert records[0]["text"] == "bbbb"


def test_local_backup_contains_index_and_shards(tmp_path):
    source = tmp_path / "input"
    output = tmp_path / "archive"
    backup = tmp_path / "backup"
    source.mkdir()
    (source / "one.txt").write_text("backup me", encoding="utf-8")
    engine = Ingestor(output, workers=1, segment_files=1, zstd_level=3, backup_local=backup)
    try:
        result = engine.ingest(source)
    finally:
        engine.close()
    assert result["processed"] == 1
    assert (backup / "state.sqlite3").exists()
    assert list((backup / "archive" / "segments").glob("*.zst"))
    assert list((backup / "training").glob("*.jsonl"))


def test_bad_pdf_is_logged_and_reported_as_failed(tmp_path):
    source = tmp_path / "input"
    output = tmp_path / "archive"
    source.mkdir()
    (source / "broken.pdf").write_bytes(b"this is not a PDF file")
    result = run_ingest(source, output)
    assert result["failed"] == 1
    report = (output / "reports" / "failures_and_skips.txt").read_text(encoding="utf-8")
    assert "broken.pdf" in report
    log = (output / "logs" / "segdata.log").read_text(encoding="utf-8")
    assert "FAILED broken.pdf" in log


def test_corrupt_training_shard_is_detected(tmp_path):
    source = tmp_path / "input"
    output = tmp_path / "archive"
    source.mkdir()
    (source / "one.txt").write_text("integrity check", encoding="utf-8")
    run_ingest(source, output)
    shard = next((output / "training").glob("*.jsonl"))
    data = bytearray(shard.read_bytes())
    data[len(data) // 2] ^= 0x01
    shard.write_bytes(data)
    report = verify_archive(output)
    assert len(report["corrupt"]) == 1
    assert not report["missing"]


def test_symlink_is_reported_as_unsupported(tmp_path):
    source = tmp_path / "input"
    output = tmp_path / "archive"
    source.mkdir()
    target = tmp_path / "outside.txt"
    target.write_text("do not follow", encoding="utf-8")
    link = source / "linked.txt"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        return
    result = run_ingest(source, output)
    assert result["unsupported"] == 1
    report = (output / "reports" / "failures_and_skips.txt").read_text(encoding="utf-8")
    assert "Symbolic links are not followed" in report
