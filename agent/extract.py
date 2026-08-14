from __future__ import annotations

import io
from pathlib import Path

MAX_CHARS = 24000

SUPPORTED = {".pdf", ".docx", ".txt", ".md"}


def extract_text(filename: str, data: bytes) -> dict[str, str | int]:
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        kinds = "、".join(sorted(SUPPORTED))
        return {
            "ok": False,
            "error": f"暂不支持 {suffix or '无后缀'} 文件，请发 {kinds}。旧版 .doc 请先另存为 .docx。",
        }
    if suffix == ".pdf":
        text = _pdf(data)
    elif suffix == ".docx":
        text = _docx(data)
    else:
        text = _plain(data)
    text = _clean(text)
    if not text:
        return {
            "ok": False,
            "error": "读出的正文是空的。如果是扫描件或图片 PDF，当前还不能识别。",
        }
    truncated = 0
    if len(text) > MAX_CHARS:
        truncated = len(text) - MAX_CHARS
        text = text[:MAX_CHARS] + "\n\n[正文过长，已截断]"
    return {"ok": True, "text": text, "chars": len(text), "truncated": truncated}


def _clean(text: str) -> str:
    lines = [line.strip() for line in text.replace("\r\n", "\n").split("\n")]
    return "\n".join(line for line in lines if line).strip()


def _plain(data: bytes) -> str:
    for encoding in ("utf-8", "utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    parts: list[str] = []
    for page in reader.pages[:80]:
        parts.append(page.extract_text() or "")
    return "\n".join(parts)


def _docx(data: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(data))
    parts: list[str] = []
    for para in doc.paragraphs:
        if para.text.strip():
            parts.append(para.text)
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts)
