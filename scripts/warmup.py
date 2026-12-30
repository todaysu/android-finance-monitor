#!/usr/bin/env python3
"""五平台测试账号正向养号脚本：遍历标签全部关键词搜索浏览并独立归档，不混入 1-1 报表。"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

from config import PACKAGE_BY_PLATFORM, PROJECT_ROOT, now_iso, tag_keywords
from device import AndroidDevice, get_ocr_text

SEARCH_URI_BY_PLATFORM = {
  "抖音": "snssdk1128://search?keyword={q}",
  "今日头条": "snssdk143://search?keyword={q}",
  "百度": "https://m.baidu.com/s?word={q}",
  "小红书": "xhsdiscover://search/result?keyword={q}",
  "B站": "bilibili://search?keyword={q}",
}


def search_keyword(device: AndroidDevice, platform: str, keyword: str) -> None:
  """通过对应平台 Deep Link 打开指定关键词搜索结果页。"""
  uri = SEARCH_URI_BY_PLATFORM[platform].format(q=quote(keyword))
  device.adb(
    "shell", "am", "start",
    "-a", "android.intent.action.VIEW",
    "-d", uri,
    PACKAGE_BY_PLATFORM[platform],
  )


def run_warmup(args: argparse.Namespace) -> Path:
  """执行全量关键词正向养号并保存独立 JSON 档案。"""
  platform = args.platform
  package = PACKAGE_BY_PLATFORM[platform]
  keywords = tag_keywords(args.tag)
  if args.limit and args.limit > 0:
    keywords = keywords[: args.limit]

  device = AndroidDevice(args.serial)
  device.adb("shell", "svc", "power", "stayon", "usb", check=False)

  start_wall = now_iso()
  start_mono = time.monotonic()
  records: list[dict[str, object]] = []

  with tempfile.TemporaryDirectory(prefix="warmup_") as tmp:
    tmp_dir = Path(tmp)
    for idx, kw in enumerate(keywords, 1):
      item_start = now_iso()
      status = "已搜索浏览"
      ocr_snippet = ""
      try:
        search_keyword(device, platform, kw)
        time.sleep(max(1.0, args.dwell_per_word / 2))
        if args.verify_ocr and idx == 1:
          data = device.snap(tmp_dir / "verify_search.png", fast_ocr=False)
          text = get_ocr_text(data)
          ocr_snippet = text[:160].replace("\n", " ")
          if not any(tok in text for tok in (kw, "综合", "视频", "用户", "搜索", "资讯", "笔记", "百科")):
            status = "待核验_未见搜索页特征"
        device.swipe(1080, 2376, up=True, duration_ms=180)
        time.sleep(max(1.0, args.dwell_per_word / 2))
      except Exception as exc:
        status = f"异常：{type(exc).__name__}"
      records.append({
        "index": idx,
        "keyword": kw,
        "searched_at": item_start,
        "status": status,
        "ocr_snippet": ocr_snippet,
      })
      print(f"[{platform}养号 {idx}/{len(keywords)}] {kw} -> {status}", flush=True)

    # 养号结束后干净重启 App，避免 33 层搜索任务栈退不回首页推荐流
    device.adb("shell", "am", "force-stop", package, check=False)
    time.sleep(1.5)
    device.adb(
      "shell", "monkey", "-p", package,
      "-c", "android.intent.category.LAUNCHER", "1",
      check=False,
    )
    time.sleep(4.0)
    resumed = device.ensure_feed(tmp_dir, max_back=3, platform=platform)
    returned_to_feed = resumed is not None
    print(f"[{platform}养号完成] 回到首页推荐流={returned_to_feed}", flush=True)

  end_wall = now_iso()
  elapsed = round(time.monotonic() - start_mono, 2)

  archive_path = args.archive_path
  if archive_path is None:
    archive_dir = (
      args.deliverable_root.resolve()
      / f"金融产品网络营销监测_{args.period}"
      / "05_账号及任务执行档案"
    )
    archive_dir.mkdir(parents=True, exist_ok=True)
    archive_path = archive_dir / f"{args.period}_{platform}_{args.tag}正向养号记录.json"
  else:
    archive_path = archive_path.resolve()
    archive_path.parent.mkdir(parents=True, exist_ok=True)

  payload = {
    "task_type": "账号正向养号（独立归档，不计入1-1报表）",
    "platform": platform,
    "tag": args.tag,
    "account_label": args.account_label,
    "device_serial": args.serial,
    "started_at": start_wall,
    "ended_at": end_wall,
    "elapsed_seconds": elapsed,
    "keyword_count": len(records),
    "dwell_per_word": args.dwell_per_word,
    "returned_to_feed": returned_to_feed,
    "records": records,
  }
  archive_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
  print(f"[{platform}养号档案已保存] {archive_path}", flush=True)
  return archive_path


def cli() -> None:
  ap = argparse.ArgumentParser(description=__doc__)
  ap.add_argument("--platform", default="抖音", choices=tuple(SEARCH_URI_BY_PLATFORM.keys()), help="目标平台")
  ap.add_argument("--serial", required=True, help="ADB 设备序列号")
  ap.add_argument("--tag", default="K1", help="账号标签（如 K1）")
  ap.add_argument("--account-label", default="K1-vivo-X50", help="测试账号别名")
  ap.add_argument("--dwell-per-word", type=float, default=5.0, help="每个关键词在搜索结果页停留总秒数")
  ap.add_argument("--limit", type=int, default=0, help="仅搜索前 N 个关键词（调试预检用）")
  ap.add_argument("--verify-ocr", action="store_true", help="对首个关键词做 OCR 确认是否进入搜索结果页")
  ap.add_argument("--deliverable-root", type=Path, default=PROJECT_ROOT, help="交付根目录")
  ap.add_argument("--period", default=dt.date.today().isoformat(), help="报告期（YYYY-MM-DD）")
  ap.add_argument("--archive-path", type=Path, default=None, help="显式指定养号记录输出路径")
  args = ap.parse_args()
  run_warmup(args)


if __name__ == "__main__":
  cli()
