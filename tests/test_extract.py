from __future__ import annotations

from io import BytesIO

from agent.extract import MAX_CHARS, extract_text


def test_plain_text_and_markdown() -> None:
    result = extract_text("note.txt", "第一行\n\n第二行".encode("utf-8"))
    assert result["ok"] is True
    assert result["text"] == "第一行\n第二行"
    md = extract_text("note.md", b"# title\nbody")
    assert md["ok"] is True
    assert "title" in str(md["text"])


def test_unsupported_and_legacy_doc() -> None:
    bad = extract_text("sheet.xlsx", b"abc")
    assert bad["ok"] is False
    assert "暂不支持" in str(bad["error"])
    legacy = extract_text("old.doc", b"abc")
    assert legacy["ok"] is False
    assert ".docx" in str(legacy["error"])


def test_empty_text_is_rejected() -> None:
    result = extract_text("empty.txt", b"   \n\n")
    assert result["ok"] is False
    assert "空" in str(result["error"])


def test_truncation() -> None:
    payload = ("字" * (MAX_CHARS + 25)).encode("utf-8")
    result = extract_text("long.txt", payload)
    assert result["ok"] is True
    assert result["truncated"] == 25
    assert str(result["text"]).endswith("[正文过长，已截断]")
    assert len(str(result["text"])) > MAX_CHARS


def test_gb18030_plain_text() -> None:
    result = extract_text("gb.txt", "会议纪要".encode("gb18030"))
    assert result["ok"] is True
    assert result["text"] == "会议纪要"


def test_empty_pdf_is_rejected() -> None:
    from pypdf import PdfWriter

    buf = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.write(buf)
    result = extract_text("scan.pdf", buf.getvalue())
    assert result["ok"] is False
    assert "空" in str(result["error"])


def test_docx_paragraphs() -> None:
    from docx import Document

    buf = BytesIO()
    doc = Document()
    doc.add_paragraph("会议结论")
    doc.add_paragraph("下一步")
    doc.save(buf)
    result = extract_text("memo.docx", buf.getvalue())
    assert result["ok"] is True
    assert "会议结论" in str(result["text"])
    assert "下一步" in str(result["text"])
