#!/usr/bin/env python3
"""1-1 跨平台/跨会话工作簿合并、历史会话只读导入与自动化验收模块。"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any

import openpyxl
import xlsxwriter
from PIL import Image

from config import (
  ALL_28_HEADERS,
  BASE_22_HEADERS,
  PLATFORMS_PART1,
  TEMPLATE_1_1,
  make_evidence_id,
)
from device import clean_caption_from_raw_text
from processor import compute_session_metrics, evaluate_flags


def _link_or_copy(src: Path, dst: Path) -> None:
  """只读复制文件；大文件优先使用硬链接，绝不修改源文件。"""
  dst.parent.mkdir(parents=True, exist_ok=True)
  if dst.exists():
    return
  try:
    os.link(src, dst)
  except OSError:
    shutil.copy2(src, dst)


def _normalize_legacy_record(raw: dict[str, Any], manifest: dict[str, Any], platform: str, session_id: str, session_dir: Path) -> tuple[dict[str, Any], Path]:
  """将旧版 monitor.py 的 record 转换为新版 2.0 结构，并映射证据目录。"""
  date_str = str(raw.get("capture_time") or manifest.get("start") or "2026-12-28")[:10]
  tag = str(manifest.get("tag") or "K1")
  seq = int(raw.get("seq") or 1)
  ev_id = raw.get("evidence_id") or make_evidence_id(platform, date_str, tag, seq)

  old_ad_dir = session_dir / "ads" / f"{seq:03d}"
  def _map_rel(rel_path: str | None) -> str:
    if not rel_path:
      return ""
    p = Path(rel_path)
    if p.parts[:2] == ("ads", f"{seq:03d}"):
      return (Path("ads") / ev_id / Path(*p.parts[2:])).as_posix()
    return p.as_posix()

  bottom = raw.get("bottom_entity") or ""
  bottom_list = [x.strip() for x in bottom.split("；") if x.strip()] if isinstance(bottom, str) else list(bottom)

  landing_url = raw.get("landing_url") or ""
  landing_urls = {"P1": landing_url} if landing_url else {}
  if isinstance(raw.get("landing_urls"), dict):
    landing_urls = raw["landing_urls"]

  notes = list(raw.get("note", []))
  content_text = raw.get("content") or raw.get("content_text") or ""
  ad_marker = raw.get("ad") or raw.get("ad_marker") or "未知"
  nature = raw.get("content_nature") or ""
  if not nature:
    if ad_marker == "有":
      nature = "付费广告"
    elif any("私信" in n or "推广" in n for n in notes):
      nature = "疑似营销推广"
    elif any("新闻" in n or "科普" in n for n in notes):
      nature = "新闻/科普/反诈内容"
    else:
      nature = "未标广告命中内容"

  normalized: dict[str, Any] = {
    "task_id": f"{platform}-1-1-{tag}-{session_id}",
    "evidence_id": ev_id,
    "item_id": "1-1",
    "platform": platform,
    "account_label": tag,
    "account_alias": manifest.get("monitor_account", ""),
    "region_label": manifest.get("monitor_region", ""),
    "session_id": session_id,
    "seq": seq,
    "exposure_time": raw.get("capture_time") or manifest.get("start", ""),
    "page_position": raw.get("page_position") or "首页推荐流",
    "material_type": raw.get("material_type") or "视频",
    "ad_marker": ad_marker,
    "content_nature": nature,
    "finance_category": raw.get("category") or raw.get("finance_category") or "",
    "matched_keywords": raw.get("keywords") or raw.get("matched_keywords") or [],
    "content_text": content_text,
    "transcript_raw": raw.get("speech") or raw.get("transcript_raw") or "",
    "transcript_corrected": raw.get("speech") or raw.get("transcript_corrected") or "",
    "author_name": raw.get("account") or raw.get("author_name") or "",
    "author_certification": raw.get("account_entity") or raw.get("author_certification") or "",
    "author_region": raw.get("region") or raw.get("author_region") or "",
    "advertiser_name": raw.get("advertiser") or raw.get("advertiser_name") or "",
    "landing_bottom_entities": bottom_list,
    "original_post_url": raw.get("source_url") or raw.get("original_post_url") or "",
    "landing_urls": landing_urls,
    "visible_urls": raw.get("visible_urls", []),
    "flags": list(raw.get("flags", [])),
    "note": notes,
    "video_path": _map_rel(raw.get("video") or raw.get("video_path")),
    "feed_image": _map_rel(raw.get("feed_image")),
    "landing_image": _map_rel(raw.get("landing_image")),
    "entity_image": _map_rel(raw.get("entity_image")),
    "profile_image": _map_rel(raw.get("profile_image")),
    "playback_verified": bool(raw.get("playback_verified")),
    "has_audio": True if (raw.get("video") or raw.get("video_path")) else False,
    "exposure_count_in_day": raw.get("exposure_count") or raw.get("exposure_count_in_day") or "",
    "source_id": raw.get("source_id", ""),
    "capture_status": "历史导入待复核",
  }
  return normalized, old_ad_dir


def import_legacy_session(legacy_dir: Path, item_dir: Path, platform: str = "抖音") -> Path:
  """只读导入旧版单平台会话到新版目录结构，绝不改动原目录。"""
  legacy_manifest_path = legacy_dir / "manifest.json"
  if not legacy_manifest_path.is_file():
    raise FileNotFoundError(f"旧目录缺少 manifest.json：{legacy_dir}")

  raw_manifest = json.loads(legacy_manifest_path.read_text(encoding="utf-8"))
  start_str = str(raw_manifest.get("start") or "2026-12-28T00:00:00")
  date_part = start_str[:10]
  time_part = start_str[11:19].replace(":", "")
  tag = str(raw_manifest.get("tag") or "K1")
  session_id = f"会话_{date_part}_{time_part}_{tag}"
  dst_session = item_dir / platform / session_id
  dst_session.mkdir(parents=True, exist_ok=True)

  # 复制/硬链接会话级文件
  for fname in ("session_full.mp4", "events.jsonl", "scrcpy.log"):
    src_f = legacy_dir / fname
    if src_f.is_file():
      _link_or_copy(src_f, dst_session / fname)

  records: list[dict[str, Any]] = []
  loan_counts: dict[str, int] = {}
  for raw_rec in raw_manifest.get("records", []):
    norm, old_ad_dir = _normalize_legacy_record(raw_rec, raw_manifest, platform, session_id, legacy_dir)
    dst_ad_dir = dst_session / "ads" / norm["evidence_id"]
    if old_ad_dir.is_dir():
      for item in old_ad_dir.rglob("*"):
        if item.is_file() and item.name != ".DS_Store":
          rel = item.relative_to(old_ad_dir)
          _link_or_copy(item, dst_ad_dir / rel)
    norm["flags"] = evaluate_flags(norm, loan_counts)
    dst_ad_dir.mkdir(parents=True, exist_ok=True)
    if norm.get("transcript_corrected") and not (dst_ad_dir / "transcript.txt").is_file():
      (dst_ad_dir / "transcript.txt").write_text(norm["transcript_corrected"], encoding="utf-8")
    (dst_ad_dir / "metadata.json").write_text(json.dumps(norm, ensure_ascii=False, indent=2), encoding="utf-8")
    records.append(norm)

  new_manifest: dict[str, Any] = {
    "schema_version": "2.0",
    "task_id": f"{platform}-1-1-{tag}-{session_id}",
    "session_id": session_id,
    "platform": platform,
    "item_id": "1-1",
    "account_label": tag,
    "account_alias": raw_manifest.get("monitor_account", ""),
    "region_label": raw_manifest.get("monitor_region", ""),
    "device_serial": "vivo-X50(历史导入)",
    "session_start": raw_manifest.get("start", ""),
    "session_end": raw_manifest.get("end", ""),
    "target_seconds": raw_manifest.get("target_seconds", 300),
    "valid_browse_seconds": raw_manifest.get("valid_seconds", 0.0),
    "capture_overhead_seconds": 0.0,
    "browsed_count": raw_manifest.get("browsed_count", len(records)),
    "miss_count": raw_manifest.get("miss_count", 0),
    "retry_count": 0,
    "error_count": 0,
    "errors": [],
    "session_duration": raw_manifest.get("session_duration", ""),
    "session_audio": raw_manifest.get("session_audio", ""),
    "session_issue": raw_manifest.get("session_issue", ""),
    "records": records,
  }
  new_manifest["metrics"] = compute_session_metrics(new_manifest)
  (dst_session / "manifest.json").write_text(json.dumps(new_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
  return dst_session


def _load_all_sessions(item_dir: Path) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
  """扫描 1-1 目录下所有平台会话，按 (session_id, evidence_id) 去重并计算跨会话当日推送次数。"""
  sessions_by_platform: dict[str, list[dict[str, Any]]] = {p: [] for p in PLATFORMS_PART1}
  all_records: list[dict[str, Any]] = []
  seen_keys: set[tuple[str, str]] = set()
  used_display_ids: set[str] = set()

  for platform in PLATFORMS_PART1:
    p_dir = item_dir / platform
    p_dir.mkdir(parents=True, exist_ok=True)
    for manifest_path in sorted(p_dir.glob("会话_*/manifest.json")):
      session_dir = manifest_path.parent
      m = json.loads(manifest_path.read_text(encoding="utf-8"))
      session_id = str(m.get("session_id") or session_dir.name)
      m["_session_dir"] = str(session_dir)
      m["_rel_session_dir"] = session_dir.relative_to(item_dir).as_posix()
      sessions_by_platform[platform].append(m)

      session_parts = session_id.split("_")
      session_time_tag = session_parts[2] if len(session_parts) >= 3 else ""

      for rec in m.get("records", []):
        ev_id = str(rec.get("evidence_id") or "")
        if not ev_id:
          continue
        dedup_key = (session_id, ev_id)
        if dedup_key in seen_keys:
          continue
        seen_keys.add(dedup_key)

        # 兼容历史同日多会话旧编号冲突：若与其他会话重号则追加会话时分秒后缀
        display_ev_id = ev_id
        if display_ev_id in used_display_ids and session_time_tag:
          display_ev_id = f"{ev_id}-{session_time_tag}"
        used_display_ids.add(display_ev_id)

        item_rec = dict(rec)
        item_rec["evidence_id"] = display_ev_id
        item_rec["_platform"] = platform
        item_rec["_session_dir"] = session_dir
        item_rec["_rel_session_dir"] = m["_rel_session_dir"]
        item_rec["_slot"] = f"{str(m.get('session_start', ''))[11:16]}-{str(m.get('session_end', ''))[11:16]}"
        all_records.append(item_rec)

  # 跨会话累计同一平台+账号标签+日期的借贷/信用卡推送次数
  day_loan_counter: dict[tuple[str, str, str], int] = {}
  for rec in all_records:
    ad_m = rec.get("ad_marker", "")
    nature = rec.get("content_nature", "")
    cat = rec.get("finance_category", "")
    if (ad_m == "有" or nature == "疑似营销推广") and ("借贷" in cat or "信用卡" in cat):
      date_str = str(rec.get("exposure_time", ""))[:10]
      key = (rec["_platform"], str(rec.get("account_alias") or rec.get("account_label", "")), date_str)
      day_loan_counter[key] = day_loan_counter.get(key, 0) + 1
      rec["exposure_count_in_day"] = day_loan_counter[key]

  return sessions_by_platform, all_records


def _write_detail_sheet(ws: Any, records: list[dict[str, Any]], item_dir: Path, fmts: dict[str, Any]) -> None:
  """写入一个明细 Sheet（监测汇总或单个平台），固定 28 列。"""
  widths = [
    7, 13, 16, 12, 14, 22, 42, 56,
    22, 26, 26, 28, 16, 16, 18, 32,
    28, 22, 36, 44, 44, 52,
    12, 14, 20, 16, 30, 22,
  ]
  ws.set_row(0, 42)
  ws.freeze_panes(1, 4)
  for col, (header, width) in enumerate(zip(ALL_28_HEADERS, widths)):
    ws.write(0, col, header, fmts["hdr"])
    ws.set_column(col, col, width)

  for row_idx, rec in enumerate(records, start=1):
    session_dir: Path = rec["_session_dir"]
    rel_sess: str = rec["_rel_session_dir"]
    exposure_time = str(rec.get("exposure_time", ""))
    date_val = exposure_time[:10]
    time_val = exposure_time[11:19]
    keywords = "、".join(rec.get("matched_keywords", [])) if isinstance(rec.get("matched_keywords"), list) else str(rec.get("matched_keywords", ""))
    bottom_ents = "；".join(rec.get("landing_bottom_entities", [])) if isinstance(rec.get("landing_bottom_entities"), list) else str(rec.get("landing_bottom_entities", ""))
    flags_str = "；".join(rec.get("flags", [])) if isinstance(rec.get("flags"), list) else str(rec.get("flags", ""))
    note_str = "；".join(rec.get("note", [])) if isinstance(rec.get("note"), list) else str(rec.get("note", ""))

    landing_urls = rec.get("landing_urls", {})
    primary_lp_url = ""
    if isinstance(landing_urls, dict) and landing_urls:
      primary_lp_url = next(iter(landing_urls.values()))
    elif isinstance(landing_urls, str):
      primary_lp_url = landing_urls

    def _rel_from_item(sub: str) -> str:
      if not sub:
        return ""
      target = session_dir / sub
      return target.relative_to(item_dir).as_posix() if target.is_file() else ""

    rel_video = _rel_from_item(rec.get("video_path", ""))
    rel_feed_img = _rel_from_item(rec.get("feed_image", ""))
    rel_lp_img = _rel_from_item(rec.get("landing_image", ""))
    rel_ent_img = _rel_from_item(rec.get("entity_image", ""))

    raw_caption = str(rec.get("content_text", ""))
    # 兼容旧版整屏 OCR 记录，导出时自动剔除导航栏/状态栏杂讯
    if any(noise in raw_caption for noise in ("直播 团购", "关注朋友", "xENO", "首页\n商城")):
      display_caption = clean_caption_from_raw_text(raw_caption, rec.get("author_name", "")) or raw_caption
    elif "\n" in raw_caption and re.search(r"^\d{1,2}:\d{2}$", raw_caption, re.M):
      display_caption = clean_caption_from_raw_text(raw_caption, rec.get("author_name", "")) or raw_caption
    else:
      display_caption = raw_caption

    vals = [
      row_idx,
      date_val,
      rec["_slot"],
      time_val,
      rec.get("finance_category", ""),
      keywords,
      display_caption,
      rec.get("transcript_corrected", rec.get("transcript_raw", "")) or "未取得可信话术，待回听核验",
      rec.get("author_name", ""),
      rec.get("author_certification", ""),
      rec.get("advertiser_name", ""),
      bottom_ents,
      rec.get("author_region", ""),
      rec.get("ad_marker", "未知"),
      rec.get("exposure_count_in_day", ""),
      flags_str,
      primary_lp_url,
      rel_video,
      rel_feed_img,
      rel_lp_img,
      rel_ent_img,
      note_str,
      rec["_platform"],
      rec.get("account_label", ""),
      rec.get("region_label", ""),
      rec.get("page_position", "首页推荐流"),
      rec.get("original_post_url", ""),
      rec.get("evidence_id", ""),
    ]

    ws.set_row(row_idx, 240 if any((rel_feed_img, rel_lp_img, rel_ent_img)) else 120)
    for col_idx, val in enumerate(vals):
      cell_fmt = fmts["risk"] if col_idx == 15 and val else fmts["body"]
      ws.write(row_idx, col_idx, val, cell_fmt)

    # 超链接统一使用相对路径（外部 HTTP 链接保持原样）
    if primary_lp_url.startswith(("http://", "https://")):
      ws.write_url(row_idx, 16, primary_lp_url, fmts["link"], primary_lp_url)
    if rel_video:
      ws.write_url(row_idx, 17, "external:" + rel_video, fmts["link"], "打开独立视频")
    if rec.get("original_post_url", "").startswith(("http://", "https://")):
      ws.write_url(row_idx, 26, rec["original_post_url"], fmts["link"], rec["original_post_url"])

    # 内嵌标注图与落地页长图
    for col_idx, rel_img in ((18, rel_feed_img), (19, rel_lp_img), (20, rel_ent_img)):
      if rel_img:
        abs_img = item_dir / rel_img
        ws.embed_image(
          row_idx,
          col_idx,
          str(abs_img),
          {"url": "external:" + rel_img, "description": rel_img, "cell_format": fmts["body"]},
        )

  ws.autofilter(0, 0, max(1, len(records)), len(ALL_28_HEADERS) - 1)


def resolve_item_xlsx_path(item_dir: Path) -> Path:
  """按交付目录中的日期生成主工作簿路径（1-1 信息流广告_YYYY-MM-DD.xlsx）。"""
  m = re.search(r"(\d{4}-\d{2}-\d{2})", str(item_dir))
  date_str = m.group(1) if m else dt.date.today().isoformat()
  return item_dir / f"1-1 信息流广告_{date_str}.xlsx"


def merge_item_1_1(item_dir: Path) -> Path:
  """合并五个平台的 1-1 会话数据，生成按日期命名的 `1-1 信息流广告_YYYY-MM-DD.xlsx`。"""
  item_dir.mkdir(parents=True, exist_ok=True)
  sessions_by_platform, all_records = _load_all_sessions(item_dir)
  xlsx_path = resolve_item_xlsx_path(item_dir)

  wb = xlsxwriter.Workbook(xlsx_path, {"strings_to_urls": False, "strings_to_formulas": False})
  fmts = {
    "hdr": wb.add_format({"bold": True, "font_color": "white", "bg_color": "#1F4E79", "text_wrap": True, "valign": "vcenter", "align": "center", "border": 1}),
    "subhdr": wb.add_format({"bold": True, "bg_color": "#D9E1F2", "border": 1, "valign": "vcenter"}),
    "body": wb.add_format({"text_wrap": True, "valign": "top", "border": 1, "font_size": 10}),
    "link": wb.add_format({"font_color": "#0563C1", "underline": 1, "valign": "top", "text_wrap": True, "border": 1}),
    "risk": wb.add_format({"bg_color": "#FCE8E6", "font_color": "#9C2525", "text_wrap": True, "valign": "top", "border": 1}),
  }

  # 1. 监测汇总
  ws_all = wb.add_worksheet("监测汇总")
  _write_detail_sheet(ws_all, all_records, item_dir, fmts)

  # 2. 五个平台独立 Sheet
  for platform in PLATFORMS_PART1:
    ws_p = wb.add_worksheet(platform)
    p_records = [r for r in all_records if r["_platform"] == platform]
    _write_detail_sheet(ws_p, p_records, item_dir, fmts)

  # 3. 监测说明
  ws_note = wb.add_worksheet("监测说明")
  ws_note.set_column(0, 0, 22)
  ws_note.set_column(1, 1, 16)
  ws_note.set_column(2, 2, 24)
  ws_note.set_column(3, 3, 24)
  ws_note.set_column(4, 4, 18)
  ws_note.set_column(5, 5, 16)
  ws_note.set_column(6, 6, 46)

  ws_note.merge_range(0, 0, 0, 6, "1-1 信息流广告监测说明（跨平台合并版）", fmts["hdr"])
  ws_note.set_row(0, 32)

  # 各平台执行状态表
  status_headers = ["平台", "执行状态", "会话数", "有效浏览时长(秒)", "命中记录数", "明确广告数", "说明/全程录像"]
  ws_note.write_row(2, 0, status_headers, fmts["subhdr"])
  r_pos = 3
  for platform in PLATFORMS_PART1:
    p_sessions = sessions_by_platform[platform]
    p_records = [r for r in all_records if r["_platform"] == platform]
    if not p_sessions:
      ws_note.write_row(r_pos, 0, [platform, "未执行", 0, 0, "", "", "待后续单平台任务执行"], fmts["body"])
    else:
      total_sec = round(sum(float(s.get("valid_browse_seconds", 0.0)) for s in p_sessions), 2)
      paid_cnt = sum(1 for r in p_records if r.get("ad_marker") == "有")
      ws_note.write_row(
        r_pos, 0,
        [platform, "已执行", len(p_sessions), total_sec, len(p_records), paid_cnt, f"共 {len(p_sessions)} 个会话"],
        fmts["body"],
      )
    r_pos += 1

  # 收录规则说明
  r_pos += 1
  ws_note.merge_range(r_pos, 0, r_pos, 6, "收录与标注规则说明", fmts["subhdr"])
  r_pos += 1
  rules_text = [
    "1. 收录规则：推荐流中带广告标识的金融广告，或文案/OCR命中关键词的内容，无论是否有“广告”字样全部收录。",
    "2. 标识与性质区分：“广告标识”按画面实际记录有/无/未知；普通反诈、科普、新闻等在备注中与付费广告、疑似营销推广明确区分。",
    "3. 三主体分离：账号认证主体、广告主名称、落地页底部主体各自独立取证，严禁互相补写。",
    "4. 路径与迁移：所有视频、截图与全程录像均采用相对于本工作簿所在目录的正斜杠相对路径。",
  ]
  for line in rules_text:
    ws_note.merge_range(r_pos, 0, r_pos, 6, line, fmts["body"])
    r_pos += 1

  # 会话明细与全程录像链接
  r_pos += 1
  ws_note.merge_range(r_pos, 0, r_pos, 6, "会话执行档案与全程录像索引", fmts["subhdr"])
  r_pos += 1
  ws_note.write_row(r_pos, 0, ["平台", "账号标签", "开始时间", "结束时间", "有效时长(秒)", "命中数", "全程录像"], fmts["subhdr"])
  r_pos += 1
  for platform in PLATFORMS_PART1:
    for s in sessions_by_platform[platform]:
      ws_note.write(r_pos, 0, platform, fmts["body"])
      ws_note.write(r_pos, 1, s.get("account_label", ""), fmts["body"])
      ws_note.write(r_pos, 2, s.get("session_start", ""), fmts["body"])
      ws_note.write(r_pos, 3, s.get("session_end", ""), fmts["body"])
      ws_note.write(r_pos, 4, s.get("valid_browse_seconds", 0), fmts["body"])
      ws_note.write(r_pos, 5, len(s.get("records", [])), fmts["body"])
      full_vid = Path(s["_session_dir"]) / "session_full.mp4"
      if full_vid.is_file():
        rel_full = full_vid.relative_to(item_dir).as_posix()
        ws_note.write_url(r_pos, 6, "external:" + rel_full, fmts["link"], rel_full)
      else:
        ws_note.write(r_pos, 6, s.get("session_issue") or "无全程录像", fmts["body"])
      r_pos += 1

  # 证据索引
  r_pos += 1
  ws_note.merge_range(r_pos, 0, r_pos, 6, "单条证据回溯索引（账号主页/原作品/落地页）", fmts["subhdr"])
  r_pos += 1
  ws_note.write_row(r_pos, 0, ["证据编号", "平台", "投放账号", "内容性质", "原作品链接", "账号主页证据", "备注/异常"], fmts["subhdr"])
  r_pos += 1
  for rec in all_records:
    ws_note.write(r_pos, 0, rec.get("evidence_id", ""), fmts["body"])
    ws_note.write(r_pos, 1, rec["_platform"], fmts["body"])
    ws_note.write(r_pos, 2, rec.get("author_name", ""), fmts["body"])
    ws_note.write(r_pos, 3, rec.get("content_nature", ""), fmts["body"])
    orig_url = rec.get("original_post_url", "")
    if orig_url.startswith(("http://", "https://")):
      ws_note.write_url(r_pos, 4, orig_url, fmts["link"], orig_url)
    else:
      ws_note.write(r_pos, 4, "未取得", fmts["body"])
    prof_sub = rec.get("profile_image", "")
    prof_abs = rec["_session_dir"] / prof_sub if prof_sub else None
    if prof_abs and prof_abs.is_file():
      rel_prof = prof_abs.relative_to(item_dir).as_posix()
      ws_note.write_url(r_pos, 5, "external:" + rel_prof, fmts["link"], "账号主页标注")
    else:
      ws_note.write(r_pos, 5, "未获取", fmts["body"])
    ws_note.write(r_pos, 6, "；".join(rec.get("note", [])), fmts["body"])
    r_pos += 1

  wb.close()
  _normalize_xlsx_rels(xlsx_path)
  return xlsx_path


def _normalize_xlsx_rels(xlsx_path: Path) -> None:
  """规范化 xlsx 内部超链接关系，确保本地相对路径统一使用正斜杠。"""
  import xml.etree.ElementTree as ET

  tmp_path = xlsx_path.with_suffix(".tmp.xlsx")
  with zipfile.ZipFile(xlsx_path, "r") as zin, zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zout:
    for info in zin.infolist():
      data = zin.read(info.filename)
      if info.filename.startswith("xl/worksheets/_rels/") and info.filename.endswith(".rels"):
        text = data.decode("utf-8")
        if "\\" in text:
          root = ET.fromstring(text)
          ns = "http://schemas.openxmlformats.org/package/2006/relationships"
          ET.register_namespace("", ns)
          for elem in root.iter(f"{{{ns}}}Relationship"):
            target = elem.attrib.get("Target", "")
            if target and not target.startswith(("http://", "https://")) and "\\" in target:
              elem.attrib["Target"] = target.replace("\\", "/")
          data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
      zout.writestr(info, data)
  tmp_path.replace(xlsx_path)


def verify_deliverable(item_dir: Path) -> dict[str, Any]:
  """自动化验收检查生成的 `1-1 信息流广告_YYYY-MM-DD.xlsx`。"""
  xlsx_path = resolve_item_xlsx_path(item_dir)
  if not xlsx_path.is_file():
    return {"passed": False, "errors": [f"缺少工作簿：{xlsx_path}"]}

  errors: list[str] = []
  wb = openpyxl.load_workbook(xlsx_path, data_only=False)

  # 1. 检查 7 个 Sheet 名称与顺序
  expected_sheets = ["监测汇总"] + PLATFORMS_PART1 + ["监测说明"]
  if wb.sheetnames != expected_sheets:
    errors.append(f"Sheet 结构不符：实际={wb.sheetnames}，预期={expected_sheets}")

  # 2. 检查前 22 列与参考模板 100% 一致
  ref_headers = BASE_22_HEADERS
  if TEMPLATE_1_1.is_file():
    ref_wb = openpyxl.load_workbook(TEMPLATE_1_1, read_only=True)
    ref_ws = ref_wb.worksheets[0]
    ref_headers = [next(ref_ws.iter_rows(min_row=1, max_row=1, values_only=True))[i] for i in range(22)]
    ref_wb.close()

  ws_all = wb["监测汇总"]
  actual_22 = [ws_all.cell(1, c).value for c in range(1, 23)]
  if actual_22 != ref_headers:
    errors.append(f"前 22 列表头不一致：实际={actual_22}，模板={ref_headers}")

  for sheet in ["监测汇总"] + PLATFORMS_PART1:
    headers = [wb[sheet].cell(1, c).value for c in range(1, 29)]
    if headers != ALL_28_HEADERS:
      errors.append(f"{sheet} 的28列表头不一致")

  # 3. 检查汇总行数 == 五个平台 Sheet 行数之和，且 evidence_id 无重复
  sum_rows = max(0, ws_all.max_row - 1)
  if sum_rows == 1 and ws_all.cell(2, 1).value is None:
    sum_rows = 0
  platform_rows = 0
  for p in PLATFORMS_PART1:
    ws_p = wb[p]
    r_cnt = max(0, ws_p.max_row - 1)
    if r_cnt == 1 and ws_p.cell(2, 1).value is None:
      r_cnt = 0
    platform_rows += r_cnt
  if sum_rows != platform_rows:
    errors.append(f"监测汇总行数({sum_rows}) != 各平台行数之和({platform_rows})")

  ev_ids: list[str] = []
  for r in range(2, ws_all.max_row + 1):
    ev = ws_all.cell(r, 28).value
    if ev:
      ev_ids.append(str(ev))
  if len(ev_ids) != len(set(ev_ids)):
    errors.append("监测汇总存在重复的证据编号")

  # 4. 检查所有本地超链接均为相对路径且目标文件存在
  checked_links = 0
  for sname in wb.sheetnames:
    ws = wb[sname]
    for row in ws.iter_rows():
      for cell in row:
        if cell.hyperlink and cell.hyperlink.target:
          target = cell.hyperlink.target
          if target.startswith(("http://", "https://")):
            continue
          if target.startswith("file://") or target.startswith("/"):
            errors.append(f"{sname}!{cell.coordinate} 使用了绝对路径链接：{target}")
            continue
          clean = target[len("external:"):] if target.startswith("external:") else target
          checked_links += 1
          if not (item_dir / clean).is_file():
            errors.append(f"{sname}!{cell.coordinate} 相对链接目标不存在：{clean}")

  # 5. 检查 xlsx 内嵌图片文件（兼容新式 embed_image 的 xl/media/）
  with zipfile.ZipFile(xlsx_path, "r") as zf:
    media_files = [n for n in zf.namelist() if n.startswith("xl/media/")]

  wb.close()
  return {
    "passed": len(errors) == 0,
    "xlsx_path": str(xlsx_path),
    "summary_rows": sum_rows,
    "platform_rows_sum": platform_rows,
    "checked_relative_links": checked_links,
    "embedded_media_count": len(media_files),
    "errors": errors,
  }
