from pathlib import Path
import csv, json
from bs4 import BeautifulSoup

TEXT_EXTS = {
 ".txt",".md",".rst",".log",".py",".c",".h",".cpp",".hpp",".java",".js",".ts",
 ".css",".yaml",".yml",".toml",".ini",".xml",".sql",".sh",".bat",".ps1"
}
SUPPORTED = TEXT_EXTS | {".pdf",".docx",".epub",".html",".htm",".json",".csv"}

def extract(path: Path):
    ext = path.suffix.lower()
    if ext in TEXT_EXTS:
        return path.read_text(encoding="utf-8", errors="replace"), "text"
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(path), strict=False)
        parts = []
        for i, page in enumerate(reader.pages, 1):
            try:
                parts.append({"section": f"page:{i}", "text": page.extract_text() or ""})
            except Exception as exc:
                parts.append({"section": f"page:{i}", "text": "", "warning": str(exc)})
        return parts, "pdf"
    if ext == ".docx":
        from docx import Document
        doc = Document(str(path))
        parts = [{"section": f"paragraph:{i}", "text": p.text}
                 for i, p in enumerate(doc.paragraphs) if p.text.strip()]
        for ti, table in enumerate(doc.tables):
            rows = ["\t".join(cell.text for cell in row.cells) for row in table.rows]
            parts.append({"section": f"table:{ti+1}", "text": "\n".join(rows)})
        return parts, "docx"
    if ext == ".epub":
        from ebooklib import epub, ITEM_DOCUMENT
        book = epub.read_epub(str(path))
        parts = []
        for i, item in enumerate(book.get_items_of_type(ITEM_DOCUMENT), 1):
            soup = BeautifulSoup(item.get_content(), "html.parser")
            for node in soup(["script", "style", "noscript"]): node.decompose()
            txt = soup.get_text(" ", strip=True)
            if txt:
                parts.append({"section": f"chapter:{i}", "title": item.get_name(), "text": txt})
        return parts, "epub"
    if ext in {".html",".htm"}:
        soup = BeautifulSoup(path.read_text(encoding="utf-8", errors="replace"), "html.parser")
        for node in soup(["script","style","noscript"]): node.decompose()
        return soup.get_text(" ", strip=True), "html"
    if ext == ".json":
        obj = json.loads(path.read_text(encoding="utf-8"))
        return json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2), "json"
    if ext == ".csv":
        with path.open(newline="", encoding="utf-8-sig", errors="replace") as f:
            rows = list(csv.reader(f))
        return "\n".join("\t".join(row) for row in rows), "csv"
    raise ValueError(f"unsupported extension: {ext or '[none]'}")

def flatten_parts(value):
    if isinstance(value, str):
        return [{"section": "document", "text": value}]
    return value
