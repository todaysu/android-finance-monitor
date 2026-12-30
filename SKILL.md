---
name: android-finance-monitor
description: >-
  执行、养号、重转写、合并验收与排查 1-1 金融产品网络营销监测安卓真机采集任务（抖音、今日头条、百度、小红书、B站）。
  Use whenever running 1-1 collection, K1 33-keyword warmup, Whisper transcription,
  multi-platform workbook merging, or troubleshooting vivo X50 feed/OCR/ad-marker issues.
---

# 安卓真机 1-1 金融产品网络营销监测操作手册

## 1. 环境与设备
- Python 环境：`demo_monitor/.venv/bin/python`
- 设备：安卓真机（`<DEVICE_SERIAL>`，Android 11+，支持应用内录；实测参考 vivo X50 Android 13）
- 入口脚本：[scripts/monitor.py](./scripts/monitor.py)（采集/转写/合并）、[scripts/warmup.py](./scripts/warmup.py)（五平台养号）、[scripts/ocr_vision.swift](./scripts/ocr_vision.swift)（本地 Apple Vision OCR 源码）
- 平台包名：抖音 `com.ss.android.ugc.aweme`、今日头条 `com.ss.android.article.news`、百度 `com.baidu.searchbox`、小红书 `com.xingin.xhs`、B站 `tv.danmaku.bili`
- 硬件加速：语音转写优先使用 Mac Apple Silicon（M 系列）Metal GPU 加速的 `whisper-cpp`（`ggml-large-v3-turbo-q5_0.bin`）+ FFmpeg `loudnorm`，禁用纯 CPU `whisper --fp16 False`；OCR 使用本地 Apple Vision 准确模式（禁用 `--fast`）。

## 2. 启动前硬件与环境 Checklist
1. 检查 `adb devices -l`：若为空先核查 USB 物理连接，必要时执行 `adb kill-server && adb start-server && adb devices -l`。
2. 检查屏幕与前台：`dumpsys power | grep mWakefulness` 必须为 `Awake`（息屏锁屏时请用户手动解锁，禁止绕过锁屏）。
3. 开启 USB 防息屏：`adb -s <DEVICE_SERIAL> shell svc power stayon usb`。
4. 环境预检：`demo_monitor/.venv/bin/python demo_monitor/android/monitor.py --doctor`。
5. 打包/重合并前检查是否存有临时锁文件 `.~1-1 信息流广告_*.xlsx`（提醒关闭 Excel/WPS）。

## 3. 五平台差异化执行策略
| 平台 | 信息流形态 | 采集策略 |
|---|---|---|
| 抖音 | 全屏单视频流 | 启用文字/图文 OCR + 无障碍双拦截（带广告/推广组件白名单保护）；首次回绕确认完整一轮；无进度条上限 35s；初筛帧 `@账号名` 兜底进主页 |
| 今日头条 / 百度 / 小红书 / B站 | 卡片 / 笔记列表流 | 不套用抖音图文跳过规则；命中后点击关键词所在区域进详情页留证 `detail_original.png` 并录屏供后台切片转写；未登录平台受阻时如实记录并自动继续下一平台 |

## 4. 标准 4 步工作流
1. **正向养号（独立归档，不混入 1-1 报表）**：
   ```sh
   demo_monitor/.venv/bin/python demo_monitor/android/warmup.py \
     --platform <平台> --serial <DEVICE_SERIAL> --tag K1 \
     --account-label "K1-Android" --dwell-per-word 5.0 --period YYYY-MM-DD
   ```
   遍历 K1 全部 33 词；结束自动 `am force-stop` + `monkey` 干净重启回到首页推荐流。
2. **正式采集 + 后台切片转写 + 自动合并**：
   ```sh
   demo_monitor/.venv/bin/python demo_monitor/android/monitor.py \
     --mode all --platform <平台> --serial <DEVICE_SERIAL> --seconds 900 \
     --tag K1 --account-label "K1-Android" --region "深圳(待核验)" \
     --dwell 2.0 --max-video-wait 35 --period YYYY-MM-DD
   ```
   长任务必须设置 `NotificationTimeoutSeconds`（建议 600–900s）定期同步进度，**禁止循环轮询或 sleep**。
3. **单独重转写**：
   `demo_monitor/.venv/bin/python demo_monitor/android/monitor.py --mode process --session-dir <会话目录> --retranscribe`
4. **验收、精洗与按日期交付**：
   - 运行 `--mode merge --period YYYY-MM-DD`，确认 `verify.passed == true`、`errors == []`；
   - 核查命中记录无评论区/浮层/重复抓取（需精洗时先备份 `manifest.raw_backup.json`，原证据目录不删）；
   - 确认所有文件与目录均带 `YYYY-MM-DD` 日期，对外打包排除 `_历史调试试采归档/` 与临时锁文件；
   - 汇报必须含真实一手指标（有效时长、浏览数、每分钟浏览数、命中/广告数、音轨率、转写率、完整视频率、主体/IP/落地页/原链接获取率、重试/异常次数）。

## 5. 按需参考
遇到评论区误判、长按浮层、图文漏网/误杀、OCR 超时、模型速度选型或 Excel 链接打不开等问题时，读取 [references/troubleshooting.md](./references/troubleshooting.md)。
