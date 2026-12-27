from __future__ import annotations
import hashlib, json, logging, os, sqlite3, time, uuid, zlib, shutil, traceback
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from .extractors import extract, flatten_parts, SUPPORTED
from .codec import compress, decompress

def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

def sha256(data: bytes):
    return hashlib.sha256(data).hexdigest()

def fsync_dir(path: Path):
    try:
        fd = os.open(str(path), os.O_RDONLY)
        try: os.fsync(fd)
        finally: os.close(fd)
    except OSError:
        pass

def atomic_write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    with open(tmp, "wb") as f:
        f.write(data); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)
    fsync_dir(path.parent)

def setup_logger(root):
    logdir = root / "logs"; logdir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("segdata")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(process)d %(threadName)s %(message)s")
    fh = logging.FileHandler(logdir / "segdata.log", encoding="utf-8")
    fh.setFormatter(fmt); logger.addHandler(fh)
    sh = logging.StreamHandler(); sh.setFormatter(fmt); logger.addHandler(sh)
    return logger

class StateDB:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=60)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS files(
          path TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER, source_sha256 TEXT,
          status TEXT NOT NULL, error TEXT, updated REAL, record_count INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS segments(
          id TEXT PRIMARY KEY, archive_file TEXT NOT NULL, training_file TEXT NOT NULL,
          records INTEGER NOT NULL, raw_bytes INTEGER NOT NULL, compressed_bytes INTEGER NOT NULL,
          crc32 TEXT NOT NULL, sha256 TEXT NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS events(
          id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL NOT NULL, level TEXT NOT NULL,
          path TEXT, event TEXT NOT NULL, detail TEXT);
        """)
        self.db.commit()
    def event(self, level, path, event, detail=""):
        self.db.execute("INSERT INTO events(time,level,path,event,detail) VALUES(?,?,?,?,?)",
                        (time.time(),level,path,event,str(detail)[:8000]))
        self.db.commit()
    def close(self): self.db.close()

class Ingestor:
    def __init__(self, output, chunk_chars=12000, segment_files=32,
                 zstd_level=19, workers=None, backup_local=None):
        self.root = Path(output).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.train = self.root/"training"; self.archive = self.root/"archive"/"segments"
        self.reports = self.root/"reports"; self.logs = self.root/"logs"
        for p in (self.train,self.archive,self.reports,self.logs): p.mkdir(parents=True,exist_ok=True)
        self.chunk_chars = max(1000, int(chunk_chars))
        self.segment_files = max(1, int(segment_files))
        self.zstd_level = max(1, min(22, int(zstd_level)))
        self.workers = workers or max(2, min(8, os.cpu_count() or 2))
        self.backup_local = Path(backup_local).resolve() if backup_local else None
        if self.backup_local and (self.backup_local == self.root or self.backup_local in self.root.parents or self.root in self.backup_local.parents):
            raise ValueError("backup destination must be separate from and outside the archive directory")
        self.logger = setup_logger(self.root)
        self.state = StateDB(self.root/"state.sqlite3")
        self.journal = self.root/"journal.jsonl"

    def _journal(self, obj):
        line = (canonical({"time":time.time(), **obj})+"\n").encode()
        with open(self.journal,"ab") as f:
            f.write(line); f.flush(); os.fsync(f.fileno())

    def _discover(self, source, recursive):
        iterator = source.rglob("*") if recursive else source.glob("*")
        for p in iterator:
            if p.is_file():
                yield p

    def _record_file_status(self, path, status, size=0, mtime=0, digest=None, error=None, count=0):
        self.state.db.execute("""INSERT INTO files(path,size,mtime_ns,source_sha256,status,error,updated,record_count)
          VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET
          size=excluded.size,mtime_ns=excluded.mtime_ns,source_sha256=excluded.source_sha256,
          status=excluded.status,error=excluded.error,updated=excluded.updated,record_count=excluded.record_count""",
          (path,size,mtime,digest,status,error,time.time(),count))
        self.state.db.commit()

    def _process_one(self, path, source, known_state, verify_existing_hashes=False):
        rel = path.relative_to(source).as_posix()
        st = None
        digest = None
        try:
            if path.is_symlink():
                return {"path":rel,"status":"unsupported","error":"Symbolic links are not followed for safety",
                        "records":[],"size":0,"mtime":0,"sha":None}
            st = path.stat()
            previous = known_state.get(rel)
            # Fast incremental path: matching size + nanosecond mtime avoids both hashing and parsing.
            # Set verify_existing_hashes=True to hash every existing file on every run.
            if previous and previous[0] == st.st_size and previous[1] == st.st_mtime_ns and previous[3] in {"processed", "empty", "unsupported"} and not verify_existing_hashes:
                return {"path":rel,"status":"unchanged","records":[],"size":st.st_size,
                        "mtime":st.st_mtime_ns,"sha":previous[2]}
            if path.suffix.lower() not in SUPPORTED:
                return {"path":rel,"status":"unsupported","error":f"Unsupported file type: {path.suffix or '[no extension]'}",
                        "records":[],"size":st.st_size,"mtime":st.st_mtime_ns,"sha":None}
            # Hash changed/new supported files in bounded 8 MiB blocks.
            h = hashlib.sha256()
            with path.open("rb") as f:
                for block in iter(lambda:f.read(8*1024*1024),b""): h.update(block)
            digest = h.hexdigest()
            if previous and previous[0] == st.st_size and previous[1] == st.st_mtime_ns and previous[2] == digest and previous[3] in {"processed", "empty", "unsupported"}:
                return {"path":rel,"status":"unchanged","records":[],"size":st.st_size,
                        "mtime":st.st_mtime_ns,"sha":digest}
            parts, kind = extract(path)
            parts = flatten_parts(parts)
            records=[]
            for part in parts:
                text = part.get("text","")
                if not text.strip(): continue
                # Character chunks preserve source section metadata.
                for start in range(0,len(text),self.chunk_chars):
                    chunk=text[start:start+self.chunk_chars]
                    records.append({
                      "schema_version":"1.0","record_id":uuid.uuid4().hex,
                      "source":{"path":rel,"type":kind,"size_bytes":st.st_size,
                                "mtime_ns":st.st_mtime_ns,"sha256":digest},
                      "section":part.get("section","document"),
                      "section_title":part.get("title"),
                      "chunk_index":len(records),"text":chunk,
                      "text_sha256":sha256(chunk.encode("utf-8")),
                      "ingested_unix":time.time()
                    })
            # Detect concurrent edits: never commit text extracted from a moving source file.
            after = path.stat()
            if after.st_size != st.st_size or after.st_mtime_ns != st.st_mtime_ns:
                raise RuntimeError("source changed while being processed; rerun ingestion")
            status = "processed" if records else "empty"
            return {"path":rel,"status":status,"records":records,"size":st.st_size,"mtime":st.st_mtime_ns,"sha":digest}
        except Exception as exc:
            return {"path":rel,"status":"failed","error":f"{type(exc).__name__}: {exc}",
                    "traceback":traceback.format_exc(),"records":[],
                    "size":st.st_size if st else 0,"mtime":st.st_mtime_ns if st else 0,"sha":digest}

    def ingest(self, folder, recursive=True, verify_existing_hashes=False):
        source=Path(folder).resolve()
        if not source.is_dir(): raise NotADirectoryError(source)
        if self.root == source or source in self.root.parents:
            raise ValueError("output directory must not be inside the input directory")
        if self.backup_local and (self.backup_local == source or source in self.backup_local.parents):
            raise ValueError("backup destination must not be inside the input directory")
        summary={"discovered":0,"processed":0,"unchanged":0,"empty":0,"unsupported":0,"failed":0,"records":0}
        batch=[]
        # Read the existing index once. Workers receive an immutable snapshot and never touch SQLite.
        known_state = {row[0]: (row[1], row[2], row[3], row[4]) for row in
                       self.state.db.execute("SELECT path,size,mtime_ns,source_sha256,status FROM files")}
        # Bounded executor map: don't load a 1-TB directory listing or all documents into RAM.
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            paths=self._discover(source,recursive)
            pending=[]
            for path in paths:
                summary["discovered"]+=1
                pending.append(pool.submit(self._process_one,path,source,known_state,verify_existing_hashes))
                if len(pending)>=self.workers*2:
                    result=pending.pop(0).result()
                    self._handle_result(result,summary,batch)
                    if len(batch)>=self.segment_files: self._commit_batch(batch); batch=[]
            for fut in pending:
                self._handle_result(fut.result(),summary,batch)
                if len(batch)>=self.segment_files: self._commit_batch(batch); batch=[]
        if batch: self._commit_batch(batch)
        self._write_reports(summary)
        if self.backup_local:
            self._sync_backup_all()
        self.logger.info("Ingestion finished: %s",summary)
        return summary

    def _handle_result(self,r,summary,batch):
        status=r["status"]
        # SQLite is accessed only by the coordinator thread. Workers never share its connection.
        if status == "unchanged":
            summary["unchanged"] += 1
            return
        if status=="failed":
            summary["failed"]+=1
            self.logger.error("FAILED %s: %s\n%s",r["path"],r.get("error"),r.get("traceback",""))
            self.state.event("ERROR",r["path"],"file_failed",r.get("error"))
            self._record_file_status(r["path"],"failed",r.get("size",0),r.get("mtime",0),r.get("sha"),r.get("error"))
        elif status=="unsupported":
            summary["unsupported"]+=1
            self.logger.warning("UNSUPPORTED %s: %s",r["path"],r["error"])
            self.state.event("WARNING",r["path"],"unsupported",r["error"])
            self._record_file_status(r["path"],"unsupported",r["size"],r["mtime"],r["sha"],r["error"])
        else:
            if status=="empty":
                summary["empty"]+=1
                self.state.event("WARNING",r["path"],"empty_extraction","No non-whitespace text extracted")
            else:
                summary["processed"]+=1
            summary["records"]+=len(r["records"])
            if r["records"]:
                batch.append(r)
            else:
                self._record_file_status(r["path"],status,r["size"],r["mtime"],r["sha"],None,0)

    def _commit_batch(self,batch):
        all_records=[rec for file_result in batch for rec in file_result["records"]]
        if not all_records: return
        sid=f"{int(time.time()*1e6)}-{uuid.uuid4().hex[:10]}"
        raw=b"".join((canonical(rec)+"\n").encode("utf-8") for rec in all_records)
        packed=compress(raw,self.zstd_level)
        crc=f"{zlib.crc32(raw)&0xffffffff:08x}"
        digest=sha256(raw)
        archive_rel=f"archive/segments/{sid}.zst"
        train_rel=f"training/{sid}.jsonl"
        # Both files are independently atomically installed before DB commit.
        atomic_write(self.root/archive_rel,packed)
        atomic_write(self.root/train_rel,raw)
        self._journal({"event":"batch_files_written","segment":sid,"archive":archive_rel,"training":train_rel})
        # Promote file statuses and register the segment in one FULL-synchronous SQLite transaction.
        with self.state.db:
            self.state.db.execute("""INSERT INTO segments VALUES(?,?,?,?,?,?,?,?,?)""",
              (sid,archive_rel,train_rel,len(all_records),len(raw),len(packed),crc,digest,time.time()))
            for fr in batch:
                self.state.db.execute("""INSERT INTO files(path,size,mtime_ns,source_sha256,status,error,updated,record_count)
                  VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET
                  size=excluded.size,mtime_ns=excluded.mtime_ns,source_sha256=excluded.source_sha256,
                  status=excluded.status,error=NULL,updated=excluded.updated,record_count=excluded.record_count""",
                  (fr["path"],fr["size"],fr["mtime"],fr["sha"],"processed",None,time.time(),len(fr["records"])))
        self._journal({"event":"batch_committed","segment":sid,"records":len(all_records)})
        self.logger.info("Committed segment %s: %d records, %d -> %d bytes",sid,len(all_records),len(raw),len(packed))
    def _sync_backup_all(self):
        """Mirror immutable shards and create a transactionally consistent SQLite backup."""
        destination = self.backup_local
        try:
            rows = self.state.db.execute("SELECT archive_file,training_file FROM segments").fetchall()
            for rel in (x for pair in rows for x in pair):
                src = self.root / rel
                dst = destination / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists() and dst.stat().st_size == src.stat().st_size:
                    continue
                tmp = dst.with_name(dst.name + ".tmp-" + uuid.uuid4().hex)
                with src.open("rb") as inp, tmp.open("wb") as out:
                    shutil.copyfileobj(inp, out, length=8*1024*1024)
                    out.flush(); os.fsync(out.fileno())
                os.replace(tmp, dst); fsync_dir(dst.parent)
            # sqlite backup API includes committed WAL pages; never raw-copy a live DB/WAL pair.
            destination.mkdir(parents=True, exist_ok=True)
            db_tmp = destination / ("state.sqlite3.tmp-" + uuid.uuid4().hex)
            backup_db = sqlite3.connect(db_tmp)
            try:
                self.state.db.backup(backup_db)
                backup_db.commit()
            finally:
                backup_db.close()
            with db_tmp.open("rb") as f: os.fsync(f.fileno())
            os.replace(db_tmp, destination / "state.sqlite3")
            if self.journal.exists():
                atomic_write(destination / "journal.jsonl", self.journal.read_bytes())
            for rel in ("reports/summary.json", "reports/file_status.jsonl", "reports/failures_and_skips.txt"):
                src = self.root / rel
                if src.exists(): atomic_write(destination / rel, src.read_bytes())
            self.logger.info("Local backup synchronized: %s", destination)
        except Exception:
            self.logger.exception("LOCAL BACKUP FAILED: %s", destination)
            self.state.event("ERROR", str(destination), "backup_failed", traceback.format_exc())
            raise

    def _write_reports(self,summary):
        rows=self.state.db.execute("SELECT path,status,error,record_count FROM files ORDER BY path").fetchall()
        report_path=self.reports/"file_status.jsonl"
        data="".join(canonical({"path":p,"status":s,"error":e,"records":n})+"\n" for p,s,e,n in rows)
        atomic_write(report_path,data.encode("utf-8"))
        atomic_write(self.reports/"summary.json",(json.dumps(summary,indent=2)+"\n").encode())
        # Human-readable complete exception/skip report.
        with open(self.reports/"failures_and_skips.txt","w",encoding="utf-8") as f:
            for p,s,e,n in rows:
                if s in {"failed","unsupported","empty"}:
                    f.write(f"[{s.upper()}] {p}\n")
                    if e: f.write(f"  {e}\n")
                    f.write(f"  records={n}\n\n")

    def close(self): self.state.close()

def verify_archive(output):
    root=Path(output).resolve()
    db=sqlite3.connect(root/"state.sqlite3")
    good=[]; bad=[]; missing=[]
    for row in db.execute("SELECT id,archive_file,training_file,raw_bytes,crc32,sha256 FROM segments"):
        sid,af,tf,n,crc,digest=row
        try:
            packed=(root/af).read_bytes()
            raw=decompress(packed,n)
            if f"{zlib.crc32(raw)&0xffffffff:08x}"!=crc: raise ValueError("CRC32 mismatch")
            if sha256(raw)!=digest: raise ValueError("SHA-256 mismatch")
            if not (root/tf).exists(): raise FileNotFoundError(tf)
            train=(root/tf).read_bytes()
            if train!=raw: raise ValueError("training/archive payload mismatch")
            good.append(sid)
        except FileNotFoundError as e: missing.append({"segment":sid,"error":str(e)})
        except Exception as e: bad.append({"segment":sid,"error":str(e)})
    db.close()
    return {"valid":good,"corrupt":bad,"missing":missing}

def recover(output):
    """Remove uncommitted temp files; identify orphan outputs; reset transient states.
    Committed batches are determined by SQLite FULL-sync transaction records."""
    root=Path(output).resolve()
    removed=[]
    for p in root.rglob("*.tmp-*"):
        try: p.unlink(); removed.append(str(p.relative_to(root)))
        except OSError: pass
    db=sqlite3.connect(root/"state.sqlite3")
    db.execute("UPDATE files SET status='pending',updated=? WHERE status='in_progress'",(time.time(),))
    committed={r[0] for r in db.execute("SELECT id FROM segments")}
    orphans=[]
    for p in (root/"archive"/"segments").glob("*.zst"):
        sid=p.stem
        if sid not in committed: orphans.append(str(p.relative_to(root)))
    db.commit(); db.close()
    return {"temporary_files_removed":removed,"uncommitted_archive_segments":orphans,
            "committed_segments":len(committed),
            "note":"Orphan outputs are retained for manual inspection; committed SQLite rows are authoritative."}


def export_active_jsonl(output, destination):
    """Export only the currently indexed version of each source file.

    Historical immutable shards remain in training/; this command filters superseded
    versions after a source file has changed and been ingested again.
    """
    root = Path(output).resolve()
    db = sqlite3.connect(root / "state.sqlite3")
    target = Path(destination).resolve()
    if target == root or root in target.parents:
        raise ValueError("active JSONL export must be outside the archive directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp-" + uuid.uuid4().hex)
    written = 0
    stale = 0
    try:
        with open(tmp, "wb") as out:
            rows = db.execute("SELECT training_file,raw_bytes,crc32,sha256 FROM segments ORDER BY created,id")
            for rel, expected_size, expected_crc, expected_sha in rows:
                path = root / rel
                raw = path.read_bytes()
                if len(raw) != expected_size or f"{zlib.crc32(raw)&0xffffffff:08x}" != expected_crc or sha256(raw) != expected_sha:
                    raise ValueError(f"Training shard failed integrity verification: {rel}")
                for line in raw.splitlines(keepends=True):
                    if not line.strip():
                        continue
                    record = json.loads(line)
                    source = record.get("source", {})
                    current = db.execute("SELECT source_sha256,status FROM files WHERE path=?",
                                         (source.get("path"),)).fetchone()
                    if current and current[1] == "processed" and current[0] == source.get("sha256"):
                        out.write(line); written += 1
                    else:
                        stale += 1
            out.flush(); os.fsync(out.fileno())
        os.replace(tmp, target); fsync_dir(target.parent)
    except Exception:
        try: tmp.unlink(missing_ok=True)
        finally: db.close()
        raise
    db.close()
    return {"exported_records": written, "excluded_historical_records": stale, "output": str(target)}
