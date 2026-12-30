# 真机排错速查与模型选型依据

## 1. 9 条已实测根治的真机坑（禁止回退）
| 踩坑现象 | 根因 | 根治方案 |
|---|---|---|
| 滑入评论区反复抓取 | `is_douyin_feed()` 裸匹配 `"推荐"`，被 `相关推荐` 误判 | 黑名单排除 `相关推荐`/`评论\d+`/`有爱评论` 等，仅匹配独立词“推荐”或首页多标签 |
| 弹出长按/投屏浮层并二次命中 | `380ms` 上滑偶发触发长按菜单，遮挡文案绕过防重 | `swipe()` 改 `180ms`；黑名单排除 `不感兴趣`/`清屏播放`/`电脑/Pad打开`/`定时关闭`/`自动连播` |
| 同一视频因 OCR 抖动重复录 | 精确字符串指纹拦不住 `@/＠`、`雅总/雅忘` 等抖动 | 改用 `difflib.SequenceMatcher` 模糊相似度 ≥ `0.72` 防重 |
| 图文/文字帖漏网或误杀推广视频 | 灰底 `❏图文` 被 OCR 错认成 `口底文`；宽泛 `image_mode` 误伤广告 | OCR + 无障碍下半区短标签精准双拦截，商业广告与推广组件加白名单保护 |
| `…广告 展开` 漏判为无广告 | `AD_MARKER_LINE_RE` 写死“广告”必须在行尾 | 放宽正则兼容同行末尾紧跟 `展开` 的广告标识 |
| 最后一帧扫不到 `@账号名` | 播完瞬间文字消失，J/M 列留空 | `capture_profile()` 未命中时自动回退初筛帧 `@账号名` 坐标（兼容全半角） |
| 单张图 OCR 超时终止整轮 | `ocr_vision` 偶发卡住 45s 直接抛异常退出 | `snap()` 捕获二次超时后返回安全空结构并计数，不中断采集 |
| Mac Excel/WPS 打不开相对链接 | `xlsxwriter` 写入反斜杠 `\` | `_normalize_xlsx_rels()` 规范化 `xl/worksheets/_rels/*.rels` 为正斜杠 `/` |
| 养号后无法退回首页推荐流 | 33 词 Deep Link 叠加多层搜索页任务栈 | 养号结束用 `am force-stop <pkg>` + `monkey` 干净重启 |

## 2. 速度与模型选型依据
- **语音转写**：必须用 Mac Apple Silicon（M 系列）Metal GPU 加速 `whisper-cpp`（`/opt/homebrew/bin/whisper-cli`）+ `demo_monitor/models/ggml-large-v3-turbo-q5_0.bin`（547 MB）+ FFmpeg `loudnorm=I=-16:TP=-1.5:LRA=11`（解决内录低音量幻觉）。以 M1 为例实测：6 条约 8.5 分钟音频总计仅 71–87 秒；禁用 Python `whisper --fp16 False` 纯 CPU（单条 3 分钟视频需约 11.5 分钟）。
- **OCR**：本地 Apple Vision 准确模式（`fast_ocr=False`，约 0.57 秒/张）；禁用 `--fast`（中文严重乱码）。
- **播放与切片**：轻量 `snap_progress_only`（省 ~0.6 秒/次）+ 3 线程并行 FFmpeg 切片。
- **AI 对话模型调度**：日常采集/合并/验收/更新台账用轻量快速模型（Flash / 中等执行模型），复杂排错与架构调整用强推理模型。
