#!/usr/bin/env python3
"""1-1 安卓真机监测统一入口：支持预检、前台采集、后台处理、跨平台合并与历史导入。"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import subprocess
import time
from pathlib import Path

from collector import FeedCollector
from config import (
  BASE_22_HEADERS,
  OCR_BIN,
  PACKAGE_BY_PLATFORM,
  PROJECT_ROOT,
  item_deliverable_dir,
  resolve_rules_path,
  tag_keywords,
)
from device import AndroidDevice, list_devices
from merger import import_legacy_session, merge_item_1_1, verify_deliverable
from processor import process_session, resolve_whisper_bin, resolve_whisper_cpp


def doctor() -> None:
  """检查本机工具链、规则、OCR、Whisper 与 ADB 设备状态。"""
  for name in ("adb", "scrcpy", "ffmpeg", "ffprobe"):
    print(name, shutil.which(name) or "未安装")
  wcpp_bin, wcpp_model = resolve_whisper_cpp()
  print("whisper-cpp", wcpp_bin or "未安装", "模型", wcpp_model or "未下载")
  print("Whisper(回退)", resolve_whisper_bin() or "未配置")
  print("OCR", OCR_BIN.exists(), OCR_BIN)
  print("规则文件", resolve_rules_path())
  print("22列表头数", len(BASE_22_HEADERS))
  if shutil.which("adb"):
    connected = list_devices()
    print("已授权ADB设备", connected if connected else "无")


def cli() -> None:
  ap = argparse.ArgumentParser(description=__doc__)
  ap.add_argument("--doctor", action="store_true", help="检查本机环境与 ADB 设备状态")
  ap.add_argument("--mode", choices=("collect", "process", "merge", "all"), default="all", help="运行模式")
  ap.add_argument("--platform", default="抖音", choices=("抖音", "今日头条", "百度", "小红书", "B站"), help="当前采集平台")
  ap.add_argument("--serial", help="指定 ADB 设备序列号")
  ap.add_argument("--seconds", type=int, default=300, help="目标有效推荐流浏览秒数")
  ap.add_argument("--tag", default="K1", help="账号标签（如 K1）")
  ap.add_argument("--account-label", default="测试账号待核", help="测试账号别名/备注")
  ap.add_argument("--region", default="未设置", help="测试账号所在城市/地区")
  ap.add_argument("--dwell", type=float, default=2.0, help="未命中视频单条目标总停留秒数（含截屏与OCR，满2秒即上滑）")
  ap.add_argument("--max-video-wait", type=int, default=35, help="单条无进度条命中视频最长等待秒数")
  ap.add_argument("--whisper", help="显式指定 whisper 可执行文件路径")
  ap.add_argument("--skip-whisper", action="store_true", help="跳过本地语音转写")
  ap.add_argument("--retranscribe", action="store_true", help="强制使用当前最优模型重跑转写")
  ap.add_argument("--deliverable-root", type=Path, default=PROJECT_ROOT, help="交付根目录")
  ap.add_argument("--period", default=dt.date.today().isoformat(), help="报告期目录后缀（如 2026-12-28）")
  ap.add_argument("--session-dir", type=Path, help="仅 process 模式使用：指定已有会话目录")
  ap.add_argument("--report", type=Path, help="兼容旧参数：直接对指定 1-1 目录执行合并与验收")
  ap.add_argument("--import-legacy", type=Path, help="只读导入历史旧版会话目录并合并验收")
  args = ap.parse_args()

  if args.doctor:
    doctor()
    return

  item_dir = item_deliverable_dir(args.deliverable_root.resolve(), args.period)

  if args.report:
    target_dir = args.report.resolve()
    xlsx = merge_item_1_1(target_dir)
    res = verify_deliverable(target_dir)
    print(json.dumps({"xlsx": str(xlsx), "verify": res}, ensure_ascii=False, indent=2))
    return

  if args.import_legacy:
    imported = import_legacy_session(args.import_legacy.resolve(), item_dir, platform=args.platform)
    xlsx = merge_item_1_1(item_dir)
    res = verify_deliverable(item_dir)
    print(json.dumps({"imported_session": str(imported), "xlsx": str(xlsx), "verify": res}, ensure_ascii=False, indent=2))
    return

  if args.mode == "merge":
    xlsx = merge_item_1_1(item_dir)
    res = verify_deliverable(item_dir)
    print(json.dumps({"xlsx": str(xlsx), "verify": res}, ensure_ascii=False, indent=2))
    return

  if args.mode == "process":
    if not args.session_dir:
      ap.error("process 模式必须传入 --session-dir")
    data = process_session(
      args.session_dir.resolve(),
      whisper_bin=args.whisper,
      skip_whisper=args.skip_whisper,
      force_retranscribe=args.retranscribe,
    )
    print(json.dumps(data.get("metrics", {}), ensure_ascii=False, indent=2))
    return

  # collect 或 all 模式
  tag_keywords(args.tag)
  if args.seconds <= 0 or args.dwell <= 0 or args.max_video_wait <= 0:
    ap.error("时长参数必须大于 0")
  connected = list_devices()
  serial = args.serial or (connected[0] if len(connected) == 1 else None)
  if not serial or serial not in connected:
    ap.error("需要一台已授权的安卓设备；多设备请使用 --serial 指定")

  device = AndroidDevice(serial)
  sdk = int(device.adb("shell", "getprop", "ro.build.version.sdk").stdout)
  if sdk < 30:
    ap.error("Android 11 及以上才支持应用声音录制")
  package = PACKAGE_BY_PLATFORM[args.platform]
  if not device.adb("shell", "pm", "path", package).stdout.startswith(b"package:"):
    ap.error(f"手机尚未安装 {args.platform}")

  now_dt = dt.datetime.now()
  session_id = f"会话_{now_dt.strftime('%Y-%m-%d_%H%M%S')}_{args.tag}"
  session_dir = item_dir / args.platform / session_id
  session_dir.mkdir(parents=True, exist_ok=True)

  device.adb("shell", "monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1")
  time.sleep(2.0)

  collector = FeedCollector(device, args, session_dir, platform=args.platform)
  try:
    collector.run()
  except (RuntimeError, KeyboardInterrupt, subprocess.SubprocessError, OSError, ValueError) as exc:
    collector.log("采集中断", reason=str(exc))
    collector.errors.append(str(exc))
    collector.error_count += 1
    collector.end_wall = dt.datetime.now().isoformat(timespec="seconds")
    collector.stop_record()
    collector.save_manifest()

  if args.mode == "all":
    process_session(session_dir, whisper_bin=args.whisper, skip_whisper=args.skip_whisper)
    xlsx = merge_item_1_1(item_dir)
    res = verify_deliverable(item_dir)
    print(json.dumps({"session_dir": str(session_dir), "xlsx": str(xlsx), "verify": res}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
  cli()
