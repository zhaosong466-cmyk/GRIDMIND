"""Strict, local, per-driver career archive with controlled imports/exports.

The AI never edits this file directly. Vision responses are parsed into a
small fixed document envelope, validated here, merged deterministically, and
only then written by application code. Screenshot bytes and archive bundles
stay inside the workspace.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import math
import os
import re
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

from . import __version__
from .config import ASSETS_DIR, CAREERS_DIR, CONFIG_PATH, DATA_DIR, EVIDENCE_DIR

SCHEMA_VERSION = 1
INDEX_PATH = CAREERS_DIR / "index.json"
DOC_TYPES = ("standings", "performance", "race_result")
EXPORT_FORMATS = {"season": "gridmind.season", "career": "gridmind.career", "backup": "gridmind.backup"}
DOC_ALLOWED_KEYS = {"document_type", "title", "period", "tables", "notes", "confidence", "uncertainties"}
SENSITIVE_KEYS = {"llm_api_key", "cloud_asr_api_key"}
MAX_ZIP_BYTES = 350 * 1024 * 1024


class CareerError(ValueError):
    pass


class CareerValidationError(CareerError):
    def __init__(self, errors: list[str] | str):
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__("；".join(self.errors[:8]))


def _now() -> float:
    return round(time.time(), 3)


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _text(value: Any, limit: int = 240) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        raise CareerValidationError("文本字段必须是字符串")
    s = str(value).replace("\x00", "").strip()
    return " ".join(s.split())[:limit]


def _num_or_none(value: Any) -> float | int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value if math.isfinite(float(value)) else None
    s = str(value).strip().replace(",", "")
    if not s:
        return None
    try:
        f = float(s)
        return int(f) if f.is_integer() and "." not in s else f
    except ValueError:
        return None


def _atomic_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp-{uuid.uuid4().hex[:6]}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _norm_doc_type(doc_type: str) -> str:
    dt = str(doc_type or "").strip().lower()
    if dt not in DOC_TYPES:
        raise CareerValidationError(f"不支持的档案类型：{doc_type}")
    return dt


def _safe_column_key(raw: Any, fallback: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_]+", "_", str(raw or "")).strip("_").lower()[:32]
    if not s:
        s = fallback
    if s[0].isdigit():
        s = "c_" + s
    return s


def validate_tables(tables: Any) -> list[dict[str, Any]]:
    errors: list[str] = []
    if not isinstance(tables, list) or not tables:
        raise CareerValidationError("tables 必须是非空数组")
    if len(tables) > 24:
        raise CareerValidationError("表格数量超过上限 24")
    out: list[dict[str, Any]] = []
    seen_tables: set[str] = set()
    for ti, raw in enumerate(tables):
        if not isinstance(raw, dict):
            errors.append(f"tables[{ti}] 必须是对象")
            continue
        extra = set(raw) - {"key", "title", "columns", "rows"}
        if extra:
            errors.append(f"tables[{ti}] 有未知字段：{sorted(extra)}")
        title = _text(raw.get("title") or f"数据表 {ti + 1}", 80)
        tkey = _safe_column_key(raw.get("key") or title, f"table_{ti + 1}")
        if tkey in seen_tables:
            tkey = f"{tkey}_{ti + 1}"
        seen_tables.add(tkey)
        raw_cols = raw.get("columns")
        if not isinstance(raw_cols, list) or not raw_cols:
            errors.append(f"表 {title} 缺少 columns")
            continue
        if len(raw_cols) > 30:
            errors.append(f"表 {title} 列数超过上限 30")
            continue
        cols: list[dict[str, str]] = []
        col_keys: set[str] = set()
        for ci, raw_col in enumerate(raw_cols):
            if not isinstance(raw_col, dict):
                errors.append(f"表 {title} 的 columns[{ci}] 必须是对象")
                continue
            key = _safe_column_key(raw_col.get("key") or raw_col.get("label"), f"col_{ci + 1}")
            while key in col_keys:
                key = f"{key}_{ci + 1}"
            col_keys.add(key)
            cols.append({"key": key, "label": _text(raw_col.get("label") or key, 48) or key})
        if len(cols) != len(raw_cols):
            continue
        raw_rows = raw.get("rows")
        if not isinstance(raw_rows, list) or not raw_rows:
            errors.append(f"表 {title} 缺少有效数据行")
            continue
        if len(raw_rows) > 300:
            errors.append(f"表 {title} 行数超过上限 300")
            continue
        rows: list[dict[str, Any]] = []
        for ri, raw_row in enumerate(raw_rows):
            if not isinstance(raw_row, dict):
                errors.append(f"表 {title} 的 rows[{ri}] 必须是对象")
                continue
            unknown = set(raw_row) - col_keys
            if unknown:
                errors.append(f"表 {title} 第 {ri + 1} 行含未定义列：{sorted(unknown)[:4]}")
                continue
            row: dict[str, Any] = {}
            for ck in col_keys:
                val = raw_row.get(ck)
                if isinstance(val, bool):
                    val = "是" if val else "否"
                elif isinstance(val, (int, float)):
                    if not math.isfinite(float(val)):
                        errors.append(f"表 {title} 第 {ri + 1} 行 {ck} 非有限数字")
                        val = None
                elif val is None:
                    val = None
                elif isinstance(val, str):
                    val = _text(val, 220) or None
                else:
                    errors.append(f"表 {title} 第 {ri + 1} 行 {ck} 只能是文本/数字/空")
                    val = None
                row[ck] = val
            if all(v is None for v in row.values()):
                continue
            rows.append(row)
        if not rows:
            errors.append(f"表 {title} 没有有效数据行")
            continue
        out.append({"key": tkey, "title": title, "columns": cols, "rows": rows})
    if errors:
        raise CareerValidationError(errors)
    return out


DOMAIN_NOTES = {
    "race_standings": "积分口径：TOT 为当前正赛+冲刺赛合计积分；各分站格是正赛名次，冲刺赛名次不在本表显示。正赛表与冲刺赛表的 TOT 不可相加。",
    "sprint_standings": "积分口径：TOT 仍是当前正赛+冲刺赛合计积分，不是冲刺赛单独积分；各格是冲刺赛名次，不可与正赛表的 TOT 重复累加。",
    "rnd_progress_teams": "图表口径：横轴数字是生涯模式累计比赛场次编号（第一赛季第一场为 1），不是赛季积分、圈数或分站名次；折线没有逐点数字标签，只记录图例与可见相对走势，不把近似像素读成精确等级。",
    "rnd_progress_axis": "图表口径：每一行横轴数字是生涯模式累计比赛场次编号（第一赛季第一场为 1）；底部名次仅照抄该刻度正下方原文，不转换成积分或推断归属。",
}


def _domain_notes(doc_type: str, tables: list[dict[str, Any]]) -> list[str]:
    """Deterministic archive notes for calibrated screenshot schemas."""
    keys = {t.get("key") for t in tables}
    out: list[str] = []
    if doc_type == "standings":
        for key in ("race_standings", "sprint_standings"):
            if key in keys:
                out.append(DOMAIN_NOTES[key])
    elif doc_type == "performance":
        for key in ("rnd_progress_teams", "rnd_progress_axis"):
            if key in keys:
                out.append(DOMAIN_NOTES[key])
    return out


def validate_document(raw: Any, expected_type: str | None = None, *, allow_source: bool = False) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise CareerValidationError("识图结果必须是 JSON 对象")
    allowed = DOC_ALLOWED_KEYS | ({"source"} if allow_source else set())
    unknown = set(raw) - allowed
    if unknown:
        raise CareerValidationError(f"识图结果包含未允许字段：{sorted(unknown)}")
    doc_type = _norm_doc_type(raw.get("document_type") or expected_type or "")
    if expected_type and doc_type != expected_type:
        raise CareerValidationError(f"识图结果的 document_type={doc_type} 与期望 {expected_type} 不一致")
    tables = validate_tables(raw.get("tables"))
    notes_raw = raw.get("notes") if isinstance(raw.get("notes"), list) else []
    model_notes = [_text(x, 500) for x in notes_raw if _text(x, 500)]
    domain_notes = _domain_notes(doc_type, tables)
    notes = (domain_notes + [n for n in model_notes if n not in domain_notes])[:20]
    unc_raw = raw.get("uncertainties") if isinstance(raw.get("uncertainties"), list) else []
    uncertainties = [_text(x, 500) for x in unc_raw if _text(x, 500)][:20]
    conf = raw.get("confidence")
    confidence: float | None = None
    if isinstance(conf, (int, float)) and not isinstance(conf, bool) and math.isfinite(float(conf)):
        confidence = max(0.0, min(1.0, float(conf)))
    result = {
        "document_type": doc_type,
        "title": _text(raw.get("title") or "", 100),
        "period": _text(raw.get("period") or "", 100),
        "tables": tables,
        "notes": notes,
        "confidence": confidence,
        "uncertainties": uncertainties,
    }
    if allow_source and isinstance(raw.get("source"), dict):
        src = raw["source"]
        result["source"] = {"type": _text(src.get("type") or "manual", 20), "updated_at": src.get("updated_at", _now())}
        if isinstance(src.get("attachment_ids"), list):
            result["source"]["attachment_ids"] = [str(x)[:64] for x in src["attachment_ids"][:40]]
    return result


def _table_signature(table: dict[str, Any]) -> str:
    return json.dumps(table, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def merge_documents(docs: list[dict[str, Any]]) -> dict[str, Any]:
    """Deterministically merge multiple validated docs of one type for one batch."""
    if not docs:
        raise CareerValidationError("没有可合并的识图结果")
    kind = docs[0]["document_type"]
    if any(d["document_type"] != kind for d in docs):
        raise CareerValidationError("同一批只允许一种识图类型")
    tables: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    seen_rows: dict[str, set[str]] = {}
    notes: list[str] = []
    unc: list[str] = []
    confs: list[float] = []
    for d in docs:
        if d.get("confidence") is not None:
            confs.append(float(d["confidence"]))
        for n in d.get("notes", []):
            if n not in notes:
                notes.append(n)
        for u in d.get("uncertainties", []):
            if u not in unc:
                unc.append(u)
        for t in d.get("tables", []):
            key = t["key"]
            if key not in by_key:
                cols = [dict(c) for c in t["columns"]]
                nt = {"key": key, "title": t["title"], "columns": cols, "rows": []}
                by_key[key] = nt
                seen_rows[key] = set()
                tables.append(nt)
            target = by_key[key]
            colmap = {c["key"]: c for c in target["columns"]}
            added_col = False
            for c in t["columns"]:
                if c["key"] not in colmap:
                    target["columns"].append(dict(c))
                    colmap[c["key"]] = c
                    added_col = True
            if added_col:
                # Existing rows predate newly discovered columns: canonicalise
                # them to null and refresh signatures so overlapping rows dedupe.
                for row in target["rows"]:
                    for c in target["columns"]:
                        row.setdefault(c["key"], None)
                seen_rows[key] = {json.dumps({c["key"]: row.get(c["key"]) for c in target["columns"]}, ensure_ascii=False, sort_keys=True) for row in target["rows"]}
            for row in t["rows"]:
                norm = {c["key"]: row.get(c["key"]) for c in target["columns"]}
                sig = json.dumps(norm, ensure_ascii=False, sort_keys=True)
                if sig not in seen_rows[key]:
                    seen_rows[key].add(sig)
                    target["rows"].append(norm)
    first = docs[0]
    merged = {
        "document_type": kind, "title": first.get("title", ""), "period": first.get("period", ""),
        "tables": tables, "notes": notes[:30], "uncertainties": unc[:30],
        "confidence": min(confs) if confs else None,
    }
    # Round-trip the strict validator on the merged result.
    return validate_document(merged, kind)


def _empty_doc(doc_type: str) -> None:
    return None


class CareerStore:
    def __init__(self, *, careers_dir: Path = CAREERS_DIR, index_path: Path = INDEX_PATH,
                 evidence_dir: Path = EVIDENCE_DIR, assets_dir: Path = ASSETS_DIR,
                 config_path: Path = CONFIG_PATH) -> None:
        self.careers_dir, self.index_path = Path(careers_dir), Path(index_path)
        self.evidence_dir, self.assets_dir, self.config_path = Path(evidence_dir), Path(assets_dir), Path(config_path)
        self._lock = threading.RLock()
        self._index: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "active_id": None, "profiles": []}
        for d in (self.careers_dir, self.evidence_dir, self.assets_dir): d.mkdir(parents=True, exist_ok=True)
        self._load_index()
        self.notice: dict[str, Any] | None = None
        self._notice_session: str | None = None

    # ------------------------------------------------------------ index/store
    def _load_index(self) -> None:
        if not self.index_path.exists():
            self._save_index()
            return
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))
            valid_profiles = []
            for p in raw.get("profiles", []):
                pid = str(p.get("id") or "")
                if pid and self._career_path(pid).exists():
                    valid_profiles.append({"id": pid, "name": _text(p.get("name"), 60) or pid, "created_at": p.get("created_at", _now()), "updated_at": p.get("updated_at", _now())})
            active = raw.get("active_id") if any(p["id"] == raw.get("active_id") for p in valid_profiles) else None
            self._index = {"schema_version": SCHEMA_VERSION, "active_id": active or (valid_profiles[0]["id"] if valid_profiles else None), "profiles": valid_profiles}
        except Exception:
            self._index = {"schema_version": SCHEMA_VERSION, "active_id": None, "profiles": []}
            self._save_index()

    def _save_index(self) -> None:
        _atomic_json(self.index_path, self._index)

    def _career_path(self, driver_id: str) -> Path:
        if not re.fullmatch(r"[a-z0-9_\-]{3,48}", driver_id or ""):
            raise CareerError("无效的车手档案 ID")
        return self.careers_dir / f"{driver_id}.json"

    def _new_career(self, driver_id: str, display_name: str, team: str = "", car_number: Any = "") -> dict[str, Any]:
        now = _now()
        return {
            "schema_version": SCHEMA_VERSION, "kind": "gridmind.career", "driver_id": driver_id,
            "created_at": now, "updated_at": now, "revision": 1,
            "profile": {"display_name": _text(display_name, 60) or "新车手", "team": _text(team, 60), "car_number": _text(car_number, 12), "notes": ""},
            "seasons": [], "attachments": [],
        }

    def _load_career(self, driver_id: str) -> dict[str, Any]:
        p = self._career_path(driver_id)
        if not p.exists():
            raise CareerError("车手档案不存在")
        data = json.loads(p.read_text(encoding="utf-8"))
        validate_career(data)
        if data["driver_id"] != driver_id:
            raise CareerError("车手档案 ID 与文件名不一致")
        return data

    def _save_career(self, data: dict[str, Any], *, touch: bool = True) -> None:
        validate_career(data)
        if touch:
            data["updated_at"] = _now()
            data["revision"] = int(data.get("revision", 0)) + 1
        _atomic_json(self._career_path(data["driver_id"]), data)
        for p in self._index["profiles"]:
            if p["id"] == data["driver_id"]:
                p["name"] = data["profile"]["display_name"]
                p["updated_at"] = data["updated_at"]
        self._save_index()

    # ----------------------------------------------------------- driver ops
    def create_driver(self, display_name: str, team: str = "", car_number: Any = "") -> dict[str, Any]:
        with self._lock:
            name = _text(display_name, 60)
            if not name:
                raise CareerError("请填写车手名称")
            did = _uid("drv")
            data = self._new_career(did, name, team, car_number)
            self._save_career(data, touch=False)
            self._index["profiles"].append({"id": did, "name": name, "created_at": data["created_at"], "updated_at": data["updated_at"]})
            self._index["active_id"] = did
            self._save_index()
            self.notice = None
            return copy.deepcopy(data)

    def select_driver(self, driver_id: str) -> dict[str, Any]:
        with self._lock:
            if not any(p["id"] == driver_id for p in self._index["profiles"]):
                raise CareerError("车手档案不存在")
            self._load_career(driver_id)
            self._index["active_id"] = driver_id
            self._save_index()
            self.notice = None
            return copy.deepcopy(self._index)

    def active_id(self) -> str | None:
        with self._lock:
            return self._index.get("active_id")

    def active_driver_name(self) -> str | None:
        """Display name for the active profile (public state query, never touches disk)."""
        with self._lock:
            active = self._index.get("active_id")
            return next((p.get("name") for p in self._index.get("profiles", []) if p.get("id") == active), None)

    def reload_index(self) -> None:
        """Re-read the on-disk index after a full backup restore replaced it."""
        with self._lock:
            self._load_index()
            self.notice = None

    def update_driver(self, driver_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._load_career(driver_id)
            prof = data["profile"]
            if "display_name" in patch:
                name = _text(patch["display_name"], 60)
                if not name: raise CareerError("车手名称不能为空")
                prof["display_name"] = name
            for key in ("team", "car_number", "notes"):
                if key in patch: prof[key] = _text(patch[key], 400 if key == "notes" else 60)
            self._save_career(data)
            return copy.deepcopy(data)

    def delete_driver(self, driver_id: str) -> None:
        with self._lock:
            if not any(p["id"] == driver_id for p in self._index["profiles"]):
                raise CareerError("车手档案不存在")
            self._career_path(driver_id).unlink(missing_ok=True)
            self._index["profiles"] = [p for p in self._index["profiles"] if p["id"] != driver_id]
            if self._index.get("active_id") == driver_id:
                self._index["active_id"] = self._index["profiles"][0]["id"] if self._index["profiles"] else None
            self.notice = None
            self._save_index()
            # Evidence remains in workspace only until explicit export/cleanup;
            # remove this driver's evidence directory as part of confirmed delete.
            import shutil
            shutil.rmtree(self.evidence_dir / driver_id, ignore_errors=True)

    # ----------------------------------------------------------- season ops
    def _find_season(self, data: dict[str, Any], season_id: str) -> dict[str, Any]:
        for s in data["seasons"]:
            if s["id"] == season_id: return s
        raise CareerError("赛季不存在")

    def _find_round(self, season: dict[str, Any], round_id: str) -> dict[str, Any]:
        for r in season["rounds"]:
            if r["id"] == round_id: return r
        raise CareerError("分站不存在")

    def add_season(self, driver_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._load_career(driver_id)
            now = _now()
            year = _text(payload.get("year") or time.localtime().tm_year, 12)
            label = _text(payload.get("label") or f"{year} 赛季", 80)
            season = {
                "id": _uid("sea"), "label": label, "year": year, "series": _text(payload.get("series") or "F1", 40),
                "team": _text(payload.get("team"), 60), "status": _text(payload.get("status") or "active", 16),
                "notes": _text(payload.get("notes"), 800), "created_at": now, "updated_at": now,
                "standings": None, "performance": None, "rounds": [],
            }
            if season["status"] not in {"active", "completed", "historical"}:
                season["status"] = "active"
            data["seasons"].append(season)
            self._save_career(data)
            return copy.deepcopy(season)

    def update_season(self, driver_id: str, season_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._load_career(driver_id); s = self._find_season(data, season_id)
            for key, limit in (("label", 80), ("year", 12), ("series", 40), ("team", 60), ("notes", 800)):
                if key in patch: s[key] = _text(patch[key], limit)
            if "label" in patch and not s["label"]: raise CareerError("赛季名称不能为空")
            if "status" in patch and _text(patch["status"], 16) in {"active", "completed", "historical"}:
                s["status"] = _text(patch["status"], 16)
            s["updated_at"] = _now()
            self._save_career(data)
            return copy.deepcopy(s)

    def delete_season(self, driver_id: str, season_id: str) -> None:
        with self._lock:
            data = self._load_career(driver_id); s = self._find_season(data, season_id)
            att_ids = {a["id"] for a in data["attachments"] if a.get("season_id") == season_id}
            data["seasons"] = [x for x in data["seasons"] if x["id"] != season_id]
            data["attachments"] = [a for a in data["attachments"] if a.get("season_id") != season_id]
            self._save_career(data)

    def add_round(self, driver_id: str, season_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._load_career(driver_id); s = self._find_season(data, season_id); now = _now()
            r = {"id": _uid("rnd"), "round": _text(payload.get("round") or len(s["rounds"]) + 1, 12),
                 "name": _text(payload.get("name") or "分站", 80), "notes": _text(payload.get("notes"), 800),
                 "created_at": now, "updated_at": now, "race_result": None}
            s["rounds"].append(r); s["updated_at"] = now
            self._save_career(data)
            return copy.deepcopy(r)

    def update_round(self, driver_id: str, season_id: str, round_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._load_career(driver_id); s = self._find_season(data, season_id); r = self._find_round(s, round_id)
            for key, limit in (("round", 12), ("name", 80), ("notes", 800)):
                if key in patch: r[key] = _text(patch[key], limit)
            r["updated_at"] = _now(); s["updated_at"] = r["updated_at"]
            self._save_career(data)
            return copy.deepcopy(r)

    def delete_round(self, driver_id: str, season_id: str, round_id: str) -> None:
        with self._lock:
            data = self._load_career(driver_id); s = self._find_season(data, season_id)
            self._find_round(s, round_id)
            s["rounds"] = [r for r in s["rounds"] if r["id"] != round_id]
            data["attachments"] = [a for a in data["attachments"] if a.get("round_id") != round_id]
            s["updated_at"] = _now(); self._save_career(data)

    def save_document(self, driver_id: str, season_id: str, doc_type: str, raw_doc: dict[str, Any], *, round_id: str | None = None, source: str = "manual") -> dict[str, Any]:
        with self._lock:
            dt = _norm_doc_type(doc_type)
            data = self._load_career(driver_id); s = self._find_season(data, season_id)
            clean_raw = {k: v for k, v in raw_doc.items() if k != "source"} if isinstance(raw_doc, dict) else raw_doc
            doc = validate_document(clean_raw, dt)
            if dt == "race_result":
                if not round_id: raise CareerError("分站成绩必须指定 round_id")
                r = self._find_round(s, round_id)
                doc["source"] = {"type": source, "updated_at": _now()}
                r["race_result"] = doc; r["updated_at"] = _now()
            else:
                if round_id: raise CareerError("赛季积分榜/性能页面不应指定 round_id")
                if dt not in {"standings", "performance"}: raise CareerError("该类型必须关联分站")
                doc["source"] = {"type": source, "updated_at": _now()}
                s[dt] = doc
            s["updated_at"] = _now()
            self._save_career(data)
            return copy.deepcopy(doc)

    def clear_document(self, driver_id: str, season_id: str, doc_type: str, round_id: str | None = None) -> None:
        with self._lock:
            dt = _norm_doc_type(doc_type); data = self._load_career(driver_id); s = self._find_season(data, season_id)
            if dt == "race_result":
                r = self._find_round(s, round_id or ""); r["race_result"] = None; r["updated_at"] = _now()
            elif dt in {"standings", "performance"}:
                s[dt] = None
            else:
                raise CareerError("不支持清除该档案类型")
            s["updated_at"] = _now(); self._save_career(data)

    # -------------------------------------------------------- attachments/vision
    def register_attachment(self, driver_id: str, data: bytes, filename: str, mime: str, doc_type: str, *, season_id: str = "", round_id: str | None = None) -> dict[str, Any]:
        """Store content-addressed evidence and return existing record on duplicate."""
        with self._lock:
            dt = _norm_doc_type(doc_type)
            career = self._load_career(driver_id)
            sha = hashlib.sha256(data).hexdigest()
            for a in career["attachments"]:
                if a.get("sha256") == sha and a.get("doc_type") == dt and a.get("season_id") == season_id and a.get("round_id") == round_id:
                    return copy.deepcopy(a)
            s = self._find_season(career, season_id)
            if dt == "race_result":
                if not round_id: raise CareerError("分站截图必须指定 target round")
                self._find_round(s, round_id)
            elif round_id:
                raise CareerError("赛季积分榜/性能截图不应指定 round_id")
            ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(mime, ".img")
            stored_name = f"{sha[:24]}{ext}"
            folder = self.evidence_dir / driver_id
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / stored_name
            if not path.exists(): path.write_bytes(data)
            att = {"id": _uid("att"), "kind": dt, "doc_type": dt, "season_id": season_id, "round_id": round_id,
                   "filename": _text(filename, 160) or stored_name, "mime": mime, "size": len(data), "sha256": sha,
                   "stored_name": stored_name, "created_at": _now(), "status": "pending", "error": None}
            career["attachments"].append(att)
            self._save_career(career)
            return copy.deepcopy(att)

    def mark_attachment(self, driver_id: str, attachment_id: str, status: str, error: str | None = None) -> None:
        with self._lock:
            data = self._load_career(driver_id)
            for a in data["attachments"]:
                if a["id"] == attachment_id:
                    a["status"] = status; a["error"] = error
                    self._save_career(data); return

    def commit_extraction(self, driver_id: str, doc_type: str, raw_docs: list[dict[str, Any]], *, season_id: str, round_id: str | None = None, attachment_ids: list[str] | None = None) -> dict[str, Any]:
        dt = _norm_doc_type(doc_type)
        docs = [validate_document(d, dt) for d in raw_docs]
        merged = merge_documents(docs)
        with self._lock:
            data = self._load_career(driver_id); s = self._find_season(data, season_id)
            merged["source"] = {"type": "vision", "updated_at": _now(), "attachment_ids": list(attachment_ids or [])}
            if dt == "race_result":
                if not round_id: raise CareerError("分站成绩必须指定 round_id")
                r = self._find_round(s, round_id); r["race_result"] = merged; r["updated_at"] = _now()
            else:
                if round_id: raise CareerError("赛季档案不应关联分站")
                s[dt] = merged
            s["updated_at"] = _now()
            self._save_career(data)
            for aid in attachment_ids or []:
                for a in data["attachments"]:
                    if a["id"] == aid:
                        a["status"] = "recognized"; a["error"] = None
            if attachment_ids:
                self._save_career(data, touch=False)
            return copy.deepcopy(merged)

    def delete_attachment(self, driver_id: str, attachment_id: str) -> bool:
        """Remove one evidence record from a driver's archive atomically; return whether it existed."""
        with self._lock:
            data = self._load_career(driver_id)
            before = len(data["attachments"])
            data["attachments"] = [a for a in data["attachments"] if a.get("id") != attachment_id]
            if len(data["attachments"]) == before:
                return False
            self._save_career(data)
            return True

    # -------------------------------------------------------- serialization/AI
    def state(self, driver_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            active = driver_id or self._index.get("active_id")
            career = None
            if active and any(p["id"] == active for p in self._index["profiles"]):
                try: career = self._load_career(active)
                except Exception: career = None
            return {"ok": True, "active_id": self._index.get("active_id"), "profiles": copy.deepcopy(self._index["profiles"]), "career": career, "notice": copy.deepcopy(self.notice)}

    def career_context(self, max_chars: int = 9000) -> str:
        with self._lock:
            did = self._index.get("active_id")
            if not did:
                return "<career_archive>\n当前未选择车手生涯档案。若车手询问跨赛季积分、生涯历史或研发性能档案，请说明尚未创建/导入对应档案；不要编造。\n</career_archive>"
            try: c = self._load_career(did)
            except Exception as exc:
                return f"<career_archive>\n车手生涯档案不可读（{type(exc).__name__}）。请告知无法读取档案，不要编造。\n</career_archive>"
            prof = c["profile"]
            lines = [f'<career_archive driver="{_text(prof["display_name"], 60)}" updated_epoch="{c["updated_at"]}">',
                     "说明：这是玩家通过截图视觉识别或手工编辑维护的跨赛季档案，不是实时遥测。只可引用下列已存在的数据；未记录或标注不确定的内容要明说未知，不能用模型记忆补齐。关于当前一轮的实时事实以 <race_state> 为准。"]
            if not c["seasons"]:
                lines.append("该车手暂无历史赛季档案。")
            seasons = list(reversed(c["seasons"]))  # latest first
            for idx, s in enumerate(seasons):
                if len("\n".join(lines)) > max_chars:
                    lines.append(f"…另有 {len(seasons) - idx} 个更早赛季因长度限制未展开。")
                    break
                lines.append(f"【{_text(s['label'],80)}】年份={s['year']} 系列={s['series']} 状态={s['status']}" + (f" 车队={s['team']}" if s.get("team") else "") + (f" 备注={_text(s['notes'],200)}" if s.get("notes") else ""))
                for dt, dtitle in (("standings", "积分榜"), ("performance", "研发性能")):
                    doc = s.get(dt)
                    if not doc:
                        lines.append(f"  {dtitle}：未录入。")
                        continue
                    src = doc.get("source", {})
                    lines.append(f"  {dtitle}：标题={doc.get('title') or '—'}；周期={doc.get('period') or '—'}；来源={src.get('type','未知')}；置信度={doc.get('confidence') if doc.get('confidence') is not None else '未给'}")
                    for t in doc["tables"]:
                        labels = [col["label"] for col in t["columns"]]
                        lines.append(f"    - {t['title']}：列[{' | '.join(labels)}]")
                        for row in t["rows"]:
                            vals = ["—" if row.get(col["key"]) is None else str(row.get(col["key"])) for col in t["columns"]]
                            lines.append("      " + " | ".join(vals))
                    if doc.get("notes"): lines.append("    说明：" + "；".join(doc["notes"][:4]))
                    if doc.get("uncertainties"): lines.append("    不确定：" + "；".join(doc["uncertainties"][:4]))
                if s["rounds"]:
                    lines.append("  分站记录：")
                    for r in s["rounds"]:
                        head = f"    R{r['round']} {r['name']}："
                        if not r.get("race_result"):
                            lines.append(head + "尚无成绩数据" + (f"（{_text(r['notes'],100)}）" if r.get("notes") else ""))
                        else:
                            doc = r["race_result"]
                            lines.append(head + f"{doc.get('title') or '成绩'}")
                            for t in doc["tables"]:
                                labels = [col["label"] for col in t["columns"]]
                                lines.append(f"      表 {t['title']} 列[{' | '.join(labels)}]")
                                for row in t["rows"]:
                                    vals = ["—" if row.get(col["key"]) is None else str(row.get(col["key"])) for col in t["columns"]]
                                    lines.append("        " + " | ".join(vals))
                            if doc.get("uncertainties"): lines.append("        不确定：" + "；".join(doc["uncertainties"][:4]))
                else:
                    lines.append("  分站记录：暂无。")
            lines.append("</career_archive>")
            # Archive values come from screenshots/manual editing and must never
            # be able to close or spoof the surrounding system-memory tags.
            inner = "\n".join(lines[1:-1]).replace("<", "‹").replace(">", "›")
            text = lines[0] + "\n" + inner + "\n" + lines[-1]
            if len(text) > max_chars + 600:
                text = text[:max_chars] + "\n（档案过长，后续内容已截断；未知部分不要猜测。）\n</career_archive>"
            return text

    # --------------------------------------------------------- backup/export
    def _attachments_for_career(self, career: dict[str, Any], season_id: str | None = None) -> list[dict[str, Any]]:
        return [a for a in career.get("attachments", []) if season_id is None or a.get("season_id") == season_id]

    def _zip_bytes(self, files: dict[str, bytes]) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, content in files.items():
                zf.writestr(name, content)
        return buf.getvalue()

    def export_bundle(self, scope: str, *, driver_id: str | None = None, season_id: str | None = None) -> tuple[str, bytes]:
        with self._lock:
            stamp = time.strftime("%Y%m%d_%H%M%S")
            if scope == "season":
                if not driver_id or not season_id: raise CareerError("赛季导出需要 driver_id 与 season_id")
                c = self._load_career(driver_id); s = copy.deepcopy(self._find_season(c, season_id))
                payload = {"schema_version": SCHEMA_VERSION, "kind": "gridmind.season", "profile": c["profile"], "season": s,
                           "attachments": self._attachments_for_career(c, season_id)}
                files = {"manifest.json": json.dumps({"format": EXPORT_FORMATS[scope], "format_version": SCHEMA_VERSION, "exported_at": _now(), "contains": ["season.json", "evidence"]}, ensure_ascii=False).encode(), "season.json": json.dumps(payload, ensure_ascii=False, indent=2).encode()}
                for a in self._attachments_for_career(c, season_id):
                    p = self.evidence_dir / driver_id / a["stored_name"]
                    if p.exists(): files[f"evidence/{a['stored_name']}"] = p.read_bytes()
                name = f"GRIDMIND_Season_{secure_filename(s['label'])}_{stamp}.gmseason.zip"
                return name, self._zip_bytes(files)
            if scope == "career":
                if not driver_id: raise CareerError("车手生涯导出需要 driver_id")
                c = self._load_career(driver_id)
                files = {"manifest.json": json.dumps({"format": EXPORT_FORMATS[scope], "format_version": SCHEMA_VERSION, "exported_at": _now(), "contains": ["career.json", "evidence"]}, ensure_ascii=False).encode(), "career.json": json.dumps(c, ensure_ascii=False, indent=2).encode()}
                for a in self._attachments_for_career(c):
                    p = self.evidence_dir / driver_id / a["stored_name"]
                    if p.exists(): files[f"evidence/{a['stored_name']}"] = p.read_bytes()
                name = f"GRIDMIND_Career_{secure_filename(c['profile']['display_name'])}_{stamp}.gmcareer.zip"
                return name, self._zip_bytes(files)
            if scope != "backup":
                raise CareerError("未知的导出范围")
            config_data: Any = {}
            if self.config_path.exists():
                config_data = json.loads(self.config_path.read_text(encoding="utf-8"))
            manifest = {"format": EXPORT_FORMATS["backup"], "format_version": SCHEMA_VERSION, "exported_at": _now(), "app_version": __version__, "contains": ["config.json", "careers", "evidence", "assets"], "note": "备份包含 API Key 等私密配置，请妥善保管。"}
            files = {"manifest.json": json.dumps(manifest, ensure_ascii=False).encode(), "config.json": json.dumps(config_data, ensure_ascii=False, indent=2).encode(), "careers/index.json": json.dumps(self._index, ensure_ascii=False, indent=2).encode()}
            for prof in self._index["profiles"]:
                did = prof["id"]; c = self._load_career(did)
                files[f"careers/{did}.json"] = json.dumps(c, ensure_ascii=False, indent=2).encode()
                for a in c.get("attachments", []):
                    p = self.evidence_dir / did / a["stored_name"]
                    if p.exists(): files[f"evidence/{did}/{a['stored_name']}"] = p.read_bytes()
            if self.assets_dir.exists():
                for p in self.assets_dir.rglob("*"):
                    if p.is_file() and p.stat().st_size < 30 * 1024 * 1024:
                        files[f"assets/{p.relative_to(self.assets_dir).as_posix()}"] = p.read_bytes()
            name = f"GRIDMIND_Backup_{stamp}.gmbak.zip"
            return name, self._zip_bytes(files)

    # ------------------------------------------------------------- import
    def _read_zip(self, raw: bytes) -> tuple[dict[str, Any], dict[str, bytes]]:
        if len(raw) > MAX_ZIP_BYTES:
            raise CareerError("导入文件超过 350 MB 安全上限")
        try:
            zf = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile as exc:
            raise CareerError("不是有效的 GRIDMIND 导出包（ZIP 校验失败）") from exc
        with zf:
            info = zf.infolist()
            if len(info) > 3000:
                raise CareerError("导出包文件条目过多")
            total = sum(i.file_size for i in info)
            if total > MAX_ZIP_BYTES * 2:
                raise CareerError("导出包解压后体积异常")
            files: dict[str, bytes] = {}
            for i in info:
                name = i.filename.replace("\\", "/")
                if i.is_dir(): continue
                if name.startswith("/") or ".." in name.split("/") or ":" in name or name.startswith("__MACOSX"):
                    raise CareerError("导出包含有不安全的路径")
                if not re.fullmatch(r"[a-zA-Z0-9_\-./]+", name):
                    raise CareerError("导出包含有非法文件名")
                files[name] = zf.read(i)
        if "manifest.json" not in files:
            raise CareerError("导出包缺少 manifest.json")
        try: manifest = json.loads(files["manifest.json"].decode("utf-8"))
        except Exception as exc: raise CareerError("manifest.json 无法解析") from exc
        if not isinstance(manifest, dict) or manifest.get("format_version") != SCHEMA_VERSION:
            raise CareerError("不支持的导出包版本")
        return manifest, files

    def import_bundle(self, raw: bytes, *, expected_scope: str | None = None) -> dict[str, Any]:
        manifest, files = self._read_zip(raw)
        fmt = manifest.get("format")
        scope = next((k for k, v in EXPORT_FORMATS.items() if v == fmt), None)
        if not scope or (expected_scope and scope != expected_scope):
            raise CareerError("导出包类型不匹配")
        with self._lock:
            if scope == "backup":
                return self._import_backup(files)
            if scope == "career":
                return self._import_career(files)
            if scope == "season":
                return self._import_season(files, raw)
            raise CareerError("未知导入类型")

    def _import_backup(self, files: dict[str, bytes]) -> dict[str, Any]:
        if "config.json" not in files or "careers/index.json" not in files:
            raise CareerError("完整备份缺少 config.json 或 careers/index.json")
        try:
            config_data = json.loads(files["config.json"].decode("utf-8"))
            index = json.loads(files["careers/index.json"].decode("utf-8"))
        except Exception as exc:
            raise CareerError("备份的配置或索引不是有效 JSON") from exc
        if not isinstance(config_data, dict) or not isinstance(index, dict):
            raise CareerError("备份的配置或索引格式错误")
        careers: dict[str, dict[str, Any]] = {}
        for name, content in files.items():
            if name == "careers/index.json":
                continue
            m = re.fullmatch(r"careers/([a-z0-9_\-]{3,48})\.json", name)
            if not m: continue
            try: c = json.loads(content.decode("utf-8"))
            except Exception as exc: raise CareerError(f"备份中 {name} 不是有效 JSON") from exc
            validate_career(c)
            if c["driver_id"] != m.group(1): raise CareerError(f"备份中 {name} 的 driver_id 不一致")
            careers[m.group(1)] = c
        if len(careers) > 100: raise CareerError("备份中车手档案数量异常")
        ids = [p.get("id") for p in index.get("profiles", []) if isinstance(p, dict)]
        if set(ids) != set(careers.keys()):
            raise CareerError("备份索引与车手档案文件不一致")
        # Write to staging under workspace before swapping careers/assets.
        backup_root = DATA_DIR / f".restore-{uuid.uuid4().hex[:8]}"
        staging_careers = backup_root / "careers"; staging_evidence = backup_root / "evidence"; staging_assets = backup_root / "assets"
        for d in (staging_careers, staging_evidence, staging_assets): d.mkdir(parents=True, exist_ok=True)
        for did, c in careers.items():
            (staging_careers / f"{did}.json").write_text(json.dumps(c, ensure_ascii=False, indent=2), encoding="utf-8")
            (staging_evidence / did).mkdir(parents=True, exist_ok=True)
        (staging_careers / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
        for name, content in files.items():
            if name.startswith("evidence/"):
                parts = name.split("/")
                if len(parts) == 3 and re.fullmatch(r"[a-z0-9_\-]{3,48}", parts[1]) and re.fullmatch(r"[a-f0-9]{24}\.(png|jpg|webp|img)", parts[2]):
                    (staging_evidence / parts[1]).mkdir(parents=True, exist_ok=True)
                    (staging_evidence / parts[1] / parts[2]).write_bytes(content)
                else: raise CareerError("备份中的证据文件名不安全或格式错误")
            elif name.startswith("assets/"):
                rel = name[len("assets/"):]
                if ".." in rel.split("/") or not rel or not re.fullmatch(r"[a-zA-Z0-9_\-./]+", rel):
                    raise CareerError("备份中的素材路径非法")
                target = staging_assets / rel; target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(content)
        # Commit: replace local stores atomically per file, then swap dirs.
        import shutil
        old_careers = self.careers_dir
        # Move old to trash then replace.
        trash = backup_root / "old"
        trash.mkdir(exist_ok=True)
        if old_careers.exists(): shutil.move(str(old_careers), str(trash / "careers"))
        shutil.move(str(staging_careers), str(self.careers_dir))
        if self.evidence_dir.exists(): shutil.move(str(self.evidence_dir), str(trash / "evidence"))
        shutil.move(str(staging_evidence), str(self.evidence_dir))
        if self.assets_dir.exists(): shutil.move(str(self.assets_dir), str(trash / "assets"))
        shutil.move(str(staging_assets), str(self.assets_dir))
        _atomic_json(self.config_path, config_data)
        self.index_path = self.careers_dir / "index.json"
        self._load_index()
        self.notice = None
        shutil.rmtree(backup_root, ignore_errors=True)
        return {"ok": True, "scope": "backup", "restored_config": config_data, "drivers": len(careers), "message": "完整备份已恢复，请重新加载界面"}

    def _import_career(self, files: dict[str, bytes]) -> dict[str, Any]:
        if "career.json" not in files: raise CareerError("生涯导出包缺少 career.json")
        try: c = json.loads(files["career.json"].decode("utf-8"))
        except Exception as exc: raise CareerError("career.json 无法解析") from exc
        validate_career(c)
        # Always create a new driver id to avoid overwriting an existing career.
        new_id = _uid("drv"); old_id = c["driver_id"]
        c["driver_id"] = new_id
        base_name = c["profile"]["display_name"] or "导入车手"
        existing_names = {p["name"] for p in self._index["profiles"]}
        name = base_name + "（导入）" if base_name in existing_names else base_name
        n = 2
        while name in existing_names:
            name = f"{base_name}（导入 {n}）"; n += 1
        c["profile"]["display_name"] = name
        now = _now(); c["created_at"] = now; c["updated_at"] = now; c["revision"] = 1
        folder = self.evidence_dir / new_id; folder.mkdir(parents=True, exist_ok=True)
        for a in c.get("attachments", []):
            nm = f"evidence/{a['stored_name']}"
            if nm in files: (folder / a["stored_name"]).write_bytes(files[nm])
        _atomic_json(self._career_path(new_id), c)
        self._index["profiles"].append({"id": new_id, "name": name, "created_at": now, "updated_at": now})
        self._index["active_id"] = new_id
        self._save_index()
        self.notice = None
        return {"ok": True, "scope": "career", "driver_id": new_id, "message": f"已导入车手生涯：{name}"}

    def _import_season(self, files: dict[str, bytes], raw: bytes) -> dict[str, Any]:
        if "season.json" not in files: raise CareerError("赛季导出包缺少 season.json")
        try: payload = json.loads(files["season.json"].decode("utf-8"))
        except Exception as exc: raise CareerError("season.json 无法解析") from exc
        if not isinstance(payload, dict) or payload.get("kind") != "gridmind.season": raise CareerError("赛季导出内容格式错误")
        did = self._index.get("active_id")
        if not did: raise CareerError("导入单赛季前请先创建或选择一个车手档案")
        c = self._load_career(did)
        s = copy.deepcopy(payload.get("season"))
        # Validate by embedding into a temporary career-shaped object.
        probe = copy.deepcopy(c); s["id"] = _uid("sea")
        for r in s.get("rounds", []): r["id"] = _uid("rnd")
        now = _now(); s["updated_at"] = now
        s["label"] = _text(s.get("label") or f"{s.get('year','')} 赛季（导入）", 80) + "（导入）"
        probe["seasons"].append(s); validate_career(probe)
        atts = []
        folder = self.evidence_dir / did; folder.mkdir(parents=True, exist_ok=True)
        for a in payload.get("attachments", []) or []:
            a = copy.deepcopy(a); a["id"] = _uid("att"); a["season_id"] = s["id"]
            if a.get("round_id"):
                # Round IDs changed; remap by index from original season.
                orig_rounds = [r.get("id") for r in payload.get("season", {}).get("rounds", [])]
                new_rounds = [r["id"] for r in s["rounds"]]
                if a["round_id"] in orig_rounds: a["round_id"] = new_rounds[orig_rounds.index(a["round_id"])]
                else: a["round_id"] = None
            nm = f"evidence/{a.get('stored_name')}"
            if nm in files: (folder / a["stored_name"]).write_bytes(files[nm])
            atts.append(a)
        c["seasons"].append(s); c["attachments"].extend(atts)
        self._save_career(c)
        return {"ok": True, "scope": "season", "driver_id": did, "season_id": s["id"], "message": "单赛季档案已复制导入当前车手"}

    # ------------------------------------------------------------- notice
    def note_race_end(self, session_uid: str, session_type: str, label: str) -> None:
        with self._lock:
            if self.notice and self.notice.get("session_uid") == session_uid:
                return
            if self._notice_session == session_uid:
                return
            self._notice_session = session_uid
            did = self._index.get("active_id")
            drv = next((p["name"] for p in self._index["profiles"] if p["id"] == did), "未选择车手")
            self.notice = {"id": _uid("note"), "session_uid": session_uid, "session_type": session_type, "title": f"{label}已结束", "detail": f"车手：{drv} · 把积分榜 / 研发性能截图收进生涯档案", "created_at": _now()}

    def ack_notice(self) -> None:
        with self._lock:
            self.notice = None


def validate_career(data: Any) -> bool:
    errors: list[str] = []
    if not isinstance(data, dict): raise CareerValidationError("车手档案必须是 JSON 对象")
    if data.get("schema_version") != SCHEMA_VERSION or data.get("kind") != "gridmind.career":
        raise CareerValidationError("车手档案版本或类型不正确")
    did = data.get("driver_id")
    if not isinstance(did, str) or not re.fullmatch(r"[a-z0-9_\-]{3,48}", did): raise CareerValidationError("driver_id 非法")
    prof = data.get("profile")
    if not isinstance(prof, dict) or not isinstance(prof.get("display_name"), str) or not prof["display_name"].strip():
        raise CareerValidationError("profile.display_name 缺失")
    for k in ("team", "car_number", "notes"):
        if k in prof and not isinstance(prof[k], str): raise CareerValidationError(f"profile.{k} 必须为字符串")
    if not isinstance(data.get("seasons"), list): raise CareerValidationError("seasons 必须为数组")
    if len(data["seasons"]) > 80: raise CareerValidationError("赛季数量超过上限 80")
    if not isinstance(data.get("revision"), int) or data["revision"] < 0: raise CareerValidationError("revision 非法")
    if not isinstance(data.get("attachments"), list): raise CareerValidationError("attachments 必须为数组")
    seen_ids: set[str] = set()
    for si, s in enumerate(data["seasons"]):
        if not isinstance(s, dict) or not isinstance(s.get("id"), str) or not s["id"]: raise CareerValidationError(f"seasons[{si}].id 缺失")
        if s["id"] in seen_ids: raise CareerValidationError("赛季 ID 重复")
        seen_ids.add(s["id"])
        for k in ("label", "year", "series", "team", "status", "notes"):
            if not isinstance(s.get(k, ""), str): raise CareerValidationError(f"赛季 {s.get('label','')} 字段 {k} 必须为字符串")
        if not isinstance(s.get("label"), str) or not s["label"].strip(): raise CareerValidationError("赛季 label 不能为空")
        for dt in ("standings", "performance"):
            doc = s.get(dt)
            if doc is not None:
                dd = validate_document(doc, dt, allow_source=True)  # raises detailed errors
        if not isinstance(s.get("rounds"), list): raise CareerValidationError("season.rounds 必须为数组")
        if len(s["rounds"]) > 60: raise CareerValidationError("分站数量超过上限 60")
        for ri, r in enumerate(s["rounds"]):
            if not isinstance(r, dict) or not isinstance(r.get("id"), str) or not r["id"]: raise CareerValidationError(f"rounds[{ri}].id 缺失")
            if r["id"] in seen_ids: raise CareerValidationError("分站 ID 重复")
            seen_ids.add(r["id"])
            for k in ("round", "name", "notes"):
                if not isinstance(r.get(k, ""), str): raise CareerValidationError(f"分站字段 {k} 必须为字符串")
            if r.get("race_result") is not None:
                validate_document(r["race_result"], "race_result", allow_source=True)
    # Attachments metadata (reference integrity)
    season_ids = {s["id"] for s in data["seasons"]}
    round_ids = {r["id"] for s in data["seasons"] for r in s["rounds"]}
    for ai, a in enumerate(data["attachments"]):
        if not isinstance(a, dict) or not isinstance(a.get("id"), str): raise CareerValidationError(f"attachments[{ai}] 非法")
        if a.get("season_id") not in season_ids: raise CareerValidationError("附件引用了不存在的赛季")
        if a.get("doc_type") == "race_result":
            if a.get("round_id") not in round_ids: raise CareerValidationError("附件引用了不存在的分站")
        elif a.get("round_id") is not None:
            raise CareerValidationError("赛季附件 round_id 应为空")
        if not re.fullmatch(r"[a-f0-9]{24}\.(png|jpg|webp|img)", str(a.get("stored_name", ""))): raise CareerValidationError("附件 stored_name 非法")
        if a.get("doc_type") not in DOC_TYPES: raise CareerValidationError("附件 doc_type 非法")
    return True


def secure_filename(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_\-]+", "_", str(name or "")).strip("_")
    return (s or "archive")[:40]
