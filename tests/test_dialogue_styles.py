from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from pitwall.ai.context import build_messages
from pitwall.ai.prompt import DEFAULT_SYSTEM_PROMPT
from pitwall.ai.rules import RULES_KNOWLEDGE_2025, sanitize_response
from pitwall.config import Config, MASK
from pitwall.main import GridMindServer
from pitwall.service import EngineerService
from pitwall.styles import (
    STYLE_REGISTRY,
    build_style_block,
    get_style,
    list_styles_public,
    mock_style_reply,
    normalize_style_id,
)
from pitwall.telemetry.state import RaceState
from test_state_service import full_packets


def test_registry_and_config_validation(tmp_path: Path) -> None:
    assert "default" in STYLE_REGISTRY and "gp_lambiase" in STYLE_REGISTRY
    assert normalize_style_id("unknown-style") == "default"
    assert normalize_style_id(None) == "default"
    cfg = Config(tmp_path / "c.json")
    assert cfg.get("dialogue_style") == "default"
    cfg.update({"dialogue_style": "gp_lambiase", "llm_api_key": "sk-local-secret"})
    reloaded = Config(tmp_path / "c.json")
    assert reloaded.get("dialogue_style") == "gp_lambiase"
    assert reloaded.get("llm_api_key") == "sk-local-secret"
    assert reloaded.public()["llm_api_key"] == MASK
    reloaded.update({"dialogue_style": "not-exist"})
    assert reloaded.get("dialogue_style") == "default"


def test_style_block_keeps_rules_and_injects_examples() -> None:
    assert build_style_block("default", user_text="进站吗") == ""
    gp = get_style("gp_lambiase")
    block = build_style_block("gp_lambiase", user_text="现在进站抢 undercut 怎么样？", gear="standard")
    assert "对话风格覆盖" in block and "2025规则底线" in block
    assert gp.prompt_overlay.strip() in block
    assert "只模仿说话方式" in block

    # Qualifying query should pull a qualifying exemplar into the context window.
    qblock = build_style_block("gp_lambiase", user_text="排位赛 Q3 出场圈怎么准备？", gear="standard")
    assert qblock != block

    msgs = build_messages(
        system_prompt=DEFAULT_SYSTEM_PROMPT,
        snapshot=RaceState().snapshot(),
        gear="standard",
        history=[],
        user_text="该进站吗",
        style_block=block,
    )
    sys_texts = [m["content"] for m in msgs if m["role"] == "system"]
    assert sys_texts[0] == DEFAULT_SYSTEM_PROMPT.strip()
    assert any(RULES_KNOWLEDGE_2025 in t for t in sys_texts)
    assert any("对话风格覆盖" in t for t in sys_texts)


def test_style_text_passes_rule_guard_and_stays_chinese_primary() -> None:
    for st in STYLE_REGISTRY.values():
        texts = [st.prompt_overlay, *st.preview_lines, st.tts_preview_text]
        for d in st.sample_dialogues:
            texts.append(d["engineer"])
        for ex in st.exemplars:
            texts.append(str(ex.get("engineer", "")))
        for text in texts:
            if not text:
                continue
            safe, issues = sanitize_response(text)
            assert not issues and safe == text, (st.id, text, issues)
            # No internal rule recitals or AI-template boilerplate in sample radio lines
            for line in [*st.preview_lines, *(d["engineer"] for d in st.sample_dialogues), *(str(e.get("engineer", "")) for e in st.exemplars)]:
                for bad in ("作为AI", "作为 AI", "根据规则", "根据2025", "补油", "加油", "仅供参考", "```"):
                    assert bad not in line, (st.id, bad, line)
    # GP overlay explicitly enforces Chinese-primary with English terminology
    gp = get_style("gp_lambiase")
    assert "中文" in gp.prompt_overlay and "undercut" in gp.prompt_overlay


def test_service_style_switch_and_mock_stream(tmp_path: Path) -> None:
    class DummyAudio:
        def __init__(self) -> None:
            self.spoken: list[str] = []

        def preview_tts(self, text: str) -> dict[str, Any]:
            self.spoken.append(text)
            return {"ok": True, "message": f"正在试听（{len(text)}字）"}

    async def run() -> None:
        cfg = Config(tmp_path / "svc.json")
        cfg.set_runtime("tts_enabled", True)
        state = RaceState()
        for pkt in full_packets(lap=20, total_laps=58):
            state.apply(pkt)
        audio = DummyAudio()
        svc = EngineerService(cfg, state, audio=audio, mock=True)

        default_reply = "".join([p async for p in svc._mock_stream(kind="reply", trigger=None, user_text="该进站吗？")])
        assert "演示模式" in default_reply

        settings, err = await svc.update_settings({"dialogue_style": "gp_lambiase"})
        assert err is None and settings["dialogue_style"] == "gp_lambiase"
        assert svc.ui_state()["ai"]["dialogue_style"] == "gp_lambiase"
        assert svc.ui_state()["ai"]["dialogue_style_label"] == "GP 风格"
        assert any("对话风格已切换" in m.get("text", "") for m in svc.messages if m.get("role") == "system")

        gp_reply = "".join([p async for p in svc._mock_stream(kind="reply", trigger=None, user_text="现在进站抢 undercut 怎么样？")])
        assert "演示" in gp_reply and gp_reply != default_reply
        assert "undercut" in gp_reply or "box" in gp_reply or "进" in gp_reply
        assert not any(x in gp_reply for x in ("补油", "进站加油", "根据规则"))

        # Default config reset path keeps working
        p = await svc.reset_prompt()
        assert p == DEFAULT_SYSTEM_PROMPT

        tts = await svc.preview_style_tts("gp_lambiase", None)
        assert tts["ok"] and audio.spoken and "box" in audio.spoken[-1].lower()

        trial = await svc.preview_style_trial("gp_lambiase", None)
        assert trial["ok"] and trial["simulated"] is True and trial["text"]
    asyncio.run(run())


async def _http_fixture(tmp_path: Path) -> tuple[GridMindServer, Any]:
    from argparse import Namespace
    srv = GridMindServer.__new__(GridMindServer)
    srv.args = Namespace(host="127.0.0.1", port=0)
    srv.port = 0
    cfg = Config(tmp_path / "http.json")
    cfg.update({"llm_api_key": "sk-never-leak-test"})
    srv.config = cfg
    srv.service = EngineerService(cfg, RaceState(), mock=True)
    srv.audio = None
    srv.ws_clients = set()
    srv.runner = None
    srv.store = None
    # Use the real production route table so missing static/page routes are caught.
    await srv._setup_http()
    return srv, srv.runner


def test_styles_http_api_and_cross_site_protection(tmp_path: Path) -> None:
    async def run() -> None:
        srv, server = await _http_fixture(tmp_path)
        port = srv.port
        origin = f"http://127.0.0.1:{port}"
        good = {"Origin": origin, "Content-Type": "application/json"}
        async with ClientSession() as s:
            # Page + static assets
            async with s.get(f"{origin}/styles") as r:
                assert r.status == 200
                html = await r.text()
                assert "对话风格" in html and 'href="dialogue_styles.css"' in html and 'src="dialogue_styles.js"' in html
            for asset in ("dialogue_styles.css", "dialogue_styles.js"):
                async with s.get(f"{origin}/{asset}") as r:
                    assert r.status == 200 and len(await r.text()) > 100

            # GET list does not leak secrets
            async with s.get(f"{origin}/api/styles") as r:
                assert r.status == 200
                raw = await r.text()
                assert "sk-never-leak-test" not in raw
                data = json.loads(raw)
                ids = [x["id"] for x in data["styles"]]
                assert "default" in ids and "gp_lambiase" in ids

            # Cross-site / non-JSON writes rejected before handler
            body = json.dumps({"style_id": "gp_lambiase"})
            for path in ("/api/styles/select", "/api/styles/tts", "/api/styles/trial"):
                for headers, expected in [
                    ({"Origin": "https://evil.example", "Content-Type": "application/json"}, 403),
                    ({"Content-Type": "application/json"}, 403),
                    ({"Origin": origin, "Content-Type": "text/plain"}, 415),
                ]:
                    async with s.post(f"{origin}{path}", data=body, headers=headers) as r:
                        assert r.status == expected
            assert srv.config.get("dialogue_style") == "default"

            # Unknown style rejected cleanly
            async with s.post(f"{origin}/api/styles/select", data=json.dumps({"style_id": "evil"}), headers=good) as r:
                assert r.status == 400
            assert srv.config.get("dialogue_style") == "default"

            # Valid select persists and updates service
            async with s.post(f"{origin}/api/styles/select", data=json.dumps({"style_id": "gp_lambiase"}), headers=good) as r:
                assert r.status == 200
                payload = await r.json()
                assert payload["ok"] and payload["active"] == "gp_lambiase"
                assert "sk-never-leak-test" not in json.dumps(payload)
            assert Config(srv.config.path).get("dialogue_style") == "gp_lambiase"
        await server.cleanup()
    asyncio.run(run())
