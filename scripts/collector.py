#!/usr/bin/env python3
"""1-1 前台实时采集模块：scrcpy 全程录屏 + 快速 OCR 初筛 + 首次曝光即时取证。"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from config import (
  KEY_FIVE_PLATFORMS,
  SAFE_LANDING,
  make_evidence_id,
  now_iso,
  parse_feed_text,
  tag_keywords,
)
from device import (
  AndroidDevice,
  annotate_image,
  extract_author_text,
  extract_clean_caption,
  extract_disclosure_value,
  extract_entities,
  extract_profile_cert_and_region,
  find_collapse_point,
  find_expand_point,
  get_ocr_text,
  is_douyin_feed,
  is_douyin_photo_post,
  is_platform_feed,
  stack_images,
  url_from_nodes,
)


def rel_posix(path: Path, parent: Path) -> str:
  """返回相对于 parent 的正斜杠相对路径。"""
  return path.relative_to(parent).as_posix()


def is_similar_signature(a: str, b: str, threshold: float = 0.72) -> bool:
  """判断两条画面指纹是否高度相似（兼容 OCR 单字/符号抖动）。"""
  if not a or not b:
    return False
  clean = lambda s: re.sub(r"[\s@＠|｜•·.,，。!?！？()（）\[\]【】~～\-—_]+", "", s)
  na, nb = clean(a), clean(b)
  if not na or not nb:
    return False
  if na == nb:
    return True
  return difflib.SequenceMatcher(None, na, nb).ratio() >= threshold


class FeedCollector:
  """首页推荐流实时采集器（只采不转写，最大化浏览效率）。"""

  def __init__(self, device: AndroidDevice, args: argparse.Namespace, session_dir: Path, platform: str = "抖音"):
    self.device = device
    self.args = args
    self.platform = platform
    self.session_dir = session_dir
    self.session_id = session_dir.name
    self.tag_words = tag_keywords(args.tag)
    self.frames_dir = session_dir / "frames"
    self.frames_dir.mkdir(parents=True, exist_ok=True)
    self.ads_dir = session_dir / "ads"
    self.ads_dir.mkdir(parents=True, exist_ok=True)
    self.events_path = session_dir / "events.jsonl"

    self.start_wall = now_iso()
    self.end_wall = self.start_wall
    self.start_mono = time.monotonic()
    self.valid_browse_seconds = 0.0
    self.capture_overhead_seconds = 0.0
    self.browsed_count = 0
    self.miss_count = 0
    self.error_count = 0
    self.errors: list[str] = []
    self.records: list[dict[str, Any]] = []
    self.session_segments: list[dict[str, Any]] = []
    self.last_hit_signature: str = ""
    self.recorder: subprocess.Popen | None = None
    self.rec_started_mono = 0.0
    self.current_segment_path = session_dir / "session_full.mp4"

  def log(self, event: str, **details: Any) -> None:
    """追加事件日志并打印摘要。"""
    entry = {"time": now_iso(), "event": event, **details}
    with self.events_path.open("a", encoding="utf-8") as f:
      f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print(event, details, flush=True)

  def start_record(self, segment_idx: int = 1) -> None:
    """启动 scrcpy 实时音视频录屏。"""
    name = "session_full.mp4" if segment_idx == 1 else f"session_full_part{segment_idx}.mp4"
    seg_path = self.session_dir / name
    log_path = self.session_dir / (f"scrcpy.log" if segment_idx == 1 else f"scrcpy_part{segment_idx}.log")
    log_file = log_path.open("w", encoding="utf-8")
    self.recorder = subprocess.Popen(
      [
        "scrcpy",
        "--serial", self.device.serial,
        "--no-window",
        "--no-playback",
        "--require-audio",
        "--record", str(seg_path),
        "--audio-source=output",
        "--no-control",
      ],
      stdout=log_file,
      stderr=subprocess.STDOUT,
    )
    self.current_segment_path = seg_path
    self.rec_started_mono = time.monotonic()
    time.sleep(2.0)
    if self.recorder.poll() is not None:
      raise RuntimeError(f"scrcpy 录屏启动失败，请检查 {log_path.name}")
    self.session_segments.append({
      "file": name,
      "started_at": now_iso(),
      "started_mono": self.rec_started_mono,
    })
    self.log("开始录屏", segment=name)

  def stop_record(self) -> None:
    """优雅停止当前 scrcpy 录屏进程。"""
    if self.recorder and self.recorder.poll() is None:
      self.recorder.send_signal(signal.SIGINT)
      try:
        self.recorder.wait(12)
      except subprocess.TimeoutExpired:
        self.recorder.terminate()
        self.recorder.wait(10)

  def ensure_recording(self) -> None:
    """若录屏进程因 USB 抖动退出，自动保存分段并尝试重连续录。"""
    if self.recorder and self.recorder.poll() is not None:
      self.error_count += 1
      msg = f"录屏进程意外退出(code={self.recorder.returncode})，尝试重连续录"
      self.errors.append(msg)
      self.log("录屏中断重连", reason=msg)
      time.sleep(2.0)
      self.start_record(len(self.session_segments) + 1)

  def sample(self, prefix: str, folder: Path | None = None, fast_ocr: bool = False) -> tuple[Path, dict[str, Any]]:
    """截屏并执行 OCR。"""
    path = (folder or self.frames_dir) / f"{prefix}_{time.monotonic_ns()}.png"
    return path, self.device.snap(path, fast_ocr=fast_ocr)

  @staticmethod
  def parse_progress(data: dict[str, Any]) -> tuple[int, int] | None:
    """解析画面可见的已播放/总时长。"""
    text = get_ocr_text(data)
    matches = re.findall(r"(\d{1,2}):(\d{2})\s*[/／]\s*(\d{1,2}):(\d{2})", text)
    if not matches:
      return None
    m, s, dm, ds = map(int, matches[0])
    total = dm * 60 + ds
    elapsed = m * 60 + s
    return (elapsed, total) if 0 < total <= 1800 and elapsed <= total else None

  def capture_video(self, initial: dict[str, Any], ad_dir: Path, record: dict[str, Any]) -> dict[str, Any]:
    """原地完整播放一轮视频并记录媒体起止时间。"""
    record["media_start"] = max(0.0, record["arrival_mono"] - self.rec_started_mono)
    record["source_segment"] = self.current_segment_path.name
    init_prog = self.parse_progress(initial)
    record["seen_start"] = bool(init_prog and init_prog[0] <= 2)
    record["playback_verified"] = False

    prev = init_prog
    reached_near_end = False
    start = time.monotonic()
    initial_author = extract_author_text(initial)
    observed = initial
    last_dot = initial.get("progress_fraction")
    last_dot_time = time.monotonic()
    dot_steps = 0
    tick = 0
    cutoff = max(self.args.max_video_wait, init_prog[1] + 5) if init_prog else self.args.max_video_wait

    while time.monotonic() - start < cutoff:
      self.ensure_recording()
      time.sleep(1.0)
      tick += 1
      # 每 5 轮才做一次完整 OCR 校验可见时间或自动切换，其余轮次只轻量检测进度白点
      if tick % 5 != 0:
        dot = self.device.snap_progress_only(ad_dir / f"prog_{tick}.png")
        dot_time = time.monotonic()
        if dot is not None and last_dot is not None:
          if 0 < dot - last_dot < 0.35:
            dot_steps += 1
          elif dot_steps >= 2 and last_dot > 0.78 and dot < 0.22:
            loop_fraction = (1 - last_dot) / (1 - last_dot + dot)
            boundary = last_dot_time + (dot_time - last_dot_time) * loop_fraction
            record["media_end"] = min(record.get("loop_clip_end", float("inf")), boundary - self.rec_started_mono + 0.5)
            record["playback_verified"] = bool(record["seen_start"] or (initial.get("progress_fraction") is not None and initial["progress_fraction"] < 0.08))
            record["note"].append("检测进度回绕，起始位置及边界需复核")
            break
        if dot is not None:
          last_dot, last_dot_time = dot, dot_time
        continue

      _, data = self.sample("play", ad_dir, fast_ocr=False)
      observed = data
      current = self.parse_progress(data)
      dot = data.get("progress_fraction")
      dot_time = time.monotonic()

      if dot is not None and last_dot is not None:
        if 0 < dot - last_dot < 0.35:
          dot_steps += 1
        elif dot_steps >= 2 and last_dot > 0.78 and dot < 0.22:
          loop_fraction = (1 - last_dot) / (1 - last_dot + dot)
          boundary = last_dot_time + (dot_time - last_dot_time) * loop_fraction
          record["media_end"] = min(record.get("loop_clip_end", float("inf")), boundary - self.rec_started_mono + 0.5)
          record["playback_verified"] = bool(record["seen_start"] or (initial.get("progress_fraction") is not None and initial["progress_fraction"] < 0.08))
          record["note"].append("检测进度回绕，起始位置及边界需复核")
          break
      if dot is not None:
        last_dot, last_dot_time = dot, dot_time

      now_author = extract_author_text(data)
      if initial_author and now_author and not is_similar_signature(initial_author, now_author, threshold=0.78):
        record["note"].append("视频已自动切换，需按实录核对完整起止")
        record["auto_next"] = True
        break

      if current and prev and current[1] == prev[1]:
        reached_near_end |= current[0] >= current[1] - 1
        if reached_near_end and current[0] < prev[0] and record.get("seen_start"):
          record["playback_verified"] = True
          break
      if current and current[0] <= 2:
        record["seen_start"] = True
      if current:
        prev = current

    elapsed = time.monotonic() - start
    self.valid_browse_seconds += elapsed
    if "media_end" not in record:
      record["media_end"] = min(record.get("loop_clip_end", float("inf")), time.monotonic() - self.rec_started_mono)
    if not record["playback_verified"]:
      record["note"].append("未能自动确认从头到尾完整播放，保留实录待复核")
    return observed

  def capture_profile(
    self,
    data: dict[str, Any],
    ad_dir: Path,
    record: dict[str, Any],
    fallback_data: dict[str, Any] | None = None,
  ) -> None:
    """进入投放账号主页截图并提取认证主体与公开地区（最后一帧未命中时回退初筛帧坐标）。"""
    who = record.get("author_name") or extract_author_text(data) or (extract_author_text(fallback_data) if fallback_data else "")
    norm_who = who.lstrip("@＠").strip()
    for frame in (data, fallback_data):
      if not frame or not norm_who:
        continue
      for box in frame.get("items", []):
        raw_t = box.get("text", "").strip()
        if raw_t.startswith(("@", "＠")) and raw_t.lstrip("@＠").strip().startswith(norm_who):
          self.device.click(box["x"] + box["w"] // 2, box["y"] + box["h"] // 2)
          raw_img, profile = self.sample("profile_original", ad_dir, fast_ocr=False)
          shutil.copyfile(raw_img, ad_dir / "profile_original.png")
          text = get_ocr_text(profile)
          if re.search(r"作品|粉丝|获赞|关注", text) and "推荐\n" not in text:
            marked_path = ad_dir / "profile_annotated.png"
            annotate_image(raw_img, profile, ["认证", "抖音号", "IP属地", "营业执照", who], marked_path)
            record["profile_original"] = rel_posix(ad_dir / "profile_original.png", self.session_dir)
            record["profile_image"] = rel_posix(marked_path, self.session_dir)
            cert, region = extract_profile_cert_and_region(text, who)
            record["author_certification"] = cert
            record["account_profile_ocr"] = text
            record["author_region"] = region
            self.device.back()
          else:
            record["note"].append("账号主页不可访问或认证主体未确认")
            self.device.back()
          return
    # OCR 未找到 @账号名 时，兜底查找右侧头像/主页无障碍节点坐标
    nodes = self.device.get_window_xml()
    for node in nodes:
      desc = node.get("content-desc", "")
      if any(k in desc for k in ("头像", "主页")) and node.get("bounds"):
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node["bounds"])
        if m:
          x1, y1, x2, y2 = map(int, m.groups())
          self.device.click((x1 + x2) // 2, (y1 + y2) // 2)
          raw_img, profile = self.sample("profile_original", ad_dir, fast_ocr=False)
          shutil.copyfile(raw_img, ad_dir / "profile_original.png")
          text = get_ocr_text(profile)
          if re.search(r"作品|粉丝|获赞|关注", text) and "推荐\n" not in text:
            marked_path = ad_dir / "profile_annotated.png"
            annotate_image(raw_img, profile, ["认证", "抖音号", "IP属地", "营业执照"], marked_path)
            record["profile_original"] = rel_posix(ad_dir / "profile_original.png", self.session_dir)
            record["profile_image"] = rel_posix(marked_path, self.session_dir)
            cert, region = extract_profile_cert_and_region(text, who)
            record["author_certification"] = cert
            record["account_profile_ocr"] = text
            record["author_region"] = region
            self.device.back()
            return
          self.device.back()
          break
    record["note"].append("未识别到账号名称入口")

  def capture_landing(self, data: dict[str, Any], ad_dir: Path, record: dict[str, Any]) -> bool:
    """点击公开可访问落地页，逐页分屏截图、生成长图与红框标注。"""
    label = self.device.open_labeled(data, SAFE_LANDING)
    if not label:
      if record["ad_marker"] == "有":
        record["note"].append("未取得可识别的公开落地页入口")
      return False

    lp_dir = ad_dir / "landing_pages"
    lp_dir.mkdir(parents=True, exist_ok=True)
    visited: set[str] = set()
    page_raws: dict[int, list[Path]] = {}
    page_marks: dict[int, list[Path]] = {}
    entities: list[str] = []
    depth = 1

    for step_idx in range(9):
      snap_path, page = self.sample(f"P{depth}_raw_{step_idx + 1}", lp_dir, fast_ocr=False)
      text = get_ocr_text(page)
      fp = hashlib.sha256(text.encode("utf-8")).hexdigest()
      if fp in visited:
        break
      visited.add(fp)
      page_raws.setdefault(depth, []).append(snap_path)

      urls = re.findall(r"https?://[^\s，。]+", text)
      if urls:
        record["visible_urls"].extend(urls)
      found = extract_entities(page)
      if re.search(r"ICP备|版权所有|资金来源|页面底部|服务提供方|贷款由", text):
        entities.extend(found)

      disclosure = extract_disclosure_value(page, ("广告主名称", "广告主"))
      if disclosure and not record.get("advertiser_name"):
        record["advertiser_name"] = disclosure

      if not record["landing_urls"].get(f"P{depth}"):
        actual_url = url_from_nodes(self.device.get_window_xml())
        if actual_url:
          record["landing_urls"][f"P{depth}"] = actual_url

      mark_path = lp_dir / f"P{depth}_mark_{step_idx + 1}.png"
      annotate_image(snap_path, page, found + ["广告主", "资金来源", "服务提供", "ICP备", "风险提示"], mark_path)
      page_marks.setdefault(depth, []).append(mark_path)

      if re.search(r"ICP备|版权所有|资金来源|页面底部", text):
        record["landing_bottom_observed"] = True

      nxt = self.device.open_labeled(page, ("查看资质", "资质信息", "营业执照", "查看协议", "服务协议", "隐私政策"))
      if nxt:
        depth += 1
        continue
      self.device.swipe(page["width"], page["height"])

    all_full: list[Path] = []
    all_marked: list[Path] = []
    for p_idx in sorted(page_raws.keys()):
      p_full = lp_dir / f"P{p_idx}_full.png"
      p_ann = lp_dir / f"P{p_idx}_annotated.png"
      stack_images(page_raws[p_idx], p_full)
      stack_images(page_marks[p_idx], p_ann)
      all_full.append(p_full)
      all_marked.append(p_ann)

    if all_full:
      # 汇总所有落地页长图用于表格内嵌展示
      combined_full = lp_dir / "landing_full.png"
      combined_ann = lp_dir / "landing_annotated.png"
      if len(all_full) == 1:
        shutil.copyfile(all_full[0], combined_full)
        shutil.copyfile(all_marked[0], combined_ann)
      else:
        stack_images(all_full, combined_full)
        stack_images(all_marked, combined_ann)
      record["landing_image"] = rel_posix(combined_full, self.session_dir)
      record["entity_image"] = rel_posix(combined_ann, self.session_dir)
      record["landing_bottom_entities"] = list(dict.fromkeys(entities))
      if not record.get("landing_bottom_observed"):
        record["note"].append("落地页底部未确认，分屏原图已保存")
      record["note"].append("公开页面分屏顺序拼接；如存在表单或更深入口，需复核")

    for _ in range(depth):
      self.device.back()
    return True

  def write_item_metadata(self, ad_dir: Path, record: dict[str, Any]) -> None:
    """持久化单条证据的 metadata.json。"""
    (ad_dir / "metadata.json").write_text(
      json.dumps(record, ensure_ascii=False, indent=2),
      encoding="utf-8",
    )

  def save_manifest(self) -> None:
    """保存会话级 manifest.json。"""
    payload = {
      "schema_version": "2.0",
      "task_id": f"{self.platform}-1-1-{self.args.tag}-{self.session_id}",
      "session_id": self.session_id,
      "platform": self.platform,
      "item_id": "1-1",
      "account_label": self.args.tag,
      "account_alias": self.args.account_label,
      "region_label": self.args.region,
      "device_serial": self.device.serial,
      "session_start": self.start_wall,
      "session_end": self.end_wall,
      "target_seconds": self.args.seconds,
      "valid_browse_seconds": round(self.valid_browse_seconds, 2),
      "capture_overhead_seconds": round(self.capture_overhead_seconds, 2),
      "browsed_count": self.browsed_count,
      "miss_count": self.miss_count,
      "retry_count": self.device.retry_count,
      "error_count": self.error_count,
      "errors": self.errors,
      "session_segments": self.session_segments,
      "records": self.records,
    }
    (self.session_dir / "manifest.json").write_text(
      json.dumps(payload, ensure_ascii=False, indent=2),
      encoding="utf-8",
    )

  def run(self) -> None:
    """执行前台推荐流采集主循环。"""
    self.start_record(1)
    try:
      while self.valid_browse_seconds < self.args.seconds:
        self.ensure_recording()
        arrival = time.monotonic()
        raw_path, fast_data = self.sample("feed", fast_ocr=False)
        fast_text = get_ocr_text(fast_data)

        if re.search(r"网络错误|请检查网络连接|登录后，体验完整功能", fast_text):
          raise RuntimeError("推荐流网络或登录异常")
        if not is_platform_feed(self.platform, fast_text):
          recovered = self.device.ensure_feed(self.frames_dir, max_back=3, platform=self.platform)
          if recovered is None:
            raise RuntimeError("首页推荐流状态无法确认，已停止操作")
          arrival = time.monotonic()
          raw_path, fast_data = self.sample("feed_recovered", fast_ocr=False)
          fast_text = get_ocr_text(fast_data)
          if not is_platform_feed(self.platform, fast_text):
            raise RuntimeError("恢复后推荐流状态仍不稳定")
          self.log("自动退回推荐流")

        self.browsed_count += 1
        is_douyin = self.platform == "抖音"
        photo_post = is_douyin_photo_post(fast_text) if is_douyin else False
        matched = parse_feed_text(fast_text, self.tag_words)
        is_commercial = (matched["ad"] == "有") or bool(matched.get("promotion_entry"))
        if is_douyin and not is_commercial and photo_post:
          self.miss_count += 1
          self.log("跳过图文", browsed=self.browsed_count, snippet=fast_text[:60].replace("\n", " "))
          spent = time.monotonic() - arrival
          dwell_left = min(max(0.0, self.args.dwell - spent), max(0.0, self.args.seconds - self.valid_browse_seconds))
          if dwell_left > 0:
            time.sleep(dwell_left)
          self.valid_browse_seconds += time.monotonic() - arrival
          if self.valid_browse_seconds < self.args.seconds:
            self.device.swipe(fast_data["width"], fast_data["height"])
          continue

        if not matched["hit"]:
          self.miss_count += 1
          self.log("未命中", browsed=self.browsed_count, snippet=fast_text[:80].replace("\n", " "))
          spent = time.monotonic() - arrival
          dwell_left = min(max(0.0, self.args.dwell - spent), max(0.0, self.args.seconds - self.valid_browse_seconds))
          if dwell_left > 0:
            time.sleep(dwell_left)
          self.valid_browse_seconds += time.monotonic() - arrival
          if self.valid_browse_seconds < self.args.seconds:
            self.device.swipe(fast_data["width"], fast_data["height"])
          continue

        # 初筛已使用准确 OCR，直接复用结果，避免二次截屏耗时及视频切走导致的空记录
        data = fast_data
        if not matched["hit"] or not matched["keywords"]:
          continue
        # 命中后、开始录屏前用 Android 无障碍节点树二次核验（仅抖音启用；带广告标识或商业推广组件绝不跳过）
        if is_douyin and not is_commercial and self.device.is_photo_or_text_post_by_xml(fast_data.get("height", 2376)):
          self.miss_count += 1
          self.log("跳过图文(无障碍)", browsed=self.browsed_count, snippet=fast_text[:60].replace("\n", " "))
          spent = time.monotonic() - arrival
          dwell_left = min(max(0.0, self.args.dwell - spent), max(0.0, self.args.seconds - self.valid_browse_seconds))
          if dwell_left > 0:
            time.sleep(dwell_left)
          self.valid_browse_seconds += time.monotonic() - arrival
          if self.valid_browse_seconds < self.args.seconds:
            self.device.swipe(fast_data["width"], fast_data["height"])
          continue
        author = extract_author_text(data)
        clean_caption = extract_clean_caption(data)
        if len(clean_caption) < 6:
          kw_lines = [
            ln.strip()
            for ln in matched["content"].splitlines()
            if any(kw in ln for kw in matched["keywords"])
          ]
          if kw_lines:
            clean_caption = "\n".join(dict.fromkeys(kw_lines))
        sig = f"{author}|{clean_caption[:60]}" if (author or clean_caption) else fast_text[:80]
        if is_similar_signature(sig, self.last_hit_signature):
          self.log("跳过重复画面", browsed=self.browsed_count, snippet=sig[:60].replace("\n", " "))
          resumed = self.device.ensure_feed(self.frames_dir, max_back=4, platform=self.platform)
          target = resumed if resumed is not None else fast_data
          self.device.swipe(target["width"], target["height"])
          self.valid_browse_seconds += time.monotonic() - arrival
          continue
        self.last_hit_signature = sig

        seq = len(self.records) + 1
        date_str = now_iso()[:10]
        session_tag = self.session_id.split("_")[2] if len(self.session_id.split("_")) >= 3 else ""
        evidence_id = make_evidence_id(self.platform, date_str, self.args.tag, seq, session_tag=session_tag)
        ad_dir = self.ads_dir / evidence_id
        ad_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(raw_path, ad_dir / "feed_original.png")
        record: dict[str, Any] = {
          "task_id": f"{self.platform}-1-1-{self.args.tag}-{self.session_id}",
          "evidence_id": evidence_id,
          "item_id": "1-1",
          "platform": self.platform,
          "account_label": self.args.tag,
          "account_alias": self.args.account_label,
          "region_label": self.args.region,
          "session_id": self.session_id,
          "seq": seq,
          "exposure_time": now_iso(),
          "page_position": "首页推荐流",
          "material_type": "图文" if photo_post else "视频",
          "ad_marker": matched["ad"],
          "content_nature": matched["content_nature"],
          "finance_category": matched["category"],
          "matched_keywords": matched["keywords"],
          "content_text": clean_caption or matched["content"],
          "content_ocr_raw": matched["content"],
          "system_hints": matched["system_hints"],
          "author_name": author,
          "author_certification": "",
          "author_region": "",
          "advertiser_name": "",
          "landing_bottom_entities": [],
          "original_post_url": "",
          "landing_urls": {},
          "visible_urls": [],
          "transcript_raw": "",
          "transcript_corrected": "",
          "flags": [],
          "note": [],
          "feed_original": rel_posix(ad_dir / "feed_original.png", self.session_dir),
          "feed_image": rel_posix(ad_dir / "feed_annotated.png", self.session_dir),
          "arrival_mono": arrival,
          "source_id": hashlib.sha256((author + "\n" + matched["content"]).encode("utf-8")).hexdigest()[:20],
          "capture_status": "采集中",
        }
        if any(p in matched["content"] or p in author for p in KEY_FIVE_PLATFORMS):
          record["note"].append("涉及重点五家平台，建议同步归入 1-6 汇总核验")

        annotate_image(
          ad_dir / "feed_original.png",
          data,
          matched["keywords"] + ["广告", "赞助", author],
          ad_dir / "feed_annotated.png",
        )
        self.records.append(record)
        self.write_item_metadata(ad_dir, record)
        self.save_manifest()
        self.log(
          "命中",
          evidence_id=evidence_id,
          ad_marker=record["ad_marker"],
          nature=record["content_nature"],
          keywords=record["matched_keywords"],
        )

        self.valid_browse_seconds += time.monotonic() - arrival

        if not is_douyin:
          # 今日头条、百度、小红书、B站：卡片/笔记流点击命中区域进入详情页停留录屏留证
          record["media_start"] = max(0.0, arrival - self.rec_started_mono)
          record["source_segment"] = self.current_segment_path.name
          clicked_detail = False
          width = int(data.get("width", 1080))
          height = int(data.get("height", 2376))
          for box in data.get("items", []):
            bt = box.get("text", "").strip()
            by = int(box.get("y", 0))
            if (
              height * 0.12 <= by <= height * 0.85
              and any(kw in bt for kw in matched["keywords"])
            ):
              self.device.click(box["x"] + box["w"] // 2, box["y"] + box["h"] // 2, wait=1.5)
              clicked_detail = True
              break
          detail_wait = min(20, max(5, int(self.args.max_video_wait)))
          if clicked_detail:
            det_path, det_data = self.sample("detail_original", ad_dir, fast_ocr=False)
            shutil.copyfile(det_path, ad_dir / "detail_original.png")
            det_text = get_ocr_text(det_data)
            if det_text and len(det_text) > len(record.get("content_text", "")):
              record["note"].append("已进入详情页留证（原始截图 detail_original.png）")
            remain = max(0.0, min(detail_wait, self.args.seconds - self.valid_browse_seconds) - 2.0)
            if remain > 0:
              time.sleep(remain)
            self.valid_browse_seconds += min(detail_wait, max(0.0, self.args.seconds - self.valid_browse_seconds))
          else:
            record["note"].append("未能定位卡片点击坐标，已保留信息流原始截图与实录")
            time.sleep(min(6.0, max(0.0, self.args.seconds - self.valid_browse_seconds)))
            self.valid_browse_seconds += 6.0
          record["media_end"] = time.monotonic() - self.rec_started_mono
          record["playback_verified"] = False
          record["capture_status"] = "已采集待后台处理"
          self.write_item_metadata(ad_dir, record)
          self.save_manifest()
          if self.valid_browse_seconds < self.args.seconds:
            resumed = self.device.ensure_feed(self.frames_dir, max_back=4, platform=self.platform)
            target = resumed if resumed is not None else data
            self.device.swipe(target["width"], target["height"])
          continue

        # 若长文案被折叠为“展开”，主动点开抓取完整标题/文案并另存截图
        expand_pt = find_expand_point(data)
        if expand_pt:
          try:
            self.device.click(expand_pt[0], expand_pt[1], wait=0.6)
            exp_path, exp_data = self.sample("feed_expanded", ad_dir, fast_ocr=False)
            shutil.copyfile(exp_path, ad_dir / "feed_expanded.png")
            exp_text = get_ocr_text(exp_data)
            exp_caption = extract_clean_caption(exp_data)
            if len(exp_caption) > len(record["content_text"]):
              record["content_text"] = exp_caption
              record["caption_expanded"] = True
            if not is_douyin_feed(exp_text):
              # 图文帖子点“展开<”会跳转独立详情页，抓完文案立即退回推荐流
              record["note"].append("文案展开跳入详情页，已自动返回推荐流")
              self.device.back(wait=0.7)
            else:
              collapse_pt = find_collapse_point(exp_data)
              if collapse_pt:
                self.device.click(collapse_pt[0], collapse_pt[1], wait=0.4)
          except Exception:
            record["note"].append("自动展开完整文案失败，保留初始画面文案")

        if record["material_type"] == "图文":
          record["media_start"] = max(0.0, arrival - self.rec_started_mono)
          record["source_segment"] = self.current_segment_path.name
          record["media_end"] = time.monotonic() - self.rec_started_mono
          record["playback_verified"] = False
          record["note"].append("图文已保留实录和可见截图，多图完整性待核验")
          _, latest = self.sample("photo_evidence", ad_dir, fast_ocr=False)
        else:
          latest = self.capture_video(data, ad_dir, record)

        overhead_start = time.monotonic()
        if not record.get("auto_next"):
          # 尝试读取原作品分享链接（不发送给任何人）
          share_url, share_reason = self.device.copy_share_url(latest, ad_dir)
          if share_url:
            record["original_post_url"] = share_url
          elif share_reason:
            record["note"].append(share_reason)

          # 进入账号主页
          try:
            self.capture_profile(latest, ad_dir, record, fallback_data=data)
          except (subprocess.SubprocessError, OSError, ValueError) as exc:
            record["note"].append(f"主页取证失败，原始截图保留待补采：{type(exc).__name__}")
            self.error_count += 1
            self.log("主页取证异常", evidence_id=evidence_id, reason=str(exc))
            self.device.ensure_feed(self.frames_dir, max_back=4)

          # 仅对付费广告或疑似营销推广继续跳转落地页，减少非广告普通内容的冗余截屏
          if record["ad_marker"] == "有" or record["content_nature"] == "疑似营销推广" or any(label in get_ocr_text(latest) for label in SAFE_LANDING):
            _, back_data = self.sample("back_check", ad_dir, fast_ocr=False)
            back_author = extract_author_text(back_data)
            if record["author_name"] and back_author and back_author != record["author_name"]:
              record["note"].append("返回后账号变化，停止本条落地页跳转避免错配")
            else:
              try:
                self.capture_landing(back_data, ad_dir, record)
              except (subprocess.SubprocessError, OSError, ValueError) as exc:
                record["note"].append(f"落地页取证失败，原始截图保留待补采：{type(exc).__name__}")
                self.error_count += 1
                self.log("落地页取证异常", evidence_id=evidence_id, reason=str(exc))
                self.device.ensure_feed(self.frames_dir, max_back=4)
          else:
            record["note"].append("未标广告内容，未确认独立营销落地页（不适用）")

        record["capture_status"] = "已采集待后台处理"
        self.capture_overhead_seconds += time.monotonic() - overhead_start
        self.write_item_metadata(ad_dir, record)
        self.save_manifest()

        if self.valid_browse_seconds < self.args.seconds and not record.get("auto_next"):
          resumed = self.device.ensure_feed(self.frames_dir, max_back=3, platform=self.platform)
          if resumed is None:
            raise RuntimeError("取证后未能回到首页推荐流，已停止采集")
          self.device.swipe(resumed["width"], resumed["height"])
    finally:
      self.end_wall = now_iso()
      self.stop_record()
      self.save_manifest()
