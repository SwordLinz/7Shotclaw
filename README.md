# 7Shotclaw

OpenClaw 技能备份仓库。

## `skills/story-to-video`

故事文本 → 分镜 → 图片 → 图生视频 → ffmpeg 拼接成片；脚本仅在本机产出文件并通过 stdout 输出 `MEDIA:` 路径，飞书投递由 OpenClaw Agent 完成。

详见：[skills/story-to-video/SKILL.md](skills/story-to-video/SKILL.md)

### 依赖

- Python 3.10+
- 环境变量与参数说明见 `SKILL.md` 与 `story_to_video.py` 顶部注释。
