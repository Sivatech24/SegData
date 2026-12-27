import argparse, json
from .engine import Ingestor, verify_archive, recover, export_active_jsonl

def main():
    p=argparse.ArgumentParser(prog="segdata")
    sub=p.add_subparsers(dest="cmd",required=True)
    i=sub.add_parser("ingest"); i.add_argument("input"); i.add_argument("output")
    i.add_argument("--workers",type=int,default=None); i.add_argument("--segment-files",type=int,default=32)
    i.add_argument("--chunk-chars",type=int,default=12000); i.add_argument("--zstd-level",type=int,default=19)
    i.add_argument("--backup-local",default=None); i.add_argument("--no-recursive",action="store_true")
    i.add_argument("--verify-existing-hashes",action="store_true",help="Re-hash unchanged files to detect same-size/same-mtime edits")
    v=sub.add_parser("verify"); v.add_argument("output")
    r=sub.add_parser("recover"); r.add_argument("output")
    x=sub.add_parser("export-active"); x.add_argument("output"); x.add_argument("destination")
    a=p.parse_args()
    if a.cmd=="ingest":
        engine=Ingestor(a.output,a.chunk_chars,a.segment_files,a.zstd_level,a.workers,a.backup_local)
        try: result=engine.ingest(a.input,not a.no_recursive,a.verify_existing_hashes)
        finally: engine.close()
    elif a.cmd=="verify": result=verify_archive(a.output)
    elif a.cmd=="recover": result=recover(a.output)
    else: result=export_active_jsonl(a.output,a.destination)
    print(json.dumps(result,indent=2,ensure_ascii=False))
if __name__=="__main__": main()
