# 7Shotclaw

OpenClaw 技能备份仓库。

## `skills/story-to-video`

故事文本 → 分镜 → 图片 → 图生视频 → ffmpeg 拼接成片；脚本仅在本机产出文件并通过 stdout 输出 `MEDIA:` 路径，飞书投递由 OpenClaw Agent 完成。

详见：[skills/story-to-video/SKILL.md](skills/story-to-video/SKILL.md)

### 依赖

- Python 3.10+
- 环境变量与参数说明见 `SKILL.md` 与 `story_to_video.py` 顶部注释。

## `skills/wacoo_seedance_2_volcengine`

Wacoo 内 **火山方舟 Doubao Seedance 2.0 / 2.0 Fast**（图生视频）接入与异步轮询说明：HTTP 任务 API、`niuniu` 与 `ark` 两套 Key、`ARK:VIDEO:` **externalId** 约定、常见 404 / 403 排错。

- 解压即用：目录 [skills/wacoo_seedance_2_volcengine/](skills/wacoo_seedance_2_volcengine/)（含 `SKILL.md`）
- 压缩包：[skills/wacoo_seedance_2_volcengine.zip](skills/wacoo_seedance_2_volcengine.zip)（顶层文件夹名与 OpenClaw `name` 一致：`wacoo_seedance_2_volcengine`）

源码与 Wacoo 主仓库同步时，可更新 `contrib/openclaw/wacoo_seedance_2_volcengine` 后重新打包。
