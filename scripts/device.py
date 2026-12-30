#!/usr/bin/env python3
"""1-1 安卓真机控制封装：ADB 重试、Vision OCR、安全交互与链接读取。"""
from __future__ import annotations

import json
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageStat

from config import FORM_ACTION_WORDS, OCR_BIN

# 分享与复制链接关键词（绝不触发发送或私信）
SHARE_BUTTON_LABELS = ("分享", "更多")
COPY_LINK_LABELS = ("复制链接", "复制口令")


def run_cmd(cmd: list[str], timeout: int = 25, check: bool = True) -> subprocess.CompletedProcess:
  """执行子进程命令。"""
  return subprocess.run(cmd, capture_output=True, timeout=timeout, check=check)


def list_devices() -> list[str]:
  """返回当前已授权的 ADB 设备序列号列表。"""
  result = run_cmd(["adb", "devices", "-l"])
  return [
    line.split()[0]
    for line in result.stdout.decode("utf-8", errors="ignore").splitlines()[1:]
    if re.match(r"^\S+\s+device(?:\s|$)", line)
  ]


COMMENT_OR_DETAIL_RE = re.compile(
  r"相关推荐|评论\s*\d+|有爱评论|善语结善缘|发条评论|展开\d+条回复|共\d+条评论|大家都在搜|说点什么|不感兴趣|清屏播放|电脑/Pad打开|定时关闭|转发到日常|识别图片|自动连播"
)
PHOTO_POST_RE = re.compile(
  r"[@＠][^\n]{1,24}?[\s=≡三口❏乙り可界J•·\-]*?(?:图文|文字)(?:\s|$)"
  r"|(?:^|\n)\s*\S{0,2}\s*(?:图文|文字)(?:\s|$)"
  r"|◎动图|点击查看图文|图文详情|展开<|DAILY\s*_?\s*NOTE"
)


def is_douyin_photo_post(text: str) -> bool:
  """判断当前 OCR 文本是否为抖音文字/图文/动图帖子（按规则无论是否命中关键词均直接滑走）。"""
  return bool(PHOTO_POST_RE.search(text))


def has_photo_or_text_badge_in_nodes(nodes: list[dict[str, str]], height: int = 2376) -> bool:
  """从 Android 无障碍节点树精准识别抖音“图文/文字/动图”原生短标签控件，避免误杀推广视频。"""
  for node in nodes:
    text = node.get("text", "").strip()
    desc = node.get("content-desc", "").strip()
    if "查看图文版" in text or "查看图文版" in desc:
      continue
    in_lower = True
    bounds = node.get("bounds", "")
    if bounds:
      m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds)
      if m:
        y1 = int(m.group(2))
        in_lower = y1 >= height * 0.45
    if not in_lower:
      continue
    if text in ("图文", "文字", "动图") or desc in ("图文", "文字", "动图"):
      return True
    sample = text or desc
    if sample and len(sample) <= 5 and re.fullmatch(r"[\W_]*(?:图文|文字|动图)[\W_]*", sample):
      return True
  return False


def is_douyin_feed(text: str) -> bool:
  """判断当前 OCR 文本是否处于抖音首页推荐流（排除评论区/详情页并容错亮背景抖动）。"""
  if COMMENT_OR_DETAIL_RE.search(text):
    return False
  if any(t in text for t in ("首页", "首贡", "上滑继续看视频")):
    return True
  if re.search(r"(?:^|\s)推荐(?:\s|$)", text):
    return True
  tab_hits = sum(1 for t in ("商城", "消息", "朋友", "关注", "直播", "团购") if t in text)
  return tab_hits >= 2 and ("我" in text or "@" in text or "＠" in text)


PLATFORM_FEED_TOKENS: dict[str, tuple[str, ...]] = {
  "今日头条": ("首页", "推荐", "热榜", "视频", "关注", "我的", "头条", "发布"),
  "百度": ("百度", "推荐", "热搜", "视频", "我的", "首页", "关注", "百度一下"),
  "小红书": ("发现", "关注", "首页", "市集", "购物", "消息", "我", "附近"),
  "B站": ("首页", "推荐", "热门", "直播", "追番", "动态", "我的", "会员购"),
}


def is_platform_feed(platform: str, text: str) -> bool:
  """判断当前 OCR 文本是否处于指定平台首页推荐流。"""
  if platform == "抖音":
    return is_douyin_feed(text)
  tokens = PLATFORM_FEED_TOKENS.get(platform)
  if not tokens:
    return False
  hits = sum(1 for t in tokens if t in text)
  return hits >= 2


def get_ocr_text(data: dict[str, Any]) -> str:
  """拼接 OCR 识别项为多行文本。"""
  return "\n".join(i.get("text", "") for i in data.get("items", []))


def extract_author_text(data: dict[str, Any]) -> str:
  """从画面 OCR 中提取 @账号名。"""
  for box in data.get("items", []):
    t = box.get("text", "").strip()
    if t.startswith("@") or t.startswith("＠"):
      return t.split("·")[0].strip()
  return ""


CAPTION_NOISE_RE = re.compile(
  r"相关搜索|猜你想搜|搜索推荐|搜索发现|作品含\s*AI\s*生成|作者声明|仅供参考|直播\s*团购|关注\s*朋友|听抖音|消息[”\"]?\d*"
)
EXPAND_BTN_RE = re.compile(r"[.…・]*展开[♥♡▾⌄]*$")
COLLAPSE_BTN_RE = re.compile(r"收起[▴⌃]*$")
TIME_LINE_RE = re.compile(r"^\d{1,2}:\d{2}$")
PURE_NUM_RE = re.compile(r"^[\d.,]+万?$")
BOTTOM_NAV_WORDS = {"首页", "首贡", "商城", "消息", "我", "三", "口", "コ", "+", "十", "推荐"}


def find_expand_point(data: dict[str, Any]) -> tuple[int, int] | None:
  """定位信息流文案右下角的“展开”按钮坐标。"""
  width = int(data.get("width", 1080))
  height = int(data.get("height", 2376))
  for box in data.get("items", []):
    text = box.get("text", "").strip()
    y = int(box.get("y", 0))
    if not (height * 0.55 <= y <= height * 0.90):
      continue
    if "展开" in text:
      x = int(box.get("x", 0))
      w = int(box.get("w", 0))
      h = int(box.get("h", 0))
      # “展开”通常紧贴该行右侧
      return (min(width - 40, x + w - 25), y + h // 2)
  return None


def find_collapse_point(data: dict[str, Any]) -> tuple[int, int] | None:
  """定位已展开文案末尾的“收起”按钮坐标。"""
  width = int(data.get("width", 1080))
  height = int(data.get("height", 2376))
  for box in data.get("items", []):
    text = box.get("text", "").strip()
    y = int(box.get("y", 0))
    if height * 0.40 <= y <= height * 0.90 and text.endswith("收起"):
      x = int(box.get("x", 0))
      w = int(box.get("w", 0))
      h = int(box.get("h", 0))
      return (min(width - 40, x + w - 25), y + h // 2)
  return None


def extract_clean_caption(data: dict[str, Any]) -> str:
  """基于 OCR 坐标精准提取视频文案/广告标题，剔除导航栏、状态栏与互动数字。"""
  width = int(data.get("width", 1080))
  height = int(data.get("height", 2376))
  items = data.get("items", [])

  author_y: int | None = None
  for box in items:
    t = box.get("text", "").strip()
    if (t.startswith("@") or t.startswith("＠")) and box.get("x", 0) < width * 0.70 and box.get("y", 0) >= height * 0.45:
      author_y = int(box["y"])
      break

  def _pick(min_y: float) -> list[str]:
    picked: list[str] = []
    for box in items:
      x = int(box.get("x", 0))
      y = int(box.get("y", 0))
      if x >= width * 0.82 or y < min_y or y > height * 0.89:
        continue
      raw = box.get("text", "").strip()
      if not raw:
        continue
      if raw.startswith("@") or raw.startswith("＠"):
        continue
      if raw in BOTTOM_NAV_WORDS or TIME_LINE_RE.fullmatch(raw) or PURE_NUM_RE.fullmatch(raw):
        continue
      if CAPTION_NOISE_RE.search(raw):
        continue
      cleaned = EXPAND_BTN_RE.sub("", raw)
      cleaned = COLLAPSE_BTN_RE.sub("", cleaned).strip(" …·")
      if cleaned:
        picked.append(cleaned)
    return picked

  lines = _pick(author_y + 10) if author_y is not None else []
  if not lines:
    lines = _pick(height * 0.58)
  return "\n".join(lines).strip()


def clean_caption_from_raw_text(raw_text: str, author_name: str = "") -> str:
  """对无坐标的旧版整屏 OCR 文本做清洗，剥离顶部状态栏/导航栏与底部杂讯。"""
  lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
  if not lines:
    return ""

  # 若存在 @账号名，优先从其下一行开始截取
  start_idx = 0
  for idx, ln in enumerate(lines):
    if (author_name and author_name in ln) or ln.startswith("@") or ln.startswith("＠"):
      start_idx = idx + 1
      break

  cleaned_lines: list[str] = []
  for ln in lines[start_idx:]:
    if ln in BOTTOM_NAV_WORDS or TIME_LINE_RE.fullmatch(ln) or PURE_NUM_RE.fullmatch(ln):
      continue
    if CAPTION_NOISE_RE.search(ln):
      continue
    # 剔除状态栏典型乱码或信号栏碎片
    if re.search(r"1184|1183|xENO|^\d+元?\s*$", ln) and len(ln) <= 10:
      continue
    if re.fullmatch(r"[@＠].+", ln):
      continue
    ln = EXPAND_BTN_RE.sub("", ln)
    ln = COLLAPSE_BTN_RE.sub("", ln).strip(" …·")
    if ln:
      cleaned_lines.append(ln)
  return "\n".join(cleaned_lines).strip()


def annotate_image(src: Path, data: dict[str, Any], words: list[str], target: Path) -> None:
  """保留原图，另存带红框标注的图片。"""
  valid_words = [w for w in words if w]
  with Image.open(src).convert("RGB") as im:
    draw = ImageDraw.Draw(im)
    line_w = max(3, im.width // 230)
    for box in data.get("items", []):
      if any(w in box.get("text", "") for w in valid_words):
        x, y, w, h = (box[k] for k in ("x", "y", "w", "h"))
        draw.rectangle(
          (max(0, x - 4), max(0, y - 4), min(im.width - 1, x + w + 4), min(im.height - 1, y + h + 4)),
          outline="#ff2424",
          width=line_w,
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    im.save(target)


def stack_images(paths: list[Path], output: Path, width: int = 800) -> None:
  """将多张分屏图按顺序纵向拼接为长图。"""
  images: list[Image.Image] = []
  for path in paths:
    if not path.is_file():
      continue
    im = Image.open(path).convert("RGB")
    im.thumbnail((width, 4000))
    images.append(im)
  if not images:
    return
  canvas = Image.new(
    "RGB",
    (max(im.width for im in images), sum(im.height + 6 for im in images)),
    "white",
  )
  y = 0
  for im in images:
    canvas.paste(im, (0, y))
    y += im.height + 6
  output.parent.mkdir(parents=True, exist_ok=True)
  canvas.save(output)


def extract_entities(data: dict[str, Any]) -> list[str]:
  """从 OCR 文本中提取披露行附近的主体公司名称。"""
  companies: list[str] = []
  for line in get_ocr_text(data).splitlines():
    if re.search(r"广告主|资金来源|服务提供|营业执照|认证主体|版权所有|ICP备", line):
      matches = re.findall(
        r"[\u4e00-\u9fa5A-Za-z（）()·]{3,45}(?:有限责任公司|有限公司|股份公司|银行|律师事务所)",
        line,
      )
      companies.extend(matches)
  return list(dict.fromkeys(companies))


def extract_disclosure_value(data: dict[str, Any], labels: tuple[str, ...]) -> str:
  """提取广告主/认证主体等标签后的真实名称。"""
  lines = get_ocr_text(data).splitlines()
  for pos, line in enumerate(lines):
    for label in labels:
      if line.startswith(label):
        value = line[len(label):].strip(" ：:·")
        if not value and pos + 1 < len(lines):
          value = lines[pos + 1].strip()
        if re.search(r"公司|银行|金融|事务所|基金|保险|证券", value):
          return value
  return ""


PROVINCES_AND_REGIONS = (
  "北京", "上海", "天津", "重庆", "河北", "山西", "辽宁", "吉林", "黑龙江",
  "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南",
  "广东", "海南", "四川", "贵州", "云南", "陕西", "甘肃", "青海", "台湾",
  "内蒙古", "广西", "西藏", "宁夏", "新疆", "香港", "澳门",
)

ORG_KEYWORD_RE = re.compile(
  r"(?:有限责任公司|有限公司|股份公司|银行|律师事务所|事务所|基金|保险|证券|期货|信托)"
)
CERT_BADGE_RE = re.compile(r"(?:商家认证账号|企业认证|机构认证|官方认证|蓝V认证)")


def extract_profile_cert_and_region(profile_text: str, author_name: str = "") -> tuple[str, str]:
  """从抖音主页 OCR 文本中提取账号认证主体与公开 IP 地区。

  适配“商家认证账号”上方折行机构名与“IP：安徽一男•35岁”等常见展示格式。
  """
  lines = [ln.strip() for ln in profile_text.splitlines() if ln.strip()]
  cert = ""

  # 1. 优先匹配显式披露标签
  for idx, line in enumerate(lines):
    for label in ("账号认证主体", "认证主体", "企业认证", "机构认证"):
      if line.startswith(label):
        val = line[len(label):].strip(" ：:·•vV")
        if not val and idx + 1 < len(lines):
          val = lines[idx + 1].strip()
        if ORG_KEYWORD_RE.search(val):
          cert = val
          break
    if cert:
      break

  # 2. 适配抖音主页“商家认证账号”上方 1~3 行展示的真实机构名称
  if not cert:
    clean_author = author_name.lstrip("@＠").strip()
    for idx, line in enumerate(lines):
      if CERT_BADGE_RE.search(line):
        window = lines[max(0, idx - 3):idx]
        # 优先取完整含机构后缀的单行
        for cand in reversed(window):
          c = cand.strip(" ·•vV")
          if ORG_KEYWORD_RE.search(c) and len(c) >= 5:
            cert = c
            break
        # 若机构名在主页被折成两行（如 “东普罗米修（福田）” + “律师事务所”）
        if not cert and len(window) >= 2:
          joined = "".join(w.strip(" ·•vV") for w in window[-2:])
          if ORG_KEYWORD_RE.search(joined):
            cert = joined
        # 若 OCR 漏了开头单字（如 “东普罗米修…”），仅在 author_name 含完整词尾时补齐
        if cert and clean_author and len(cert) >= 4 and cert in clean_author and ORG_KEYWORD_RE.search(clean_author):
          cert = clean_author
        break

  # 3. 提取公开地区（支持 IP属地：XX / IP：XX）
  region = ""
  m_ip = re.search(r"IP(?:属地)?\s*[:：]\s*([^\n]+)", profile_text)
  if m_ip:
    raw_reg = m_ip.group(1).strip()
    # 先匹配标准省份/直辖市/自治区前缀，剔除后续性别年龄碎片
    for prov in PROVINCES_AND_REGIONS:
      if raw_reg.startswith(prov):
        region = prov
        break
    if not region:
      region = re.split(r"[•·|\s一男一女]", raw_reg)[0].strip()
    region = {"厂东": "广东", "广尔": "广东", "河甫": "河南", "山尔": "山东"}.get(region, region)

  return cert, region


def url_from_nodes(nodes: list[dict[str, str]]) -> str:
  """仅从界面实际暴露的地址栏节点提取真实 URL。"""
  for node in nodes:
    rid = node.get("resource-id", "")
    text = node.get("text", "")
    if any(part in rid.lower() for part in ("url_bar", "urlbar", "address_bar")) and re.fullmatch(
      r"https?://\S+", text
    ):
      return text
  return ""


def probe_media(path: Path) -> tuple[float, bool, bool]:
  """用 ffprobe 检测媒体时长、是否含视频轨和音轨。"""
  result = run_cmd(
    ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)]
  )
  info = json.loads(result.stdout)
  duration = float(info["format"].get("duration", 0))
  has_video = any(s.get("codec_type") == "video" for s in info.get("streams", []))
  has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
  return duration, has_video, has_audio


class AndroidDevice:
  """封装 ADB 命令、断连重试、OCR 截图与安全交互。"""

  def __init__(self, serial: str):
    self.serial = serial
    self.retry_count = 0

  def adb(
    self,
    *args: str,
    timeout: int = 25,
    check: bool = True,
    retries: int = 3,
  ) -> subprocess.CompletedProcess:
    """执行 ADB 命令，遇到 USB 短时断开自动有限重试。"""
    last_exc: Exception | None = None
    for attempt in range(retries):
      try:
        return run_cmd(["adb", "-s", self.serial, *args], timeout=timeout, check=check)
      except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        last_exc = exc
        if attempt + 1 < retries:
          self.retry_count += 1
          time.sleep(1.5)
          # 确认设备是否重新在线
          if self.serial not in list_devices():
            time.sleep(1.0)
          continue
        raise
    assert last_exc is not None
    raise last_exc

  def snap(self, path: Path, fast_ocr: bool = False) -> dict[str, Any]:
    """截屏并运行本地 Vision OCR。fast_ocr=True 用于推荐流快速初筛。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    result = self.adb("exec-out", "screencap", "-p")
    path.write_bytes(result.stdout)
    with Image.open(path) as im:
      if im.width < 200 or im.height < 400:
        raise RuntimeError("截图尺寸异常")
      center = im.convert("L").crop(
        (im.width // 5, im.height // 5, im.width * 4 // 5, im.height * 3 // 4)
      )
      if ImageStat.Stat(center).mean[0] < 2:
        raise RuntimeError("画面疑似黑屏或受保护")
      w, h = im.size
      rgb = im.convert("RGB") if (w, h) == (1080, 2376) else None
      progress_fraction = None
      if rgb is not None:
        # vivo X50 推荐流进度条小白点检测
        bright = [
          x
          for x in range(7, w - 7)
          if min(rgb.getpixel((x, 2099))) > 225
          and max(rgb.getpixel((x, 2099))) - min(rgb.getpixel((x, 2099))) < 20
        ]
        if 7 <= len(bright) <= 18 and bright[-1] - bright[0] <= 18:
          progress_fraction = sum(bright) / len(bright) / w

    ocr_cmd = [str(OCR_BIN)]
    if fast_ocr:
      ocr_cmd.append("--fast")
    ocr_cmd.append(str(path))
    try:
      ocr_res = run_cmd(ocr_cmd, timeout=30)
    except subprocess.TimeoutExpired:
      self.retry_count += 1
      try:
        ocr_res = run_cmd(ocr_cmd, timeout=45)
      except subprocess.TimeoutExpired:
        self.retry_count += 1
        fallback: dict[str, Any] = {"width": w, "height": h, "items": []}
        if progress_fraction is not None:
          fallback["progress_fraction"] = progress_fraction
        return fallback
    data = json.loads(ocr_res.stdout)
    if progress_fraction is not None:
      data["progress_fraction"] = progress_fraction
    return data

  def get_window_xml(self) -> list[dict[str, str]]:
    """导出当前界面无障碍节点树。"""
    try:
      self.adb("shell", "uiautomator", "dump", "/sdcard/monitor_window.xml", timeout=12)
      raw = self.adb("exec-out", "cat", "/sdcard/monitor_window.xml").stdout
      return [n.attrib for n in ET.fromstring(raw).iter("node")]
    except (subprocess.SubprocessError, ET.ParseError):
      return []

  def is_photo_or_text_post_by_xml(self, height: int = 2376) -> bool:
    """命中关键词后通过无障碍节点树二次核验是否为图文/文字/动图帖子。"""
    return has_photo_or_text_badge_in_nodes(self.get_window_xml(), height=height)

  def snap_progress_only(self, path: Path) -> float | None:
    """轻量截屏检测进度条白点位置（不调用 OCR，单次节省约 0.6 秒）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    result = self.adb("exec-out", "screencap", "-p")
    path.write_bytes(result.stdout)
    with Image.open(path) as im:
      w, h = im.size
      if (w, h) != (1080, 2376):
        return None
      rgb = im.convert("RGB")
      bright = [
        x
        for x in range(7, w - 7)
        if min(rgb.getpixel((x, 2099))) > 225
        and max(rgb.getpixel((x, 2099))) - min(rgb.getpixel((x, 2099))) < 20
      ]
      if 7 <= len(bright) <= 18 and bright[-1] - bright[0] <= 18:
        return sum(bright) / len(bright) / w
    return None

  def click(self, x: int, y: int, wait: float = 0.7) -> None:
    """点击屏幕指定坐标。"""
    self.adb("shell", "input", "tap", str(x), str(y))
    time.sleep(wait)

  def back(self, wait: float = 0.7) -> None:
    """发送返回键。"""
    self.adb("shell", "input", "keyevent", "4")
    time.sleep(wait)

  def swipe(self, width: int, height: int, up: bool = True, duration_ms: int = 180) -> None:
    """上下滑动推荐流或落地页。"""
    y1 = int(height * (0.76 if up else 0.30))
    y2 = int(height * (0.30 if up else 0.76))
    self.adb("shell", "input", "swipe", str(width // 2), str(y1), str(width // 2), str(y2), str(duration_ms))
    time.sleep(0.55)

  def open_labeled(self, data: dict[str, Any], labels: tuple[str, ...], strict: bool = True) -> str | None:
    """点击命中标签的安全按钮，自动过滤填表/申请/支付/私信等敏感词。"""
    for item in data.get("items", []):
      text = item.get("text", "").strip()
      matched = any((text == lb if strict else lb in text) for lb in labels)
      if matched and not any(w in text for w in FORM_ACTION_WORDS):
        self.click(item["x"] + item["w"] // 2, item["y"] + item["h"] // 2)
        return text
    return None

  def read_clipboard_url(self) -> str:
    """尝试读取本机剪贴板中的真实 URL（不同安卓厂商权限不同，失败返回空）。"""
    # Android 10+ 后台 shell 默认限制读剪贴板，优先尝试 cmd clipboard
    try:
      res = self.adb("shell", "cmd", "clipboard", "get-text", check=False, retries=1, timeout=6)
      text = res.stdout.decode("utf-8", errors="ignore").strip()
      m = re.search(r"https?://[^\s，。\"'<>]+", text)
      if m:
        return m.group(0)
    except subprocess.SubprocessError:
      pass
    return ""

  def copy_share_url(self, data: dict[str, Any], temp_dir: Path) -> tuple[str, str]:
    """安全尝试通过抖音分享面板“复制链接”获取原作品 URL，绝不发送给任何人。

    优先直接从 OCR 坐标定位“分享”按钮，找不到才回退 uiautomator dump，避免白等 3 秒。
    """
    share_pos: tuple[int, int] | None = None
    width = int(data.get("width", 1080))
    height = int(data.get("height", 2376))
    for item in data.get("items", []):
      t = item.get("text", "").strip()
      if ("分享" in t or "转发" in t) and int(item.get("x", 0)) > width * 0.75 and int(item.get("y", 0)) > height * 0.55:
        share_pos = (item["x"] + item["w"] // 2, item["y"] + item["h"] // 2)
        break
    if share_pos is None:
      nodes = self.get_window_xml()
      for node in nodes:
        desc = node.get("content-desc", "")
        if any(k in desc for k in ("分享", "转发")) and node.get("bounds"):
          m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node["bounds"])
          if m:
            x1, y1, x2, y2 = map(int, m.groups())
            share_pos = ((x1 + x2) // 2, (y1 + y2) // 2)
            break
    if share_pos is None:
      return "", "未识别到分享按钮坐标，原作品链接需补采"

    self.click(share_pos[0], share_pos[1], wait=1.0)
    panel_path = temp_dir / f"share_panel_{time.monotonic_ns()}.png"
    try:
      panel = self.snap(panel_path, fast_ocr=False)
      clicked = self.open_labeled(panel, COPY_LINK_LABELS, strict=False)
      for scroll in range(3):
        if clicked:
          break
        # 底部工具栏的实际图标中心比联系人行更靠下。
        w, h = panel.get("width", 1080), panel.get("height", 2376)
        bar_y = int(h * 0.85)
        self.adb("shell", "input", "swipe", str(int(w * 0.88)), str(bar_y), str(int(w * 0.10)), str(bar_y), "350")
        time.sleep(0.6)
        panel2_path = temp_dir / f"share_panel{scroll + 2}_{time.monotonic_ns()}.png"
        panel = self.snap(panel2_path, fast_ocr=False)
        clicked = self.open_labeled(panel, COPY_LINK_LABELS, strict=False)
      if not clicked:
        self.back()
        return "", "分享面板未找到复制链接入口，原作品链接需补采"
      time.sleep(0.6)
      url = self.read_clipboard_url()
      # 复制链接后抖音通常自动收起面板，如未收起则按 OCR 兜底判断
      if not url:
        return "", "已点击复制链接，但Android系统限制后台读取剪贴板，需人工粘贴或辅助补采"
      return url, ""
    except Exception as exc:
      self.back()
      return "", f"读取分享链接失败：{type(exc).__name__}"

  def ensure_feed(self, temp_dir: Path, max_back: int = 4, platform: str = "抖音") -> dict[str, Any] | None:
    """有限次返回并校验是否回到指定平台首页推荐流。"""
    for attempt in range(max_back + 1):
      snap_path = temp_dir / f"resume_{time.monotonic_ns()}.png"
      data = self.snap(snap_path, fast_ocr=False)
      text = get_ocr_text(data)
      if is_platform_feed(platform, text):
        return data
      if attempt < max_back:
        self.back(wait=1.0)
    return None
