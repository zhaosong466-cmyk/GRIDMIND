"""Merge user's manual transcription JSON from the offline review page.

Usage:
    .venv/Scripts/python.exe tools/gp_style/apply_manual_review.py <导出的 gp_manual_review.json>

Accepted `speaker` values produced by the review page:
  GP / VER / BOTH / BOTH_GP_LAST / OTHER / discard

Only verified non-empty GP speech (GP, or the GP tail of BOTH_GP_LAST) becomes
additional GP style material; other entries are recorded for completeness.
Outputs live in .cache/gp_corpus/refined/ (gitignored).
"""
from __future__ import annotations

import json
import pathlib
import sys


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Merge user's manual transcription JSON from review page.")
    ap.add_argument("json_path", nargs="?", default=None, help="Path to exported gp_manual_review.json")
    ap.add_argument("--corpus-dir", default=".cache/gp_corpus", help="Corpus dir containing refined/ subdirectory")
    args = ap.parse_args(argv)

    root = pathlib.Path(__file__).resolve().parents[2]
    cdir = pathlib.Path(args.corpus_dir)
    if not cdir.is_absolute():
        cdir = root / cdir
    refined = cdir / "refined"
    pending_path = refined / "manual_review_needed.json"
    if not pending_path.exists():
        print(f"未找到 {pending_path}，请先运行 refine_corpus.py")
        return 2
    src = pathlib.Path(args.json_path) if args.json_path else (refined / "manual_review_done.json")
    if not src.exists():
        print(f"找不到文件：{src}")
        return 2

    rows = json.loads(src.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        print("JSON 顶层必须是数组")
        return 2
    by_rid = {r["rid"]: r for r in json.loads(pending_path.read_text(encoding="utf-8"))}

    added_gp: list[dict] = []
    stats = {"processed": 0, "gp_added": 0, "discard": 0, "other": 0, "unfilled": 0}
    for item in rows:
        rid = str(item.get("rid") or "")
        spk = str(item.get("speaker") or "").strip()
        text = " ".join(str(item.get("text") or "").split()).strip()
        orig = by_rid.get(rid)
        if orig is None:
            continue
        stats["processed"] += 1
        if not spk or (spk != "discard" and not text):
            stats["unfilled"] += 1
            continue
        if spk == "discard":
            stats["discard"] += 1
            continue
        if spk == "VER" or spk == "OTHER":
            stats["other"] += 1
            continue
        clean_text = text
        if spk == "BOTH_GP_LAST" and "\n" in text:
            clean_text = text.splitlines()[-1].strip()
        rec = dict(orig)
        rec["text"] = clean_text
        rec["quality"] = "manual_verified"
        rec["reviewed_speaker"] = spk
        rec["mode"] = "manual_reviewed"
        added_gp.append(rec)
        stats["gp_added"] += 1

    out_p = refined / "manual_gp_additions.json"
    out_p.write_text(json.dumps(added_gp, ensure_ascii=False, indent=2), encoding="utf-8")
    (refined / "manual_review_done.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"合并完成：{stats}")
    print(f"已写入：{out_p}（共 {len(added_gp)} 条经人工核实的 GP 语音文本，可用于后续风格再蒸馏）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
