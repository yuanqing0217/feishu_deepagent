from __future__ import annotations

import json
from datetime import datetime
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
from lark_oapi.api.task.v2 import CreateTaskRequest, GetTaskRequest, ListTaskRequest, PatchTaskRequest
from lark_oapi.api.task.v2.model.due import Due
from lark_oapi.api.task.v2.model.input_task import InputTask
from lark_oapi.api.task.v2.model.member import Member
from lark_oapi.api.task.v2.model.patch_task_request_body import PatchTaskRequestBody
from lark_oapi.api.task.v2.model.reminder import Reminder

from agent.task_store import task_store
from agent.task_time import clean_summary, format_due, now_beijing, parse_due, parse_remind_minutes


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
        url = f"https://feishu.cn/docx/{doc_id}"
        written = self._write_paragraphs(doc_id, markdown)
        if not written.get("ok"):
            return {
                "ok": False,
                "document_id": doc_id,
                "url": url,
                "error": f"文档已创建，但写入正文失败：{written.get('error')}",
            }
        if share_open_id:
            shared = self._share(doc_id, share_open_id)
            if not shared.get("ok"):
                return {
                    "ok": False,
                    "document_id": doc_id,
                    "url": url,
                    "error": f"文档已写入，但分享失败：{shared.get('error')}",
                }
        return {
            "ok": True,
            "document_id": doc_id,
            "url": url,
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
                return {"ok": True, "image_key": image_key, "via": "reply"}
            print(f"reply image failed code={resp.code} msg={resp.msg}, fallback to create")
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
        return {"ok": True, "image_key": image_key, "via": "create"}

    def upload_image(self, data: bytes) -> str:
        if not data:
            raise RuntimeError("upload image: empty body")
        buf = BytesIO(data)
        buf.name = "screenshot.png"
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

    def create_task(
        self,
        summary: str,
        description: str,
        assignee_open_id: str,
        due: str = "",
        remind_minutes: int | None = None,
        hint: str = "",
    ) -> dict[str, Any]:
        blob = " ".join(part for part in (due, hint, summary, description) if part).strip()
        parsed = parse_due(due) or parse_due(blob)
        title = clean_summary(summary) or (summary or "").strip() or "待办"
        remind = _coerce_int(remind_minutes)
        if remind is None:
            remind = parse_remind_minutes(blob, parsed)
        members = []
        if assignee_open_id:
            members = [
                Member.builder()
                .id(assignee_open_id)
                .type("user")
                .role("assignee")
                .build()
            ]
        resp = self._post_task(title, description, members, parsed, remind)
        if (not resp.success() or not resp.data or not resp.data.task) and members:
            print(f"create_task with assignee failed {resp.code} {resp.msg}; retry without members")
            resp = self._post_task(title, description, [], parsed, remind)
        if not resp.success() or not resp.data or not resp.data.task:
            return {"ok": False, "error": f"create_task {resp.code}: {resp.msg}"}
        task = resp.data.task
        item = {
            "guid": task.guid,
            "summary": title,
            "url": task.url,
            "due": parsed["display"] if parsed else "",
            "due_ms": parsed["timestamp_ms"] if parsed else 0,
            "remind_minutes": remind if parsed is not None else None,
            "completed": False,
        }
        task_store.remember(assignee_open_id, item)
        result: dict[str, Any] = {
            "ok": True,
            "guid": task.guid,
            "url": task.url,
            "summary": title,
        }
        if parsed:
            result["due"] = parsed["display"]
            result["remind_minutes"] = remind
            result["hint"] = "截止时间和提醒已写入飞书任务，不要把时间再写进标题。"
        elif _looks_like_time(blob):
            result["warning"] = "没解析出截止时间，任务已创建但没有提醒。请用「明天下午3点」这类说法再试。"
        return result

    def list_tasks(
        self,
        assignee_open_id: str,
        completed: bool | None = False,
        query: str = "",
    ) -> dict[str, Any]:
        items = self._refresh_cached(assignee_open_id)
        if completed is False:
            items = [item for item in items if not item.get("completed")]
        elif completed is True:
            items = [item for item in items if item.get("completed")]
        q = (query or "").strip()
        if q:
            items = [item for item in items if q in (item.get("summary") or "")]
        shown = items[:20]
        return {
            "ok": True,
            "count": len(shown),
            "tasks": [
                {
                    "guid": item.get("guid"),
                    "summary": item.get("summary"),
                    "due": item.get("due") or "未设截止时间",
                    "status": "已完成" if item.get("completed") else "未完成",
                    "url": item.get("url"),
                }
                for item in shown
            ],
            "hint": "这里只包含双席帮你建过的待办。飞书任务中心手工建的看不到。",
        }

    def complete_task(
        self,
        assignee_open_id: str,
        query: str = "",
        guid: str = "",
    ) -> dict[str, Any]:
        self._refresh_cached(assignee_open_id)
        target = (guid or "").strip()
        matches = task_store.find(assignee_open_id, target or query, incomplete_only=True)
        if not matches:
            pending = task_store.find(assignee_open_id, "", incomplete_only=True)
            return {
                "ok": False,
                "error": "没有匹配的未完成待办。",
                "pending": [item.get("summary") for item in pending[:10]],
            }
        if len(matches) > 1:
            return {
                "ok": False,
                "error": "匹配到多条，请用更具体的标题再完成一次。",
                "matches": [
                    {"guid": item.get("guid"), "summary": item.get("summary"), "due": item.get("due")}
                    for item in matches[:8]
                ],
            }
        item = matches[0]
        task_guid = str(item.get("guid") or "")
        now_ms = int(now_beijing().timestamp() * 1000)
        resp = self.client.task.v2.task.patch(
            PatchTaskRequest.builder()
            .task_guid(task_guid)
            .user_id_type("open_id")
            .request_body(
                PatchTaskRequestBody.builder()
                .task(_completed_input(now_ms))
                .update_fields(["completed_at"])
                .build()
            )
            .build()
        )
        if not resp.success():
            return {"ok": False, "error": f"complete_task {resp.code}: {resp.msg}"}
        task_store.update(assignee_open_id, task_guid, completed=True, completed_at=now_ms)
        task = resp.data.task if resp.data else None
        return {
            "ok": True,
            "guid": task_guid,
            "summary": item.get("summary"),
            "url": getattr(task, "url", None) or item.get("url"),
            "status": "已完成",
        }

    def _refresh_cached(self, assignee_open_id: str) -> list[dict[str, Any]]:
        by_guid: dict[str, dict[str, Any]] = {}
        for item in task_store.list_for(assignee_open_id):
            guid = str(item.get("guid") or "")
            if guid:
                by_guid[guid] = dict(item)
        for item in self._try_list_api(assignee_open_id):
            guid = str(item.get("guid") or "")
            if guid:
                by_guid[guid] = {**by_guid.get(guid, {}), **item}
        kept: list[dict[str, Any]] = []
        for guid, item in by_guid.items():
            resp = self.client.task.v2.task.get(
                GetTaskRequest.builder().task_guid(guid).user_id_type("open_id").build()
            )
            if not resp.success() or not resp.data or not resp.data.task:
                if resp.code in {1470404, 1470422, 1470403}:
                    continue
                kept.append(item)
                continue
            task = resp.data.task
            kept.append(
                {
                    "guid": task.guid or guid,
                    "summary": task.summary or item.get("summary"),
                    "url": task.url or item.get("url"),
                    "due": _due_display(task) or item.get("due") or "",
                    "due_ms": _due_ms(task) or item.get("due_ms") or 0,
                    "remind_minutes": item.get("remind_minutes"),
                    "completed": _task_done(task),
                }
            )
        kept.sort(key=lambda item: int(item.get("due_ms") or 0) or 10**18)
        task_store.replace(assignee_open_id, kept)
        return kept

    def _try_list_api(self, assignee_open_id: str) -> list[dict[str, Any]]:
        try:
            resp = self.client.task.v2.task.list(
                ListTaskRequest.builder()
                .page_size(50)
                .user_id_type("open_id")
                .build()
            )
        except Exception as exc:
            print(f"list_tasks api failed: {exc}")
            return []
        if not resp.success() or not resp.data:
            print(f"list_tasks api {getattr(resp, 'code', '')} {getattr(resp, 'msg', '')}")
            return []
        items: list[dict[str, Any]] = []
        for task in resp.data.items or []:
            members = list(getattr(task, "members", None) or [])
            member_ids = {str(getattr(member, "id", "") or "") for member in members}
            if assignee_open_id and member_ids and assignee_open_id not in member_ids:
                continue
            items.append(
                {
                    "guid": task.guid,
                    "summary": task.summary,
                    "url": task.url,
                    "due": _due_display(task),
                    "due_ms": _due_ms(task),
                    "completed": _task_done(task),
                }
            )
        return items

    def _post_task(
        self,
        summary: str,
        description: str,
        members: list[Member],
        parsed: dict[str, Any] | None,
        remind_minutes: int | None,
    ):
        def send(due_ts: Any):
            task_body = InputTask.builder().summary(summary[:256]).description((description or "")[:4000])
            if members:
                task_body = task_body.members(members)
            if parsed:
                due = Due.builder().is_all_day(bool(parsed.get("is_all_day"))).build()
                due.timestamp = due_ts
                task_body = task_body.due(due)
                minutes = 0 if remind_minutes is None else max(int(remind_minutes), 0)
                task_body = task_body.reminders(
                    [Reminder.builder().relative_fire_minute(minutes).build()]
                )
            return self.client.task.v2.task.create(
                CreateTaskRequest.builder()
                .user_id_type("open_id")
                .request_body(task_body.build())
                .build()
            )

        stamp = str(parsed["timestamp_ms"]) if parsed else None
        resp = send(stamp)
        if parsed and not resp.success():
            print(f"create_task due={stamp!r} failed {resp.code} {resp.msg}; retry int timestamp")
            resp = send(int(parsed["timestamp_ms"]))
        return resp

    def _write_paragraphs(self, document_id: str, markdown: str) -> dict[str, Any]:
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
            return {"ok": False, "error": f"{resp.code}: {resp.msg}"}
        return {"ok": True}

    def _share(self, document_id: str, open_id: str) -> dict[str, Any]:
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
            return {"ok": False, "error": f"{resp.code}: {resp.msg}"}
        return {"ok": True}


def _completed_input(now_ms: int) -> InputTask:
    task = InputTask.builder().build()
    task.completed_at = str(now_ms)
    return task


def _coerce_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _looks_like_time(text: str) -> bool:
    return bool(
        text
        and (
            "点" in text
            or ":" in text
            or "：" in text
            or any(word in text for word in ("今天", "明天", "后天", "今晚", "下周", "上午", "下午", "晚上", "早上"))
        )
    )


def _task_done(task: Any) -> bool:
    status = str(getattr(task, "status", "") or "")
    if status == "done":
        return True
    completed = getattr(task, "completed_at", None)
    return bool(completed) and str(completed) not in {"0", ""}


def _due_ms(task: Any) -> int:
    due = getattr(task, "due", None)
    stamp = getattr(due, "timestamp", None) if due is not None else None
    try:
        return int(stamp or 0)
    except (TypeError, ValueError):
        return 0


def _due_display(task: Any) -> str:
    due = getattr(task, "due", None)
    if due is None or getattr(due, "timestamp", None) in (None, "", 0, "0"):
        return ""
    try:
        ms = int(due.timestamp)
    except (TypeError, ValueError):
        return ""
    dt = datetime.fromtimestamp(ms / 1000, tz=now_beijing().tzinfo)
    return format_due({"datetime": dt, "is_all_day": bool(getattr(due, "is_all_day", False))})
