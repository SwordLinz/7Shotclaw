---
name: story-to-video
description: >-
  故事文本到视频的全自动流水线。调用 OpenRouter LLM 分析故事并拆分分镜脚本，
  通过 ArtsMCP NanoBanana API 生成分镜画面，LLM 编写视频生成提示词，图生视频 API 输出片段，
  ffmpeg 统一规格后拼接成片。脚本仅在本机生成文件并在 stdout 输出 MEDIA: 路径；
  飞书投递由 OpenClaw Agent（消息/附件通道）完成，脚本不直连飞书。
  触发场景：用户发来故事/剧本并要求生成视频、分镜、一键成片、story to video。
---

# 故事到视频全自动流水线

从一段故事文本出发：**分析拆镜 → 分镜图 → 视频提示词 → 图生视频 → ffmpeg 拼接**。脚本**只负责产出文件**；将图片/视频发给飞书由 **Agent 使用 OpenClaw 既有能力**完成，**本脚本不实现飞书 token / 上传 API**。

## 凭证与安全（P0）

- **必须**通过环境变量提供密钥，**禁止**在源码或命令行中硬编码 API Key / Secret。
- 缺失时进程**立即退出**（退出码 2），并打印明确错误；**不会**使用任何内置默认密钥。

| 变量 | 何时必需 |
|------|-----------|
| `OPENROUTER_API_KEY` | 始终（分镜与视频提示词 LLM） |
| `ARTSMCP_API_KEY` | 始终（分镜图） |
| `VIDEO_API_KEY` | 需要执行图生视频及以后阶段时 |
| `VIDEO_API_BASE` | 同上（图生视频 API 根 URL，无尾斜杠也可） |

可选：`OPENROUTER_BASE`、`ARTSMCP_BASE`（默认分别为 OpenRouter 与 ArtsMCP 官方地址）、`OPENROUTER_MODEL`、`IMAGE_MODEL`、`VIDEO_MODEL`、拼接参数 `STV_CONCAT_WIDTH` / `STV_CONCAT_HEIGHT` / `STV_CONCAT_FPS` / `STV_CONCAT_CRF`、`STV_IMAGE_WORKERS`（默认 3）。

**仅生成分镜图、不要求视频 API**：使用 `--images-only` 或 `--stop-at images`（或 `--stop-at storyboard` 停在 JSON）。

**缺少视频配置却希望全流程成片**：进程在启动校验阶段即失败，并提示设置 `VIDEO_*` 或改用 `--images-only`（不再静默跳过视频阶段）。

## 脚本位置（避免写死本机绝对路径）

本 Skill 目录下的脚本路径为：

- `skills/story-to-video/story_to_video.py`（相对于 OpenClaw 用户配置根目录 `~/.openclaw`）

将工作目录设为 OpenClaw 根时：

```bash
python skills/story-to-video/story_to_video.py --story "……"
```

从任意目录调用时，可用 Python 解析 `__file__`（由本仓库内包装脚本或你自己的一行 wrapper 完成），**不要**在文档中写死 `C:\Users\...`。

## 流水线概览

```
故事文本
  → 阶段1 OpenRouter：storyboard.json
  → 阶段2 ArtsMCP：panel_*.png（并发，默认 3 worker）
  → 阶段3 OpenRouter：video_prompts.json
  → 阶段4 视频 API：clip_*.mp4（先全部提交 task，再统一轮询）
  → 阶段5 ffmpeg：每段统一分辨率/帧率/编码后再 concat → final.mp4
```

stdout：`MEDIA:<绝对路径>`（分镜图与成片）。进展与错误写入 stderr。

## 调用示例

```bash
# 在 ~/.openclaw 下（已 export 所需环境变量）
python skills/story-to-video/story_to_video.py --story "雨夜，少女独自走在空旷的街道上……"

# 只要分镜图（不要求 VIDEO_API_*）
python skills/story-to-video/story_to_video.py --story "……" --images-only

# 仅输出分镜 JSON
python skills/story-to-video/story_to_video.py --story-file ./story.txt --stop-at storyboard
```

## 参数

| 参数 | 说明 |
|------|------|
| `--story` / `--story-file` | 二选一 |
| `--style` | 画风/质感前缀 |
| `--ratio` | `16:9` / `9:16` / `1:1` |
| `--panels` | 分镜数量上限 |
| `--stop-at` | `storyboard` / `images` / `videos`（在对应阶段后停止） |
| `--images-only` | 等同只跑到分镜图；不调用图生视频 |
| `--output` | 输出根目录（默认 `~/.openclaw/media/story-to-video/`） |
| `--timeout` | 单段视频轮询预算相关（秒） |
| `--image-model` / `--video-model` / `--llm-model` | 覆盖默认模型名 |
| `--dry-run` | 仅打印计划，不调用 API（仍会提示缺省密钥） |

## Agent 行为约定（与飞书）

1. 用 `exec` 运行脚本；从 stdout 读取 **真实** `MEDIA:` 行，用 OpenClaw 对飞书的既有投递方式发给用户（**不要**在脚本中配置 `FEISHU_APP_*`）。
2. 不要将文档中的示例路径当作磁盘上一定存在。
3. LLM / JSON：脚本已要求「只输出 JSON」、解析失败会**自动请求 LLM 修复一次**；网络错误对 OpenRouter 与 ArtsMCP 请求带**指数退避重试**。
4. 长任务：`exec` 超时建议 ≥ 600 秒。

## 可靠性说明（P1 / P2）

- **ffmpeg**：先逐段 `scale+pad+fps` + `libx264` + 无音轨，再 `concat` 复制封装，避免不同源片段直接 concat 失败。
- **图生视频**：先提交全部 task，再循环轮询未完成项，缩短总等待时间。
- **分镜图**：`ThreadPoolExecutor` 默认最多 3 路并发。

## 参考

- 提示词调优：[references/prompt-templates.md](references/prompt-templates.md)
