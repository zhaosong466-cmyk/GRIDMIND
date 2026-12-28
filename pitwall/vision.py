"""Isolated vision extraction jobs (never share live race chat history)."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
import time
import uuid
from typing import Any

from .ai.client import LLMError, LLMSettings, OpenAICompatClient
from .career import CareerError, CareerStore, CareerValidationError, merge_documents, validate_document
from .config import Config
from .vision_prompts import EXTRACTION_PROTOCOL, PROMPT_KEYS

IMAGE_MIMES = {"image/png": "image/png", "image/jpeg": "image/jpeg", "image/jpg": "image/jpeg", "image/webp": "image/webp"}


class VisionError(RuntimeError):
    pass


def parse_json_object(text: str) -> dict[str, Any]:
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
        s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
    except ValueError:
        start, end = s.find("{"), s.rfind("}")
        if start < 0 or end <= start:
            raise VisionError("视觉模型没有返回 JSON 对象")
        try:
            obj = json.loads(s[start:end + 1])
        except ValueError as exc:
            raise VisionError("视觉模型返回的 JSON 无法解析") from exc
    if not isinstance(obj, dict):
        raise VisionError("视觉模型返回的不是顶层 JSON 对象")
    return obj


def _b64_image(data: bytes, mime: str) -> str:
    if mime not in IMAGE_MIMES:
        raise VisionError(f"不支持的图片类型：{mime}")
    return "data:" + IMAGE_MIMES[mime] + ";base64," + base64.b64encode(data).decode("ascii")


def batch_images(images: list[dict[str, Any]], *, max_images: int = 4, max_raw_bytes: int = 7_000_000) -> list[list[dict[str, Any]]]:
    batches: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    size = 0
    for im in images:
        sz = len(im["data"])
        if cur and (len(cur) >= max_images or (size + sz > max_raw_bytes and cur)):
            batches.append(cur); cur = []; size = 0
        cur.append(im); size += sz
    if cur: batches.append(cur)
    return batches


class VisionService:
    def __init__(self, config: Config, store: CareerStore) -> None:
        self.config, self.store = config, store
        self.jobs: dict[str, dict[str, Any]] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._lock = asyncio.Lock()

    def vision_model(self) -> str:
        return str(self.config.get("vision_model") or "").strip() or str(self.config.get("llm_model") or "").strip()

    def ready(self) -> tuple[bool, str]:
        if self.config.get("ai_paused"):
            return False, "AI 已手动暂停：识图 API 已停用，请先在主界面顶部点击「恢复 AI」"
        if not str(self.config.get("llm_base_url") or "").strip() or not str(self.config.get("llm_api_key") or "").strip() or not self.vision_model():
            return False, "尚未配置可用的文本/视觉模型 API"
        return True, "识图将使用同 API 的独立对话；模型=" + self.vision_model()

    def _prompt(self, doc_type: str) -> str:
        key = PROMPT_KEYS[doc_type]
        text = str(self.config.get(key) or "").strip()
        return text

    async def create_job(self, *, driver_id: str, season_id: str, doc_type: str, round_id: str | None, attachments: list[dict[str, Any]], images: list[dict[str, Any]]) -> dict[str, Any]:
        ok, msg = self.ready()
        job_id = "vj_" + uuid.uuid4().hex[:7]
        job = {"id": job_id, "driver_id": driver_id, "season_id": season_id, "round_id": round_id, "doc_type": doc_type,
               "attachment_ids": [a["id"] for a in attachments], "filenames": [a["filename"] for a in attachments],
               "status": "queued", "created_at": time.time(), "finished_at": None, "message": "等待识图", "error": None, "result": None}
        self.jobs[job_id] = job
        if len(self.jobs) > 32:
            for k in sorted(self.jobs, key=lambda x: self.jobs[x]["created_at"])[:len(self.jobs) - 32]:
                if self.jobs[k]["status"] in {"done", "error"}: self.jobs.pop(k, None)
        if not ok:
            job.update(status="error", error=msg, message=msg, finished_at=time.time())
            for a in attachments:
                self.store.mark_attachment(driver_id, a["id"], "error", msg)
            return job
        job.update(status="running", message=f"正在通过视觉模型 {self.vision_model()} 识别 {len(images)} 张截图…")
        task = asyncio.create_task(self._run_job(job, images), name="gridmind-vision-" + job_id)
        self._tasks[job_id] = task
        task.add_done_callback(lambda _task, jid=job_id: self._tasks.pop(jid, None))
        return job

    def cancel_all(self, reason: str = "AI 已暂停，识图已取消") -> None:
        """Abort queued/in-flight vision API jobs (used by the global AI pause)."""
        for task in list(self._tasks.values()):
            if not task.done():
                task.cancel()
        self._tasks.clear()
        for job in self.jobs.values():
            if job.get("status") not in {"queued", "running"}:
                continue
            job.update(status="error", error=reason, message=reason, finished_at=time.time())
            for aid in job.get("attachment_ids", []):
                with contextlib.suppress(Exception):
                    self.store.mark_attachment(job["driver_id"], aid, "error", reason[:300])

    async def _call_once(self, messages: list[dict[str, Any]], client: OpenAICompatClient, doc_type: str) -> dict[str, Any]:
        if self.config.get("ai_paused"):
            raise VisionError("AI 已暂停，识图已取消")
        raw = await client.complete(messages, max_tokens=3500, temperature=0.0)
        try:
            obj = parse_json_object(raw)
            return validate_document(obj, doc_type)
        except (VisionError, CareerValidationError) as first_exc:
            errs = first_exc.errors if isinstance(first_exc, CareerValidationError) else [str(first_exc)]
            # One format-repair turn in the same isolated extraction conversation.
            repair = list(messages) + [
                {"role": "assistant", "content": raw[:12000]},
                {"role": "user", "content": "上一次输出不符合固定格式，问题：" + "；".join(errs[:6]) + "。请只输出修正后的一个合法 JSON 对象，不要解释。务必满足文档类型=" + doc_type + "、tables 非空、每行只用已声明列 key、值为字符串/数字/null。"},
            ]
            if self.config.get("ai_paused"):
                raise VisionError("AI 已暂停，识图已取消")
            raw2 = await client.complete(repair, max_tokens=3500, temperature=0.0)
            try:
                return validate_document(parse_json_object(raw2), doc_type)
            except (VisionError, CareerValidationError) as second:
                errs2 = second.errors if isinstance(second, CareerValidationError) else [str(second)]
                raise VisionError("识图结果未通过固定格式校验：" + "；".join(errs2[:5])) from second

    async def _run_job(self, job: dict[str, Any], images: list[dict[str, Any]]) -> None:
        doc_type, driver_id, season_id, round_id = job["doc_type"], job["driver_id"], job["season_id"], job["round_id"]
        try:
            if self.config.get("ai_paused"):
                raise VisionError("AI 已暂停，识图已取消")
            async with self._lock:
                if self.config.get("ai_paused"):
                    raise VisionError("AI 已暂停，识图已取消")
                settings = LLMSettings(
                    base_url=str(self.config.get("llm_base_url") or ""), model=self.vision_model(),
                    api_key=str(self.config.get("llm_api_key") or ""), temperature=0.0, max_tokens=3500,
                    timeout_s=max(60.0, min(180.0, float(self.config.get("llm_timeout_s") or 35.0) * 2)),
                    thinking_mode=str(self.config.get("thinking_mode") or "auto"),
                )
                client = OpenAICompatClient(settings)
                prompt = self._prompt(doc_type) + "\n\n" + EXTRACTION_PROTOCOL
                target = f"目标文档类型：{doc_type}。输出一份合并后的完整文档；本请求包含 {len(images)} 张属于同一份文档的截图。"
                docs: list[dict[str, Any]] = []
                batches = batch_images(images)
                for bi, batch in enumerate(batches, 1):
                    if self.config.get("ai_paused"):
                        raise VisionError("AI 已暂停，识图已取消")
                    job["message"] = f"视觉模型正在识别第 {bi}/{len(batches)} 批截图（共 {len(images)} 张）…"
                    content: list[dict[str, Any]] = [{"type": "text", "text": target + f" 当前第 {bi}/{len(batches)} 批，这批有 {len(batch)} 张图。"}]
                    for idx, im in enumerate(batch, 1):
                        content.append({"type": "image_url", "image_url": {"url": _b64_image(im["data"], im["mime"])}})
                    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": content}]
                    doc = await self._call_once(messages, client, doc_type)
                    if self.config.get("ai_paused"):
                        raise VisionError("AI 已暂停，识图已取消")
                    docs.append(doc)
                merged = merge_documents(docs)
                if self.config.get("ai_paused"):
                    raise VisionError("AI 已暂停，识图已取消")
                saved = self.store.commit_extraction(driver_id, doc_type, [merged], season_id=season_id, round_id=round_id, attachment_ids=job["attachment_ids"])
                job.update(status="done", result=saved, message="识别完成并已按固定格式写入档案", finished_at=time.time())
        except asyncio.CancelledError:
            msg = "AI 已暂停，识图已取消"
            job.update(status="error", error=msg, message=msg, finished_at=time.time())
            for aid in job["attachment_ids"]:
                with contextlib.suppress(Exception):
                    self.store.mark_attachment(driver_id, aid, "error", msg)
            raise
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            if isinstance(exc, LLMError):
                msg = "识图 API 失败：" + msg
            elif not isinstance(exc, (VisionError, CareerError)):
                msg = f"识图任务异常：{type(exc).__name__}: {exc}"
            job.update(status="error", error=msg[:600], message=msg[:600], finished_at=time.time())
            for aid in job["attachment_ids"]:
                try: self.store.mark_attachment(driver_id, aid, "error", msg[:300])
                except Exception: pass

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        j = self.jobs.get(job_id)
        return dict(j) if j else None
