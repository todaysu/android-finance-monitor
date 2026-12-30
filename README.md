# android-finance-monitor

安卓真机 **1-1 信息流广告** 金融产品网络营销监测 Agent Skill 与核心采集脚本（支持抖音、今日头条、百度、小红书、B站）。

## 目录结构

```text
android-finance-monitor/
├── SKILL.md                      # Agent Skill 主手册（渐进式披露）
├── references/
│   └── troubleshooting.md        # 9 条已实测根治的真机排错表与模型选型依据
├── scripts/
│   ├── monitor.py                # 统一入口（预检/采集/后台转写/合并验收）
│   ├── warmup.py                 # 五平台 K1 全量 33 词正向养号
│   ├── collector.py              # 前台推荐流实时采集器
│   ├── device.py                 # ADB、Vision OCR、无障碍双拦截与防偏离封装
│   ├── processor.py              # 并行 FFmpeg 切片与 whisper-cpp Metal GPU 转写
│   ├── merger.py                 # 跨会话/跨平台 7 Sheet 28 列合并与 5 项验收
│   ├── config.py                 # 表头定义、关键词分类与证据编号规则
│   └── ocr_vision.swift          # macOS 本地 Apple Vision OCR 源码
├── requirements.txt
└── .gitignore
```

## 环境与依赖安装（macOS Apple Silicon 推荐）

1. **系统工具**（含 `whisper-cpp` Metal GPU 加速）：
   ```sh
   brew install android-platform-tools scrcpy ffmpeg whisper-cpp
   ```
2. **Python 虚拟环境与依赖**：
   ```sh
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```
3. **编译本地 Apple Vision OCR**（准确模式，禁用 `--fast`）：
   ```sh
   swiftc -O scripts/ocr_vision.swift -o ocr_vision
   ```
4. **下载 Whisper 量化模型**（不随仓库提交大体积二进制）：
   - 下载 `ggml-large-v3-turbo-q5_0.bin`（约 547 MB）并放入项目的 `demo_monitor/models/` 目录。

## 快速使用

```sh
# 1. 环境预检
.venv/bin/python scripts/monitor.py --doctor

# 2. 正向养号（独立归档，不计入 1-1 报表）
.venv/bin/python scripts/warmup.py \
  --platform 抖音 --serial <DEVICE_SERIAL> --tag K1 \
  --account-label "K1-Android" --dwell-per-word 5.0 --period YYYY-MM-DD

# 3. 正式采集 + 并行切片 + Metal GPU 转写 + 自动合并验收
.venv/bin/python scripts/monitor.py \
  --mode all --platform 抖音 --serial <DEVICE_SERIAL> --seconds 900 \
  --tag K1 --account-label "K1-Android" --region "深圳(待核验)" \
  --dwell 2.0 --max-video-wait 35 --period YYYY-MM-DD
```

更多五平台差异化策略、验收规范与排错细节请阅读 [SKILL.md](./SKILL.md) 与 [references/troubleshooting.md](./references/troubleshooting.md)。
