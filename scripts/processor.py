#!/usr/bin/env python3
"""1-1 后台异步处理模块：视频切片校验、Whisper 语音转写、主体核验与规则初筛。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from config import DEMO_ROOT, KEY_FIVE_PLATFORMS
from device import probe_media, run_cmd

LICENSED_HINTS = (
  "银行", "保险", "证券", "基金", "期货", "信托", "消费金融", "小额贷款", "小贷", "财务公司", "融资担保"
)
LOCAL_FIN_HINTS = ("小额贷款", "小贷", "农商行", "农村商业银行", "村镇银行", "城商行", "融资担保")


def resolve_whisper_cpp() -> tuple[str | None, Path | None]:
  """定位原生 whisper-cpp (M1 Metal GPU) 可执行文件与本地 ggml 模型。"""
  wcpp_bin = shutil.which("whisper-cli") or shutil.which("whisper-cpp")
  models_dir = DEMO_ROOT / "models"
  model_path: Path | None = None
  if models_dir.is_dir():
    for pattern in (
      "ggml-large-v3-turbo-q5_0.bin",
      "ggml-large-v3-turbo.bin",
      "ggml-medium-q5_0.bin",
      "ggml-small-q5_1.bin",
      "ggml-small.bin",
      "ggml-base-q5_1.bin",
      "ggml-base.bin",
    ):
      candidate = models_dir / pattern
      if candidate.is_file() and candidate.stat().st_size > 10_000_000:
        model_path = candidate
        break
  return wcpp_bin, model_path


def resolve_whisper_bin(explicit: str | None = None) -> str | None:
  """定位本地 Whisper 可执行文件。"""
  if explicit and Path(explicit).exists():
    return explicit
  found = shutil.which("whisper")
  if found:
    return found
  fallback = Path("/tmp/dy1227/bin/whisper")
  return str(fallback) if fallback.exists() else None


def evaluate_flags(record: dict[str, Any], session_loan_counts: dict[str, int]) -> list[str]:
  """按甲方 1-1① 至 ⑥ 规则做初筛标注，证据不足时统一标注待人工复核。

  注意：严禁把账号认证主体、广告主名称、落地页底部主体互相补写。
  """
  flags: list[str] = list(record.get("flags", []))
  existing = "\n".join(flags)

  ad_marker = record.get("ad_marker", "未知")
  nature = record.get("content_nature", "")
  category = record.get("finance_category", "")
  author_cert = record.get("author_certification", "")
  advertiser = record.get("advertiser_name", "")
  bottom_entities = record.get("landing_bottom_entities", [])
  entities_text = " ".join([author_cert, advertiser] + (bottom_entities if isinstance(bottom_entities, list) else [str(bottom_entities)]))
  content = record.get("content_text", "")
  author_name = record.get("author_name", "")

  # 1-1①：仅当无“广告”字样且有营销推广证据时标疑似问题
  if ad_marker == "无" and nature == "疑似营销推广" and "1-1①" not in existing:
    flags.append("1-1①（未见“广告”字样，疑似营销推广，待人工复核）")

  # 1-1②：付费广告或疑似推广但未见持牌提供方
  if ad_marker == "有" or nature == "疑似营销推广":
    if not entities_text.strip() and "1-1②" not in existing:
      flags.append("1-1②（未识别到产品提供方主体，待人工核验）")
    elif entities_text.strip() and not any(k in entities_text for k in LICENSED_HINTS) and "1-1②" not in existing:
      flags.append("1-1②（已识别主体名称未含常见持牌字样，待核验资质）")

  # 1-1④：地方性金融产品与账号地区比对提示
  if any(k in entities_text for k in LOCAL_FIN_HINTS):
    acct_region = record.get("region_label", "")
    if acct_region and acct_region != "未设置" and "1-1④" not in existing:
      flags.append("1-1④（涉及地方性机构，请核对是否仅限特定地区，待复核）")

  # 1-1⑤：借贷/信用卡类广告密集推送次数统计
  if (ad_marker == "有" or nature == "疑似营销推广") and ("借贷" in category or "信用卡" in category):
    acct_key = record.get("account_label", "UNKNOWN")
    session_loan_counts[acct_key] = session_loan_counts.get(acct_key, 0) + 1
    record["exposure_count_in_day"] = session_loan_counts[acct_key]
    if session_loan_counts[acct_key] >= 2 and "1-1⑤" not in existing:
      flags.append(f"1-1⑤（本会话累计推送借贷/信用卡类 {session_loan_counts[acct_key]} 次，密集阈值待复核）")

  # 1-1⑥：非金融互联网平台以自身名义投放金融产品广告
  # 五家重点平台归入1-6独立核验；仅正文提及品牌不足以触发1-1⑥。
  if (ad_marker == "有" or nature == "疑似营销推广") and any(p in author_name or p in advertiser for p in KEY_FIVE_PLATFORMS):
    note = "投放主体涉及重点五家平台，待 1-6 汇总核验"
    if note not in record.setdefault("note", []):
      record["note"].append(note)

  return list(dict.fromkeys(flags))


def compute_session_metrics(manifest: dict[str, Any]) -> dict[str, Any]:
  """计算清晰的验收与效率指标（明确分子分母，区分不适用与未获得）。"""
  records = manifest.get("records", [])
  total = len(records)
  valid_sec = float(manifest.get("valid_browse_seconds", 0.0))
  browsed = int(manifest.get("browsed_count", 0))
  valid_min = valid_sec / 60.0 if valid_sec > 0 else 0.0

  paid_ads = sum(1 for r in records if r.get("ad_marker") == "有")
  unmarked_hits = sum(1 for r in records if r.get("ad_marker") == "无")
  video_verified = sum(1 for r in records if r.get("playback_verified"))
  has_audio = sum(1 for r in records if r.get("has_audio"))
  has_transcript = sum(1 for r in records if r.get("transcript_corrected"))
  has_author_cert = sum(1 for r in records if r.get("author_certification"))
  has_advertiser = sum(1 for r in records if r.get("advertiser_name"))
  has_original_url = sum(1 for r in records if r.get("original_post_url"))

  applicable_lp = [r for r in records if r.get("ad_marker") == "有" or r.get("content_nature") == "疑似营销推广"]
  has_lp = sum(1 for r in applicable_lp if r.get("landing_image") or r.get("landing_urls"))

  def ratio(num: int, den: int) -> str:
    return f"{num}/{den} ({num / den * 100:.1f}%)" if den > 0 else "0/0 (不适用)"

  return {
    "有效浏览时长(秒)": round(valid_sec, 2),
    "实际浏览条数": browsed,
    "每分钟浏览数": round(browsed / valid_min, 2) if valid_min > 0 else 0.0,
    "命中记录数": total,
    "明确付费广告数": paid_ads,
    "未标广告命中数": unmarked_hits,
    "完整视频率": ratio(video_verified, total),
    "独立视频音轨率": ratio(has_audio, total),
    "语音转写率": ratio(has_transcript, total),
    "账号认证主体获取率": ratio(has_author_cert, total),
    "广告主名称获取率": ratio(has_advertiser, len(applicable_lp)),
    "适用落地页获取率": ratio(has_lp, len(applicable_lp)),
    "原作品链接获取率": ratio(has_original_url, total),
    "重试次数": int(manifest.get("retry_count", 0)),
    "异常次数": int(manifest.get("error_count", 0)),
  }


FINANCE_HOTWORDS_PROMPT = (
  "逾期、欠款、还款、网贷、借贷、借款、贷款、小额贷款、信用贷、消费贷、年化利率、"
  "花呗、借呗、放心借、有钱花、白条、信用卡、分期、协商还款、停息挂账、债务重组、法务、律师、律所。"
)

# 仅针对高频明确错别字做保守校订（原始文本完整保留在 transcript_raw）
HOMOPHONE_FIXES: list[tuple[str, str]] = [
  ("余期", "逾期"),
  ("于期", "逾期"),
  ("瑜企", "逾期"),
  ("往代", "网贷"),
  ("签缓", "欠款"),
  ("总签款", "总欠款"),
  ("断缓款", "断还款"),
  ("由医院还款", "有意愿还款"),
  ("有一元还款", "有意愿还款"),
  ("焦頭爛額", "焦头烂额"),
  ("交投爛格", "焦头烂额"),
  ("交头乱格", "焦头烂额"),
  ("次就指南", "自救指南"),
  ("下方令件", "下方链接"),
  ("越见越多", "越积越多"),
  ("余契", "逾期"),
  ("余,其", "逾期"),
  ("金台律师", "金牌律师"),
]

HALLUCINATION_LINES = (
  "请不吝点赞 订阅 转发 打赏支持明镜与点点栏目",
  "中文字幕志愿者 杨栋梁",
  "字幕志愿者 杨栋梁",
  "Zither Harp",
  "チャンネル登録をお願いいたします。",
  "ご視聴ありがとうございました。",
)


def postprocess_transcript(raw_text: str) -> str:
  """剥离偶发复述的提示词与已知字幕幻觉行，并做保守金融同音词校订。"""
  lines = []
  for ln in raw_text.strip().splitlines():
    s = ln.strip()
    if any(h in s for h in HALLUCINATION_LINES):
      continue
    if s:
      lines.append(s)
  cleaned = "\n".join(lines).strip()
  for prefix in (
    "请使用简体中文输出。",
    "以下是简体中文语音内容。",
    FINANCE_HOTWORDS_PROMPT,
  ):
    if cleaned.startswith(prefix):
      cleaned = cleaned[len(prefix):].lstrip("\n ，。：:、")
  for wrong, right in HOMOPHONE_FIXES:
    cleaned = cleaned.replace(wrong, right)
  return cleaned.strip()


def transcribe_video(clip_path: Path, ad_dir: Path, whisper_bin: str | None) -> tuple[str, str, str]:
  """优先使用 M1 Metal 加速的 whisper-cpp 转写，不可用时回退 Python whisper。

  先使用 FFmpeg loudnorm 归一化偏低的手机内录音量，避免模型误判静音产生幻觉。
  返回 (raw_text, corrected_text, engine_name)。
  """
  wcpp_bin, wcpp_model = resolve_whisper_cpp()
  if wcpp_bin and wcpp_model:
    tmp_wav = ad_dir / "_tmp_audio_16k.wav"
    out_prefix = ad_dir / "transcript_raw"
    try:
      run_cmd(
        [
          "ffmpeg", "-y", "-loglevel", "error",
          "-i", str(clip_path), "-ar", "16000", "-ac", "1",
          "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
          "-c:a", "pcm_s16le", str(tmp_wav),
        ],
        timeout=120,
      )
      run_cmd(
        [
          wcpp_bin, "-m", str(wcpp_model), "-l", "zh",
          "--no-timestamps",
          "--no-speech-thold", "0.60",
          "--entropy-thold", "2.40",
          "--logprob-thold", "-1.00",
          "--prompt", FINANCE_HOTWORDS_PROMPT,
          "-f", str(tmp_wav), "-otxt", "-of", str(out_prefix),
        ],
        timeout=300,
      )
      txt_file = out_prefix.with_suffix(".txt")
      if txt_file.is_file():
        raw_text = txt_file.read_text(encoding="utf-8").strip()
        corrected = postprocess_transcript(raw_text)
        return raw_text, corrected, f"whisper-cpp({wcpp_model.stem})"
    finally:
      if tmp_wav.exists():
        tmp_wav.unlink()

  if whisper_bin:
    run_cmd(
      [
        whisper_bin, str(clip_path),
        "--model", "small", "--language", "zh", "--fp16", "False",
        "--output_dir", str(ad_dir), "--output_format", "txt", "--verbose", "False",
      ],
      timeout=900,
    )
    txt_file = ad_dir / "video.txt"
    if txt_file.is_file():
      raw_text = txt_file.read_text(encoding="utf-8").strip()
      return raw_text, postprocess_transcript(raw_text), "whisper-cpu"

  return "", "", "未配置"


def _clip_one(session_dir: Path, record: dict[str, Any]) -> None:
  """单条视频 FFmpeg 切片工作函数（供线程池并行调用）。"""
  ev_id = record.get("evidence_id") or f"{record.get('seq', 0):03d}"
  ad_dir = session_dir / "ads" / ev_id
  ad_dir.mkdir(parents=True, exist_ok=True)
  seg_name = record.get("source_segment") or "session_full.mp4"
  seg_path = session_dir / seg_name
  start = record.get("media_start")
  end = record.get("media_end")
  clip_path = ad_dir / "video.mp4"

  if seg_path.is_file() and start is not None and end is not None and end > start and not clip_path.is_file():
    try:
      seg_dur, _, _ = probe_media(seg_path)
      clip_len = max(0.0, min(float(end), seg_dur) - float(start))
      if clip_len > 0.2:
        run_cmd(
          [
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", str(start), "-i", str(seg_path), "-t", str(clip_len),
            "-c:v", "h264_videotoolbox", "-b:v", "1400k",
            "-c:a", "aac", "-movflags", "+faststart", str(clip_path),
          ],
          timeout=240,
        )
    except (subprocess.SubprocessError, ValueError, OSError) as exc:
      record.setdefault("note", []).append(f"视频切片失败：{type(exc).__name__}")


def process_session(
  session_dir: Path,
  whisper_bin: str | None = None,
  skip_whisper: bool = False,
  force_retranscribe: bool = False,
) -> dict[str, Any]:
  """对指定会话执行后台并行视频切片、Metal GPU 转写与规则初筛。"""
  manifest_path = session_dir / "manifest.json"
  data = json.loads(manifest_path.read_text(encoding="utf-8"))
  whisper_exec = None if skip_whisper else resolve_whisper_bin(whisper_bin)
  wcpp_bin, wcpp_model = (None, None) if skip_whisper else resolve_whisper_cpp()

  session_video = session_dir / "session_full.mp4"
  if session_video.is_file():
    try:
      dur, has_v, has_a = probe_media(session_video)
      data["session_duration"] = round(dur, 2)
      data["session_has_video"] = has_v
      data["session_audio"] = has_a
      data["session_issue"] = ""
    except (subprocess.SubprocessError, ValueError, OSError):
      data["session_issue"] = "全程录像不可解码"
  else:
    data["session_issue"] = "无全程录像"

  records = data.get("records", [])
  # 并行切片提高多条命中时的处理效率
  if records:
    with ThreadPoolExecutor(max_workers=3) as pool:
      list(pool.map(lambda r: _clip_one(session_dir, r), records))

  session_loan_counts: dict[str, int] = {}
  for record in records:
    ev_id = record.get("evidence_id") or f"{record.get('seq', 0):03d}"
    ad_dir = session_dir / "ads" / ev_id
    clip_path = ad_dir / "video.mp4"

    if clip_path.is_file():
      try:
        c_dur, _, c_audio = probe_media(clip_path)
        record["video_path"] = clip_path.relative_to(session_dir).as_posix()
        record["video_duration"] = round(c_dur, 2)
        record["has_audio"] = c_audio
        need_transcribe = force_retranscribe or not (record.get("transcript_raw") or record.get("transcript_corrected"))
        if not c_audio:
          record.setdefault("note", []).append("独立视频无可用音轨")
        elif not skip_whisper and need_transcribe:
          if (wcpp_bin and wcpp_model) or whisper_exec:
            try:
              raw_text, corrected, engine = transcribe_video(clip_path, ad_dir, whisper_exec)
              if raw_text or corrected:
                record["transcript_raw"] = raw_text
                record["transcript_corrected"] = corrected
                record["transcript_engine"] = engine
                (ad_dir / "transcript.txt").write_text(corrected, encoding="utf-8")
                if not record.get("playback_verified"):
                  note_msg = "话术仅为实录转写，视频首尾完整性待校验"
                  if note_msg not in record.setdefault("note", []):
                    record["note"].append(note_msg)
            except (subprocess.SubprocessError, OSError) as exc:
              record.setdefault("note", []).append(f"语音转写失败：{type(exc).__name__}")
          else:
            record.setdefault("note", []).append("本地语音模型未配置")
      except (subprocess.SubprocessError, ValueError, OSError):
        record.setdefault("note", []).append("独立视频校验失败")

    # 规则初筛与缺失项记录（不互相填补三个主体字段）
    record["flags"] = evaluate_flags(record, session_loan_counts)
    missing: list[str] = []
    if not record.get("author_certification"):
      missing.append("账号认证主体")
    if (record.get("ad_marker") == "有" or record.get("content_nature") == "疑似营销推广") and not record.get("advertiser_name"):
      missing.append("广告主名称")
    if (record.get("ad_marker") == "有" or record.get("content_nature") == "疑似营销推广") and not record.get("landing_bottom_entities"):
      missing.append("落地页底部主体")
    if not record.get("original_post_url"):
      missing.append("原作品链接")
    if record.get("material_type") == "视频" and not record.get("playback_verified"):
      missing.append("完整播放确认")
    if record.get("material_type") == "图文":
      missing.append("图文逐页完整确认")
    if not record.get("transcript_corrected"):
      missing.append("清晰话术待核")
    if not record.get("profile_image"):
      missing.append("账号主页标注")
    record["missing_fields"] = missing
    record["capture_status"] = "已处理待复核" if record.get("flags") or missing else "已处理"

    (ad_dir / "metadata.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")

  data["metrics"] = compute_session_metrics(data)
  manifest_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
  return data
