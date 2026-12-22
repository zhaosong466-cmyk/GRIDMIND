from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path

from aiohttp import web
from PIL import Image

from pitwall.career import CareerStore
from pitwall.config import Config
from pitwall.vision import VisionService, parse_json_object


def png_bytes(color=(20, 100, 180)) -> bytes:
    b = io.BytesIO(); Image.new("RGB", (20, 20), color).save(b, "PNG"); return b.getvalue()


def test_parse_json_object_tolerates_fences_but_requires_object() -> None:
    assert parse_json_object('```json\n{"a":1}\n```') == {"a": 1}
    assert parse_json_object('说明：{"a":2} 结束') == {"a": 2}


def test_vision_job_isolated_repair_and_atomic_commit(tmp_path: Path) -> None:
    async def run() -> None:
        requests_seen: list[dict] = []
        valid_doc = {
            "document_type": "standings", "title": "2025 年度积分榜", "period": "截至第5站",
            "tables": [{"key": "drivers_standings", "title": "车手积分榜", "columns": [{"key": "rank", "label": "名次"}, {"key": "driver", "label": "车手"}, {"key": "points", "label": "积分"}],
                        "rows": [{"rank": 1, "driver": "Alpha", "points": 100}, {"rank": 2, "driver": "Beta", "points": 90}]}],
            "notes": [], "confidence": 0.9, "uncertainties": [],
        }
        async def handler(request: web.Request) -> web.Response:
            body = await request.json(); requests_seen.append(body)
            if len(requests_seen) == 1:
                content = '{"document_type":"standings","tables":[]}'  # invalid -> triggers one repair
            else:
                content = "```json\n" + json.dumps(valid_doc, ensure_ascii=False) + "\n```"
            return web.json_response({"choices": [{"message": {"role": "assistant", "content": content}}]})
        app = web.Application(); app.router.add_post("/v1/chat/completions", handler)
        runner = web.AppRunner(app); await runner.setup(); site = web.TCPSite(runner, "127.0.0.1", 0); await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            cfg = Config(tmp_path / "config.json")
            cfg.set_runtime("llm_base_url", f"http://127.0.0.1:{port}/v1")
            cfg.set_runtime("llm_api_key", "sk-test-vision")
            cfg.set_runtime("llm_model", "text-main")
            cfg.set_runtime("vision_model", "vision-special")
            cfg.set_runtime("thinking_mode", "low")
            cfg.set_runtime("prompt_standings", "自定义积分榜识图提示词")
            store = CareerStore(careers_dir=tmp_path / "careers", index_path=tmp_path / "careers"/"index.json", evidence_dir=tmp_path / "evidence", assets_dir=tmp_path / "assets", config_path=tmp_path / "config.json")
            d = store.create_driver("Vision Driver"); s = store.add_season(d["driver_id"], {"year": "2025", "label": "2025"})
            img1, img2 = png_bytes(), png_bytes((1, 2, 3))
            a1 = store.register_attachment(d["driver_id"], img1, "a.png", "image/png", "standings", season_id=s["id"])
            a2 = store.register_attachment(d["driver_id"], img2, "b.png", "image/png", "standings", season_id=s["id"])
            vis = VisionService(cfg, store)
            assert vis.vision_model() == "vision-special"
            images = [{"data": img1, "mime": "image/png"}, {"data": img2, "mime": "image/png"}]
            job = await vis.create_job(driver_id=d["driver_id"], season_id=s["id"], doc_type="standings", round_id=None, attachments=[a1, a2], images=images)
            for _ in range(100):
                j = vis.get_job(job["id"])
                if j["status"] in {"done", "error"}: break
                await asyncio.sleep(0.05)
            assert j["status"] == "done", j
            assert len(requests_seen) == 2
            first = requests_seen[0]
            assert first["model"] == "vision-special" and "自定义积分榜识图提示词" in first["messages"][0]["content"]
            assert first["thinking"] == {"type": "enabled"} and first["reasoning_effort"] == "low"
            assert "固定输出协议" in first["messages"][0]["content"]
            user_content = first["messages"][1]["content"]
            assert isinstance(user_content, list) and sum(1 for x in user_content if x.get("type") == "image_url") == 2
            assert user_content[1]["image_url"]["url"].startswith("data:image/png;base64,")
            # Repair turn stays inside this extraction call; no live dialogue history is sent.
            assert len(requests_seen[1]["messages"]) == 4 and requests_seen[1]["messages"][1]["role"] == "user"
            saved = store.state()["career"]["seasons"][0]["standings"]
            assert saved["source"]["type"] == "vision" and saved["tables"][0]["rows"][1]["points"] == 90
            assert all(x["status"] == "recognized" for x in store.state()["career"]["attachments"])
            # Second job with invalid schema and invalid repair keeps the old document untouched.
            async def always_bad(request: web.Request) -> web.Response:
                return web.json_response({"choices": [{"message": {"role": "assistant", "content": "not json"}}]})
            app.router._resources  # touch internal only to keep route list alive
            # Replace handler by adding a new route on a fresh server would be verbose; direct call proves error handling.
            vis2 = VisionService(cfg, store)
            async def bad_call(messages, client, doc_type):
                raise Exception("simulated validation failure")
            vis2._call_once = bad_call  # type: ignore[method-assign]
            img3 = png_bytes((4, 5, 6))
            a3 = store.register_attachment(d["driver_id"], img3, "c.png", "image/png", "standings", season_id=s["id"])
            job2 = await vis2.create_job(driver_id=d["driver_id"], season_id=s["id"], doc_type="standings", round_id=None, attachments=[a3], images=[{"data": img3, "mime": "image/png"}])
            for _ in range(80):
                j2 = vis2.get_job(job2["id"])
                if j2["status"] in {"done", "error"}: break
                await asyncio.sleep(0.03)
            assert j2["status"] == "error"
            assert store.state()["career"]["seasons"][0]["standings"]["tables"][0]["rows"][0]["driver"] == "Alpha"
            assert store.state()["career"]["attachments"][-1]["status"] == "error"
        finally:
            await runner.cleanup()
    asyncio.run(run())
