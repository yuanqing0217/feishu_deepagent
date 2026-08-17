from __future__ import annotations

import json
from io import BytesIO
from typing import Any

import lark_oapi as lark
from lark_oapi.api.docx.v1 import (
    CreateDocumentBlockChildrenRequest,
    CreateDocumentBlockChildrenRequestBody,
    CreateDocumentRequest,
    CreateDocumentRequestBody,
)
from lark_oapi.api.docx.v1.model.block import Block
from lark_oapi.api.drive.v1 import CreatePermissionMemberRequest
from lark_oapi.api.drive.v1.model.base_member import BaseMember
from lark_oapi.api.im.v1 import (
    CreateImageRequest,
    CreateImageRequestBody,
    CreateMessageRequest,
    CreateMessageRequestBody,
    GetMessageResourceRequest,
    ReplyMessageRequest,
    ReplyMessageRequestBody,
)
from lark_oapi.api.task.v2 import CreateTaskRequest
from lark_oapi.api.task.v2.model.input_task import InputTask
from lark_oapi.api.task.v2.model.member import Member


class FeishuTools:
    def __init__(self, client: lark.Client, folder_token: str = "") -> None:
        self.client = client
        self.folder_token = folder_token.strip()

    def create_doc(self, title: str, markdown: str, share_open_id: str) -> dict[str, Any]:
        body = CreateDocumentRequestBody.builder().title(title[:256] or "会议纪要")
        if self.folder_token:
            body = body.folder_token(self.folder_token)
        resp = self.client.docx.v1.document.create(
            CreateDocumentRequest.builder().request_body(body.build()).build()
        )
        if not resp.success() or not resp.data or not resp.data.document:
            return {"ok": False, "error": f"create_doc {resp.code}: {resp.msg}"}

        doc_id = resp.data.document.document_id or ""
        self._write_paragraphs(doc_id, markdown)
        if share_open_id:
            self._share(doc_id, share_open_id)
        return {
            "ok": True,
            "document_id": doc_id,
            "url": f"https://feishu.cn/docx/{doc_id}",
        }

    def download_message_file(self, message_id: str, file_key: str, kind: str = "file") -> bytes:
        req = (
            GetMessageResourceRequest.builder()
            .message_id(message_id)
            .file_key(file_key)
            .type(kind)
            .build()
        )
        resp = self.client.im.v1.message_resource.get(req)
        if not resp.success() or resp.file is None:
            raise RuntimeError(f"download {kind} {resp.code}: {resp.msg}")
        payload = resp.file.read() if hasattr(resp.file, "read") else resp.file
        if not payload:
            raise RuntimeError(f"download {kind}: empty body")
        return payload

    def send_image(self, chat_id: str, message_id: str, data: bytes) -> dict[str, Any]:
        image_key = self.upload_image(data)
        content = json.dumps({"image_key": image_key}, ensure_ascii=False)
        if message_id:
            reply = (
                ReplyMessageRequest.builder()
                .message_id(message_id)
                .request_body(
                    ReplyMessageRequestBody.builder().msg_type("image").content(content).build()
                )
                .build()
            )
            resp = self.client.im.v1.message.reply(reply)
            if resp.success():
                return {"ok": True, "image_key": image_key}
            print(f"reply image failed code={resp.code} msg={resp.msg}")
        if not chat_id:
            return {"ok": False, "error": "缺少会话，图片已生成但没发出去。", "image_key": image_key}
        send = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type("image")
                .content(content)
                .build()
            )
            .build()
        )
        created = self.client.im.v1.message.create(send)
        if not created.success():
            return {
                "ok": False,
                "error": f"发送图片失败 {created.code}: {created.msg}",
                "image_key": image_key,
            }
        return {"ok": True, "image_key": image_key}

    def upload_image(self, data: bytes) -> str:
        if not data:
            raise RuntimeError("upload image: empty body")
        buf = BytesIO(data)
        buf.name = "image.jpg"
        req = (
            CreateImageRequest.builder()
            .request_body(
                CreateImageRequestBody.builder().image_type("message").image(buf).build()
            )
            .build()
        )
        resp = self.client.im.v1.image.create(req)
        if not resp.success() or not resp.data or not resp.data.image_key:
            raise RuntimeError(f"upload image {resp.code}: {resp.msg}")
        return resp.data.image_key

    def create_task(self, summary: str, description: str, assignee_open_id: str) -> dict[str, Any]:
        members = []
        if assignee_open_id:
            members = [
                Member.builder()
                .id(assignee_open_id)
                .type("user")
                .role("assignee")
                .build()
            ]
        resp = self._post_task(summary, description, members)
        if (not resp.success() or not resp.data or not resp.data.task) and members:
            print(f"create_task with assignee failed {resp.code} {resp.msg}; retry without members")
            resp = self._post_task(summary, description, [])
        if not resp.success() or not resp.data or not resp.data.task:
            return {"ok": False, "error": f"create_task {resp.code}: {resp.msg}"}
        task = resp.data.task
        return {"ok": True, "guid": task.guid, "url": task.url}

    def _post_task(self, summary: str, description: str, members: list[Member]):
        task_body = InputTask.builder().summary(summary[:256]).description(description[:4000])
        if members:
            task_body = task_body.members(members)
        return self.client.task.v2.task.create(
            CreateTaskRequest.builder()
            .user_id_type("open_id")
            .request_body(task_body.build())
            .build()
        )

    def _write_paragraphs(self, document_id: str, markdown: str) -> None:
        lines = [line.strip() for line in markdown.splitlines() if line.strip()] or [markdown]
        children: list[Block] = []
        for line in lines[:40]:
            payload = {
                "block_type": 2,
                "text": {
                    "elements": [{"text_run": {"content": line[:2000]}}],
                    "style": {},
                },
            }
            children.append(lark.JSON.unmarshal(json.dumps(payload, ensure_ascii=False), Block))
        req = (
            CreateDocumentBlockChildrenRequest.builder()
            .document_id(document_id)
            .block_id(document_id)
            .document_revision_id(-1)
            .request_body(
                CreateDocumentBlockChildrenRequestBody.builder().children(children).build()
            )
            .build()
        )
        resp = self.client.docx.v1.document_block_children.create(req)
        if not resp.success():
            print(f"write blocks failed {resp.code} {resp.msg}")

    def _share(self, document_id: str, open_id: str) -> None:
        req = (
            CreatePermissionMemberRequest.builder()
            .token(document_id)
            .type("docx")
            .need_notification(False)
            .request_body(
                BaseMember.builder()
                .member_type("openid")
                .member_id(open_id)
                .perm("full_access")
                .build()
            )
            .build()
        )
        resp = self.client.drive.v1.permission_member.create(req)
        if not resp.success():
            print(f"share doc failed {resp.code} {resp.msg}")
