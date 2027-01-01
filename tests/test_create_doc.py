from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from agent.tools import FeishuTools


class _Resp:
    def __init__(self, ok: bool, data: Any = None, code: int = 0, msg: str = "ok") -> None:
        self._ok = ok
        self.data = data
        self.code = code
        self.msg = msg

    def success(self) -> bool:
        return self._ok


class _FakeClient:
    def __init__(self, write_ok: bool = True, share_ok: bool = True) -> None:
        document = SimpleNamespace(document_id="doc123")
        self.docx = SimpleNamespace(
            v1=SimpleNamespace(
                document=SimpleNamespace(
                    create=lambda _req: _Resp(True, SimpleNamespace(document=document))
                ),
                document_block_children=SimpleNamespace(
                    create=lambda _req: _Resp(write_ok, code=0 if write_ok else 999, msg="write failed")
                ),
            )
        )
        self.drive = SimpleNamespace(
            v1=SimpleNamespace(
                permission_member=SimpleNamespace(
                    create=lambda _req: _Resp(share_ok, code=0 if share_ok else 998, msg="share failed")
                )
            )
        )


def test_create_doc_success() -> None:
    tools = FeishuTools(_FakeClient())  # type: ignore[arg-type]
    result = tools.create_doc("纪要", "第一段\n第二段", "ou_user")
    assert result["ok"] is True
    assert result["document_id"] == "doc123"
    assert result["url"].endswith("/doc123")


def test_create_doc_reports_write_failure() -> None:
    tools = FeishuTools(_FakeClient(write_ok=False))  # type: ignore[arg-type]
    result = tools.create_doc("纪要", "正文", "ou_user")
    assert result["ok"] is False
    assert result["url"].endswith("/doc123")
    assert "写入正文失败" in str(result["error"])


def test_create_doc_reports_share_failure() -> None:
    tools = FeishuTools(_FakeClient(share_ok=False))  # type: ignore[arg-type]
    result = tools.create_doc("纪要", "正文", "ou_user")
    assert result["ok"] is False
    assert result["url"].endswith("/doc123")
    assert "分享失败" in str(result["error"])
