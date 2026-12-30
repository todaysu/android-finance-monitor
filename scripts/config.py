#!/usr/bin/env python3
"""1-1 金融产品网络营销监测：核心配置、表头定义与规则解析。"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEMO_ROOT = HERE.parent
PROJECT_ROOT = DEMO_ROOT.parent

# 规则与模板路径（优先读取交接包内的最新副本）
RULES_CANDIDATES = [
  PROJECT_ROOT / "AI执行交接包/输入文件/原始规则.json",
  PROJECT_ROOT / "甲方监测需求拆解/原始规则.json",
]
TEMPLATE_1_1 = PROJECT_ROOT / "AI执行交接包/输入文件/1-1参考输出模板.xlsx"
OCR_BIN = DEMO_ROOT / "ocr_vision"

PACKAGE_BY_PLATFORM = {
  "抖音": "com.ss.android.ugc.aweme",
  "今日头条": "com.ss.android.article.news",
  "百度": "com.baidu.searchbox",
  "小红书": "com.xingin.xhs",
  "B站": "tv.danmaku.bili",
}

PLATFORMS_PART1 = ["抖音", "今日头条", "百度", "小红书", "B站"]
PLATFORM_CODES = {
  "抖音": "DY",
  "今日头条": "TT",
  "百度": "BD",
  "小红书": "XHS",
  "B站": "BZ",
}

# 严格沿用《1-1参考输出模板.xlsx》A1:V1 原 22 列字段名及顺序
BASE_22_HEADERS = [
  "序号",
  "日期",
  "时段",
  "采集时间",
  "金融类别",
  "命中关键词",
  "广告标题/视频文案",
  "视频话术(语音转写)",
  "投放账号名称",
  "账号认证主体",
  "广告主名称(页面标注)",
  "落地页底部主体名称",
  "投放账号地区",
  '广告标识("广告"字样)',
  "当日同账号借贷推送次数",
  "特殊标注",
  "落地页链接",
  "视频文件",
  "视频截图(标注)",
  "落地页截图(完整页)",
  "标注截图(广告主/底部主体)",
  "备注/异常",
]

# 跨平台并表追加 6 列
EXTRA_6_HEADERS = [
  "平台",
  "监测账号标签",
  "监测账号所在城市",
  "页面位置",
  "原作品链接",
  "证据编号",
]

ALL_28_HEADERS = BASE_22_HEADERS + EXTRA_6_HEADERS

# 金融类别关键词（无论是否有广告字样，命中即收录）
CATEGORIES: dict[str, list[str]] = {
  "借贷": [
    "借钱", "借款", "贷款", "网贷", "小贷", "小额贷款", "信用贷", "消费贷",
    "个人贷款", "放款", "借呗", "放心借", "有钱花", "车抵贷", "房抵贷", "经营贷",
    "助贷", "逾期", "债务重组", "债务优化", "停息挂账", "征信修复", "先息后本", "等额本息",
  ],
  "信用卡": ["信用卡", "办卡", "联名卡", "白金卡"],
  "理财": ["理财", "大额存单", "定期存款", "高息存款", "余额宝", "零钱通"],
  "基金": ["基金", "ETF", "定投"],
  "保险": ["保险", "重疾险", "医疗险", "意外险", "雇主险", "退保", "投保"],
  "证券": ["股票", "证券", "券商", "炒股", "荐股", "开户"],
  "期货/外汇": ["期货", "外汇", "黄金", "期权", "场外衍生品"],
  "数字货币": ["虚拟币", "比特币", "数字货币", "USDT", "炒币"],
  "分期": ["分期", "月付", "花呗", "白条", "先用后付", "拿去花"],
}

# 重点五家平台（用于 1-1⑥ 与 1-6 重点汇总提示）
KEY_FIVE_PLATFORMS = ["支付宝", "京东金融", "美团", "度小满", "蚂蚁财富"]

# 安全可点击的公开详情入口
SAFE_LANDING = (
  "查看详情", "了解详情", "了解更多", "产品详情", "查看产品", "了解产品",
  "详情", "查看资质", "资质信息", "营业执照", "查看协议", "服务协议", "隐私政策",
)

# 严禁自动触发的表单、交易或私信动作词
FORM_ACTION_WORDS = (
  "申请", "领取额度", "测测", "立即借", "立即注册", "确认", "同意",
  "支付", "签约", "提交", "购买", "开户", "发送", "私信", "咨询",
)

SYSTEM_HINT_RE = re.compile(r"相关搜索|猜你想搜|搜索推荐|搜索发现")
PROMOTION_ENTRY_RE = re.compile(
  r"查看详情|了解更多|立即咨询|立即申请|查看额度|立即开户|立即领取|立即购买|私信咨询|点击下方链接|左下角链接|免费咨询|立即预约|点击咨询|私信获取一对一|私信预约"
)
AD_MARKER_LINE_RE = re.compile(
  r"(?:[）)….\s]|^)(?:广告|赞助|广告推广|推广广告)(?:[\s.…・]*展开[♥♡▾⌄<]*)?$"
)
NEWS_EDU_RE = re.compile(r"央视网|新华社|人民日报|警察|警方|反诈|普法|公诉|量刑|科普|提醒警惕|防骗")


def now_iso() -> str:
  """返回本地 ISO 时间戳（精确到秒）。"""
  return dt.datetime.now().isoformat(timespec="seconds")


def resolve_rules_path() -> Path:
  """定位可用的原始规则 JSON。"""
  for path in RULES_CANDIDATES:
    if path.is_file():
      return path
  raise FileNotFoundError(f"未找到原始规则文件，已检查：{RULES_CANDIDATES}")


def load_rules() -> dict[str, Any]:
  """读取原始规则 JSON。"""
  return json.loads(resolve_rules_path().read_text(encoding="utf-8"))


def tag_keywords(tag: str, item_id: str = "1-1") -> list[str]:
  """读取指定账号标签在当前监测项下的完整关键词列表。"""
  groups = load_rules()["account_groups"]
  group = next((g for g in groups if g["id"] == tag), None)
  if group is None or item_id not in group["related_items"]:
    raise ValueError(f"账号标签 {tag} 不适用于 {item_id}")
  return [w.strip() for w in re.split(r"[、，,；;\n]+", group["keywords_raw"]) if w.strip()]


def parse_feed_text(text: str, tag_words: list[str]) -> dict[str, Any]:
  """解析信息流画面 OCR 文本。

  已确认收录规则：
  只要命中标签词或金融类别关键字，无论是否存在“广告”字样，全部收录；
  系统“相关搜索”“猜你想搜”等提示单独剥离到 system_hints，不作为作者文案命中依据。
  """
  content_lines: list[str] = []
  system_hints: list[str] = []
  for raw_line in text.splitlines():
    line = raw_line.strip()
    if not line:
      continue
    if SYSTEM_HINT_RE.search(line):
      system_hints.append(line)
      continue
    content_lines.append(line)

  content = "\n".join(content_lines)
  if not content.strip():
    return {
      "hit": False,
      "ad": "未知",
      "keywords": [],
      "category": "",
      "content": "",
      "system_hints": system_hints,
      "content_nature": "",
      "promotion_entry": False,
    }

  has_ad = any(
    line in ("广告", "赞助", "广告推广", "推广广告") or bool(AD_MARKER_LINE_RE.search(line))
    for line in content_lines
  )
  ad_marker = "有" if has_ad else "无"

  lowered = content.lower()
  category_terms = [
    (category, term)
    for category, words in CATEGORIES.items()
    for term in words
    if term.lower() in lowered
  ]
  tag_hits = [word for word in tag_words if word in content]
  categories = list(dict.fromkeys(cat for cat, _ in category_terms))
  cat_words = [term for _, term in category_terms]
  keywords = list(dict.fromkeys(tag_hits + cat_words))
  promotion_entry = bool(PROMOTION_ENTRY_RE.search(content))

  # 只要命中标签词或金融类别关键字，无论是否有广告标识均收录；排除非金融纯广告误收
  hit = bool(tag_hits or cat_words)

  if has_ad:
    content_nature = "付费广告"
  elif promotion_entry and hit:
    content_nature = "疑似营销推广"
  elif hit and NEWS_EDU_RE.search(content):
    content_nature = "新闻/科普/反诈内容"
  elif hit:
    content_nature = "未标广告命中内容"
  else:
    content_nature = ""

  return {
    "hit": hit,
    "ad": ad_marker,
    "keywords": keywords,
    "category": "、".join(categories) or ("借贷相关" if tag_hits else ""),
    "content": content,
    "system_hints": system_hints,
    "content_nature": content_nature,
    "promotion_entry": promotion_entry,
  }


def make_evidence_id(platform: str, date_str: str, tag: str, seq: int, session_tag: str = "") -> str:
  """生成跨平台/会话唯一的证据编号，如 DY-20261228-162822-K1-0001。"""
  code = PLATFORM_CODES.get(platform, "XX")
  compact_date = date_str.replace("-", "")[:8]
  if session_tag:
    return f"{code}-{compact_date}-{session_tag}-{tag}-{seq:04d}"
  return f"{code}-{compact_date}-{tag}-{seq:04d}"


def item_deliverable_dir(base_dir: Path, period_str: str) -> Path:
  """返回 1-1 合并交付目录路径。"""
  return base_dir / f"金融产品网络营销监测_{period_str}" / "01_重点平台监测" / "1-1 信息流广告"
