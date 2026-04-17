#!/usr/bin/env python3
"""story_to_video.py — 故事 → 分镜 → 图片 → 视频 → 成片（仅产出文件；投递由 OpenClaw Agent 处理）

必需环境变量:
  OPENROUTER_API_KEY — OpenRouter
  ARTSMCP_API_KEY    — ArtsMCP 图像 API

全流程（含图生视频）还需:
  VIDEO_API_KEY, VIDEO_API_BASE — 视频生成 API；缺失时请使用 --images-only

用法:
  python story_to_video.py --story "故事文本..."
  python story_to_video.py --story-file story.txt --images-only
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

# ── 路径（供 SKILL 文档相对定位）────────────────────────────────────────
SKILL_DIR = os.path.dirname(os.path.abspath(__file__))

# ── 从环境变量读取的配置（禁止硬编码密钥）────────────────────────────────

OPENROUTER_BASE = os.environ.get("OPENROUTER_BASE", "https://openrouter.ai/api/v1").rstrip("/")
ARTSMCP_BASE = os.environ.get("ARTSMCP_BASE", "https://api.artsmcp.com").rstrip("/")

DEFAULT_LLM_MODEL = os.environ.get("OPENROUTER_MODEL", "xiaomi/mimo-v2-pro")
DEFAULT_IMAGE_MODEL = os.environ.get("IMAGE_MODEL", "nano-banana-2")
DEFAULT_VIDEO_MODEL = os.environ.get("VIDEO_MODEL", "seedream-1.5-pro")

OUTPUT_ROOT = os.path.join(os.path.expanduser("~"), ".openclaw", "media", "story-to-video")

# 拼接前统一规格（可通过环境变量覆盖）
CONCAT_WIDTH = int(os.environ.get("STV_CONCAT_WIDTH", "1920"))
CONCAT_HEIGHT = int(os.environ.get("STV_CONCAT_HEIGHT", "1080"))
CONCAT_FPS = int(os.environ.get("STV_CONCAT_FPS", "24"))
CONCAT_CRF = os.environ.get("STV_CONCAT_CRF", "23")

IMAGE_WORKERS = int(os.environ.get("STV_IMAGE_WORKERS", "1"))
LLM_RETRIES = 3
HTTP_RETRIES = int(os.environ.get("STV_HTTP_RETRIES", "5"))


def log(msg: str) -> None:
    print(f"[story-to-video] {msg}", file=sys.stderr, flush=True)


def die(msg: str, code: int = 2) -> None:
    log(f"ERROR: {msg}")
    sys.exit(code)


def _require_env(name: str) -> str:
    v = (os.environ.get(name) or "").strip()
    if not v:
        die(
            f"缺少环境变量 {name}。请在使用前 export（或写入系统/会话环境），"
            "切勿在源码中写死密钥。"
        )
    return v


# ── HTTP 与重试 ───────────────────────────────────────────────────────────

def _should_retry(e: BaseException) -> bool:
    if isinstance(e, urllib.error.HTTPError):
        return e.code == 429 or e.code >= 500
    return isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError, OSError))


def urlopen_with_retry(
    req: urllib.request.Request,
    *,
    timeout: float,
    retries: int = HTTP_RETRIES,
    label: str = "HTTP",
) -> bytes:
    delay = 3.0
    last: BaseException | None = None
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            # 尊重 Retry-After 头
            retry_after = e.headers.get("Retry-After")
            if retry_after:
                try:
                    delay = max(delay, float(retry_after))
                except ValueError:
                    pass
            if e.code == 429:
                delay = max(delay, 5.0 * attempt)
            if attempt < retries and _should_retry(e):
                log(f"{label} 第 {attempt} 次失败（将重试）: {e}，{delay:.0f}s 后重试")
                time.sleep(delay)
                delay *= 2.0
                continue
            raise
        except Exception as e:
            last = e
            if attempt < retries and _should_retry(e):
                log(f"{label} 第 {attempt} 次失败（将重试）: {e}，{delay:.0f}s 后重试")
                time.sleep(delay)
                delay *= 2.0
                continue
            raise
    assert last is not None
    raise last


# ── LLM (OpenRouter)，带重试 + JSON 修复 ────────────────────────────────────

def llm_call(
    prompt: str,
    system: str = "",
    model: str = DEFAULT_LLM_MODEL,
    api_key: str = "",
    max_tokens: int = 8192,
    temperature: float = 0.7,
    timeout: int = 120,
) -> str:
    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{OPENROUTER_BASE}/chat/completions",
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )

    delay = 1.0
    last: BaseException | None = None
    for attempt in range(1, LLM_RETRIES + 1):
        try:
            raw = urlopen_with_retry(req, timeout=timeout, label="OpenRouter")
            result = json.loads(raw.decode("utf-8"))
            return result["choices"][0]["message"]["content"]
        except Exception as e:
            last = e
            if attempt < LLM_RETRIES and _should_retry(e):
                log(f"LLM 第 {attempt} 次失败: {e}，{delay:.0f}s 后重试")
                time.sleep(delay)
                delay *= 2.0
                continue
            raise
    assert last is not None
    raise last


def extract_json(text: str) -> dict | list | None:
    """从 LLM 输出中尽力解析 JSON；支持裸 JSON、markdown 代码块、首尾杂质。"""
    if not text or not text.strip():
        return None
    t = text.strip()
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)\s*```", t):
        inner = m.group(1).strip()
        for cand in (inner,):
            try:
                return json.loads(cand)
            except json.JSONDecodeError:
                pass
    for cand in (t,):
        try:
            return json.loads(cand)
        except json.JSONDecodeError:
            pass
    for open_c, close_c in (("{", "}"), ("[", "]")):
        start = t.find(open_c)
        end = t.rfind(close_c) + 1
        if start >= 0 and end > start:
            try:
                return json.loads(t[start:end])
            except json.JSONDecodeError:
                pass
    return None


def llm_repair_json(
    bad_text: str,
    err_msg: str,
    expect: str,
    api_key: str,
    model: str,
) -> str:
    """解析失败时让模型只输出合法 JSON。"""
    system = (
        "你是 JSON 修复助手。用户给你的内容无法被解析为合法 JSON。"
        "请只输出一个完整、可被 json.loads 解析的 JSON，不要 markdown，不要解释，不要其它文字。"
    )
    user = f"""期望格式说明: {expect}

解析错误: {err_msg}

以下为不可解析的原文（请修正为合法 JSON，保留语义）:

{bad_text[:12000]}
"""
    return llm_call(user, system=system, model=model, api_key=api_key, max_tokens=8192)


def parse_json_with_repair(
    raw: str,
    api_key: str,
    model: str,
    expect_description: str,
) -> dict | list:
    """先 extract_json，失败则调用 LLM 修复一次再解析。"""
    parsed = extract_json(raw)
    if parsed is not None:
        return parsed
    err = "初次 json.loads 失败"
    log(f"JSON 解析失败，尝试让 LLM 修复… ({expect_description})")
    fixed = llm_repair_json(raw, err, expect_description, api_key=api_key, model=model)
    parsed2 = extract_json(fixed)
    if parsed2 is None:
        log(f"修复后仍无法解析。修复输出前 2000 字:\n{fixed[:2000]}")
        die(f"无法从 LLM 得到合法 JSON（{expect_description}）")
    return parsed2


# ── 图像生成 (ArtsMCP) ───────────────────────────────────────────────────

def generate_image(
    prompt: str,
    api_key: str,
    model: str = DEFAULT_IMAGE_MODEL,
    reference_image: str | None = None,
    timeout: int = 300,
) -> list[tuple[bytes, str]]:
    content_parts: list[dict] = []

    if reference_image and os.path.isfile(reference_image):
        with open(reference_image, "rb") as f:
            img_b64 = base64.b64encode(f.read()).decode("utf-8")
        ext = os.path.splitext(reference_image)[1].lower().lstrip(".")
        mime_map = {
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "webp": "image/webp",
            "gif": "image/gif",
        }
        mime = mime_map.get(ext, "image/png")
        content_parts.append(
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{img_b64}"}}
        )

    content_parts.append({"type": "text", "text": prompt})

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": content_parts}],
        "stream": False,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{ARTSMCP_BASE}/v1/chat/completions",
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    raw = urlopen_with_retry(req, timeout=timeout, label="ArtsMCP")
    result = json.loads(raw.decode("utf-8"))

    images: list[tuple[bytes, str]] = []
    for choice in result.get("choices", []):
        msg_content = choice.get("message", {}).get("content", "")
        if isinstance(msg_content, list):
            for part in msg_content:
                if part.get("type") == "image_url":
                    img_url = part["image_url"]["url"]
                    if img_url.startswith("data:"):
                        header, b64data = img_url.split(",", 1)
                        img_mime = header.split(":")[1].split(";")[0]
                        images.append((base64.b64decode(b64data), img_mime))
        elif isinstance(msg_content, str):
            matches = re.findall(r"!\[.*?\]\(data:([^;]+);base64,([^)]+)\)", msg_content)
            for img_mime, b64data in matches:
                images.append((base64.b64decode(b64data), img_mime))
    return images


def save_image(img_bytes: bytes, mime: str, output_dir: str, name: str) -> str:
    ext_map = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}
    ext = ext_map.get(mime, ".png")
    path = os.path.join(output_dir, f"{name}{ext}")
    with open(path, "wb") as f:
        f.write(img_bytes)
    return path


# ── 视频 API ─────────────────────────────────────────────────────────────

def _is_doubao(base_url: str) -> bool:
    """检测是否为豆包 (火山引擎) API。"""
    return "volces" in base_url or "doubao" in base_url


def _use_contents_api(base_url: str) -> bool:
    """检测是否使用 /contents/generations/tasks 格式（直接用模型名而非 endpoint）。"""
    # 通过环境变量控制，默认为 True（使用新格式）
    return os.environ.get("USE_CONTENTS_API", "1") == "1"


def _doubao_extract_video(result: dict) -> str | None:
    """从豆包 API 响应中提取视频 URL。"""
    # chat completions 格式: choices[0].message.content (可能含视频 URL)
    choices = result.get("choices", [])
    if choices:
        msg = choices[0].get("message", {})
        content = msg.get("content", "")
        # content 可能是字符串（含视频 URL）或数组
        if isinstance(content, str):
            # 尝试从文本中提取视频 URL
            urls = re.findall(r'https?://\S+?\.(?:mp4|mov|webm|avi)', content)
            if urls:
                return urls[0]
            # 也可能直接返回视频的 base64 或 URL
            if content.startswith("http") and (".mp4" in content or "video" in content):
                return content
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, dict):
                    if item.get("type") == "video_url":
                        vu = item.get("video_url", {})
                        if isinstance(vu, dict):
                            return vu.get("url")
                        elif isinstance(vu, str):
                            return vu
                    if item.get("type") == "image_url":
                        # 有些接口用 image_url 返回视频
                        pass
    # 其他格式
    return (
        result.get("video_url")
        or result.get("output", {}).get("video_url")
        or result.get("data", {}).get("video_url")
    )


def submit_video_task(
    image_path: str,
    prompt: str,
    api_key: str,
    base_url: str,
    model: str = DEFAULT_VIDEO_MODEL,
    timeout: int = 120,
) -> str | None:
    with open(image_path, "rb") as f:
        img_b64 = base64.b64encode(f.read()).decode("utf-8")

    img_data_url = f"data:image/png;base64,{img_b64}"

    # 使用 /contents/generations/tasks 格式（直接用模型名）
    if _use_contents_api(base_url):
        payload = {
            "model": model,
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": img_data_url}},
            ],
        }
        url = base_url.rstrip("/") + "/contents/generations/tasks"
    elif _is_doubao(base_url):
        # 旧格式: chat completions（需要 endpoint ID）
        payload = {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": img_data_url}},
                        {"type": "text", "text": f"根据这张图片生成一段视频: {prompt}"},
                    ],
                }
            ],
        }
        url = base_url.rstrip("/") + "/chat/completions"
    else:
        # ── 原始格式: /v1/video/generations ──
        payload = {
            "model": model,
            "input": {
                "image": img_data_url,
                "prompt": prompt,
            },
        }
        url = base_url.rstrip("/") + "/v1/video/generations"

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        raw = urlopen_with_retry(req, timeout=timeout, label="video-submit")
        result = json.loads(raw.decode("utf-8"))
        log(f"视频API响应: {json.dumps(result, ensure_ascii=False)[:500]}")

        # 尝试提取 task_id（/contents API 格式: result["id"]）
        tid = result.get("task_id") or result.get("id") or result.get("data", {}).get("task_id")
        if tid:
            return tid

        # 旧格式: 豆包可能同步返回视频 URL
        video_url = _doubao_extract_video(result)
        if video_url:
            return f"__sync__:{video_url}"

        log(f"无法从响应中提取 task_id 或 video_url: {result}")
        return None
    except Exception as e:
        log(f"视频任务提交失败: {e}")
        return None


def poll_video_task_once(
    task_id: str,
    api_key: str,
    base_url: str,
) -> tuple[str, str | None]:
    """返回 (status, video_url_or_None)。status 为小写字符串。"""
    # 豆包同步模式: task_id 带 __sync__ 前缀，直接返回视频 URL
    if task_id.startswith("__sync__:"):
        return ("succeeded", task_id[len("__sync__:"):])

    # 使用 /contents API 格式
    if _use_contents_api(base_url):
        url = base_url.rstrip("/") + f"/contents/generations/tasks/{task_id}"
        req = urllib.request.Request(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
        )
    elif _is_doubao(base_url):
        # 旧格式: chat completions
        url = base_url.rstrip("/") + "/chat/completions"
        payload = {
            "model": "query",
            "messages": [{"role": "user", "content": f"查询视频生成任务 {task_id} 的状态"}],
            "task_id": task_id,
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
        )
    else:
        # 原始格式
        url = base_url.rstrip("/") + f"/v1/video/generations/{task_id}"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}"})

    try:
        raw = urlopen_with_retry(req, timeout=60, label="video-poll")
        result = json.loads(raw.decode("utf-8"))
    except Exception as e:
        return ("error", None)

    # /contents API 格式: result["status"], result["content"]["video_url"]
    if _use_contents_api(base_url):
        status = (result.get("status") or "").lower()
        if status in ("succeeded", "completed", "success", "done"):
            video_url = result.get("content", {}).get("video_url")
            return (status, video_url)
        if status in ("failed", "error", "cancelled"):
            log(f"视频任务 {task_id} 失败: {result}")
            return (status, None)
        return (status or "running", None)

    # 旧格式
    status = (result.get("status") or result.get("data", {}).get("status", "")).lower()
    if status in ("succeeded", "completed", "success", "done"):
        video_url = (
            result.get("video_url")
            or result.get("output", {}).get("video_url")
            or result.get("data", {}).get("video_url")
        )
        return (status, video_url)
    if status in ("failed", "error", "cancelled"):
        log(f"视频任务 {task_id} 失败: {result}")
        return (status, None)
    return (status or "running", None)


def download_file(url: str, output_path: str, timeout: int = 120) -> bool:
    delay = 1.0
    last: BaseException | None = None
    for attempt in range(1, HTTP_RETRIES + 1):
        try:
            req = urllib.request.Request(url)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                with open(output_path, "wb") as f:
                    while True:
                        chunk = r.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
            return True
        except Exception as e:
            last = e
            if attempt < HTTP_RETRIES and _should_retry(e):
                log(f"下载重试 {attempt}/{HTTP_RETRIES}: {e}，{delay:.0f}s 后重试")
                time.sleep(delay)
                delay *= 2.0
                continue
            log(f"下载失败 {url}: {e}")
            return False
    assert last is not None
    return False


# ── ffmpeg：统一规格后拼接 ────────────────────────────────────────────────

def _ffmpeg_normalize_clip(
    src: str,
    dst: str,
    width: int,
    height: int,
    fps: int,
    crf: str,
) -> bool:
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps}"
    )
    r = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            src,
            "-vf",
            vf,
            "-r",
            str(fps),
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-an",
            dst,
        ],
        capture_output=True,
        timeout=600,
    )
    if r.returncode != 0:
        log(f"归一化失败 {src}: {r.stderr.decode(errors='replace')[:400]}")
        return False
    return True


def concat_videos_normalized(
    video_paths: list[str],
    output_path: str,
    width: int = CONCAT_WIDTH,
    height: int = CONCAT_HEIGHT,
    fps: int = CONCAT_FPS,
    crf: str = CONCAT_CRF,
) -> bool:
    """先将每段转为统一分辨率/帧率/编码，再 concat demuxer 无损拼接。"""
    valid = [p for p in video_paths if p and os.path.isfile(p)]
    if not valid:
        log("没有视频可拼接")
        return False
    if len(valid) == 1:
        return _ffmpeg_normalize_clip(valid[0], output_path, width, height, fps, crf)

    tdir = tempfile.mkdtemp(prefix="stv_norm_")
    try:
        norm_paths: list[str] = []
        for i, vp in enumerate(valid):
            outp = os.path.join(tdir, f"n_{i:03d}.mp4")
            if not _ffmpeg_normalize_clip(vp, outp, width, height, fps, crf):
                return False
            norm_paths.append(outp)

        list_path = os.path.join(tdir, "concat_list.txt")
        with open(list_path, "w", encoding="utf-8") as f:
            for p in norm_paths:
                f.write(f"file '{p.replace(chr(92), '/')}'\n")

        r = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                list_path,
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                output_path,
            ],
            capture_output=True,
            timeout=300,
        )
        if r.returncode != 0:
            log(f"ffmpeg concat 失败: {r.stderr.decode(errors='replace')[:600]}")
            return False
        return True
    finally:
        try:
            shutil.rmtree(tdir, ignore_errors=True)
        except OSError:
            pass


# ── 阶段实现 ─────────────────────────────────────────────────────────────


def stage1_analyze_story(
    story: str,
    style: str,
    max_panels: int,
    ratio: str,
    llm_model: str,
    api_key: str,
) -> dict:
    log("═══ 阶段 1: 故事分析 & 分镜拆分 ═══")

    system_prompt = (
        "你是一位专业的 AI 分镜师。输出必须是严格 JSON，"
        "不要 markdown 代码块，不要解释，不要任何 JSON 以外的文字。"
    )
    user_prompt = f"""请分析以下故事，提取角色和场景信息，并拆分为不超过 {max_panels} 个分镜 panel。

## 故事文本
{story}

## 要求
- 画面风格: {style}
- 画面比例: {ratio}

## JSON 结构（直接输出此 JSON，根类型为对象）
{{
  "title": "故事标题",
  "characters": [{{"name": "角色名", "appearance": "英文外貌描述", "personality": "性格"}}],
  "locations": [{{"name": "场景名", "description": "英文场景描述"}}],
  "panels": [
    {{
      "panel_index": 0,
      "description": "英文画面描述，含人物外貌",
      "shot_type": "EWS/WS/FS/MS/MCU/CU/ECU",
      "camera_move": "static/push/pull/...",
      "characters": ["角色名"],
      "location": "场景名",
      "dialogue": "中文台词或旁白",
      "duration": 4
    }}
  ]
}}

只输出上述 JSON 对象本身，不要代码块，不要前后说明。"""

    log(f"调用 LLM ({llm_model}) 分析故事...")
    t0 = time.time()
    response = llm_call(user_prompt, system=system_prompt, model=llm_model, api_key=api_key, max_tokens=16384)
    log(f"LLM 响应完成 ({time.time() - t0:.1f}s)")

    storyboard = parse_json_with_repair(
        response,
        api_key=api_key,
        model=llm_model,
        expect_description="根对象为 storyboard，含 title/characters/locations/panels",
    )
    if not isinstance(storyboard, dict):
        die("分镜 JSON 根类型必须是对象")

    panels = storyboard.get("panels", [])
    log(
        f"拆分完成: {len(panels)} 个分镜, "
        f"{len(storyboard.get('characters', []))} 个角色, "
        f"{len(storyboard.get('locations', []))} 个场景"
    )
    return storyboard


def stage2_generate_images(
    storyboard: dict,
    style: str,
    output_dir: str,
    image_model: str,
    artsmcp_key: str,
    timeout: int,
    workers: int,
) -> list[str]:
    log("═══ 阶段 2: 分镜画面生成 ═══")

    panels = storyboard.get("panels", [])
    n = len(panels)
    image_paths: list[str] = [""] * n

    def one(i: int, panel: dict) -> tuple[int, str]:
        desc = panel.get("description", "")
        shot = panel.get("shot_type", "MS")
        prompt = f"{style}, {desc}, {shot} shot, cinematic lighting, high detail, 4K"
        name = f"panel_{i + 1:03d}"
        try:
            t0 = time.time()
            images = generate_image(prompt, api_key=artsmcp_key, model=image_model, timeout=timeout)
            elapsed = time.time() - t0
            if images:
                path = save_image(images[0][0], images[0][1], output_dir, name)
                log(f"  ✓ panel {i + 1}/{n} ({elapsed:.1f}s) {path}")
                print(f"MEDIA:{path}", flush=True)
                return (i, path)
            log(f"  ✗ panel {i + 1}/{n} 未返回图片")
            return (i, "")
        except Exception as e:
            log(f"  ✗ panel {i + 1}/{n} 生成失败: {e}")
            return (i, "")

    with ThreadPoolExecutor(max_workers=min(workers, max(1, n))) as ex:
        futs = [ex.submit(one, i, p) for i, p in enumerate(panels)]
        for fut in as_completed(futs):
            i, path = fut.result()
            image_paths[i] = path

    success = sum(1 for p in image_paths if p)
    log(f"图片生成完成: {success}/{n} 成功")
    return image_paths


def stage3_write_video_prompts(
    storyboard: dict,
    llm_model: str,
    api_key: str,
) -> list[str]:
    log("═══ 阶段 3: 视频提示词编写 ═══")

    panels = storyboard.get("panels", [])
    panels_summary = json.dumps(
        [
            {
                "index": p.get("panel_index", i),
                "description": p.get("description", ""),
                "shot_type": p.get("shot_type", ""),
                "camera_move": p.get("camera_move", ""),
                "duration": p.get("duration", 4),
            }
            for i, p in enumerate(panels)
        ],
        ensure_ascii=False,
        indent=2,
    )

    system_prompt = (
        "你是 AI 视频提示词工程师。只输出 JSON 数组，不要 markdown，不要解释。"
    )
    user_prompt = f"""为每个分镜写一条英文图生视频提示词（约 80-150 词），突出动态与运镜。

## 分镜
{panels_summary}

输出 JSON 数组，元素形如 {{"panel_index": 0, "video_prompt": "..."}}，数组长度与分镜数一致。
只输出 JSON，不要其它文字。"""

    response = llm_call(user_prompt, system=system_prompt, model=llm_model, api_key=api_key, max_tokens=8192)
    prompts_data = parse_json_with_repair(
        response,
        api_key=api_key,
        model=llm_model,
        expect_description="JSON 数组，每项含 panel_index 与 video_prompt",
    )

    video_prompts: list[str] = []
    if isinstance(prompts_data, list):
        by_idx: dict[int, str] = {}
        for item in prompts_data:
            if isinstance(item, dict):
                idx = int(item.get("panel_index", -1))
                by_idx[idx] = str(item.get("video_prompt", ""))
        video_prompts = [by_idx.get(i, "") for i in range(len(panels))]
        for i in range(len(panels)):
            if not video_prompts[i]:
                video_prompts[i] = panels[i].get("description", "")
    else:
        video_prompts = [p.get("description", "") for p in panels]

    log(f"视频提示词: {len(video_prompts)} 条")
    return video_prompts


def stage4_generate_videos(
    image_paths: list[str],
    video_prompts: list[str],
    output_dir: str,
    video_model: str,
    poll_timeout_each: int,
    api_key: str,
    base_url: str,
) -> list[str]:
    log("═══ 阶段 4: 图生视频（先批量提交，再统一轮询）═══")

    n = len(image_paths)
    video_paths: list[str] = [""] * n
    task_ids: list[str | None] = [None] * n

    for i in range(n):
        img_path = image_paths[i] if i < len(image_paths) else ""
        prompt = video_prompts[i] if i < len(video_prompts) else ""
        if not img_path:
            continue
        log(f"  提交视频任务 {i + 1}/{n}...")
        tid = submit_video_task(
            img_path,
            prompt,
            api_key=api_key,
            base_url=base_url,
            model=video_model,
            timeout=120,
        )
        task_ids[i] = tid
        if tid:
            log(f"  → panel {i + 1} task_id={tid}")

    pending: dict[str, int] = {}
    for i, tid in enumerate(task_ids):
        if tid:
            pending[tid] = i

    npend = max(len(pending), 1)
    deadline = time.time() + float(poll_timeout_each) * float(npend + 2)
    interval = 5

    while pending and time.time() < deadline:
        for tid in list(pending.keys()):
            status, url = poll_video_task_once(tid, api_key=api_key, base_url=base_url)
            if status in ("succeeded", "completed", "success", "done") and url:
                idx = pending.pop(tid)
                out_path = os.path.join(output_dir, f"clip_{idx + 1:03d}.mp4")
                if download_file(url, out_path):
                    video_paths[idx] = out_path
                    log(f"  ✓ clip {idx + 1} → {out_path}")
            elif status in ("failed", "error", "cancelled"):
                pending.pop(tid, None)
        if not pending:
            break
        time.sleep(interval)

    if pending:
        log(f"以下任务在时限内未完成: {list(pending.keys())}")

    success = sum(1 for p in video_paths if p)
    log(f"视频生成完成: {success}/{n} 成功")
    return video_paths


def stage5_concat_only(
    video_paths: list[str],
    output_dir: str,
    storyboard: dict,
) -> str | None:
    log("═══ 阶段 5: 拼接（统一编码后 concat）═══")

    valid = [p for p in video_paths if p and os.path.isfile(p)]
    if not valid:
        log("没有可用的视频片段")
        return None

    final_path = os.path.join(output_dir, "final.mp4")
    log(
        f"拼接 {len(valid)} 段 → {final_path} "
        f"({CONCAT_WIDTH}x{CONCAT_HEIGHT} @ {CONCAT_FPS}fps)"
    )
    if concat_videos_normalized(valid, final_path):
        log(f"✓ 成片: {final_path}")
        print(f"MEDIA:{final_path}", flush=True)
        return final_path
    return None


# ── 启动校验 ─────────────────────────────────────────────────────────────


def validate_startup(
    *,
    images_only: bool,
    stop_at: str,
    dry_run: bool,
) -> tuple[str, str, str, str]:
    """返回 (openrouter_key, artsmcp_key, video_key, video_base)。"""
    if dry_run:
        ork = os.environ.get("OPENROUTER_API_KEY", "").strip()
        ark = os.environ.get("ARTSMCP_API_KEY", "").strip()
        vk = os.environ.get("VIDEO_API_KEY", "").strip()
        vb = os.environ.get("VIDEO_API_BASE", "").strip()
        if not ork:
            log("DRY RUN: 未设置 OPENROUTER_API_KEY（正式运行将失败）")
        if not ark:
            log("DRY RUN: 未设置 ARTSMCP_API_KEY（正式运行将失败）")
        if not vk or not vb:
            log("DRY RUN: 未设置 VIDEO_API_KEY / VIDEO_API_BASE（全流程成片将失败）")
        return ork, ark, vk, vb

    openrouter_key = _require_env("OPENROUTER_API_KEY")
    artsmcp_key = _require_env("ARTSMCP_API_KEY")

    need_video = True
    if images_only:
        need_video = False
    elif stop_at in ("storyboard", "images"):
        need_video = False

    video_key = ""
    video_base = ""
    if need_video:
        video_key = _require_env("VIDEO_API_KEY")
        video_base = _require_env("VIDEO_API_BASE")
    else:
        vk = (os.environ.get("VIDEO_API_KEY") or "").strip()
        vb = (os.environ.get("VIDEO_API_BASE") or "").strip()
        if not vk or not vb:
            log(
                "提示: 当前模式不会调用图生视频 API（--images-only 或 --stop-at 在视频之前）。"
                "若需完整成片，请设置 VIDEO_API_KEY 与 VIDEO_API_BASE。"
            )

    return openrouter_key, artsmcp_key, video_key, video_base


def run_pipeline(args: argparse.Namespace) -> None:
    if args.story_file:
        with open(args.story_file, "r", encoding="utf-8") as f:
            story = f.read().strip()
    else:
        story = args.story or ""

    if not story:
        die("未提供故事文本")

    images_only = bool(args.images_only) or (args.stop_at == "images")

    openrouter_key, artsmcp_key, video_key, video_base = validate_startup(
        images_only=images_only,
        stop_at=(args.stop_at or "").lower(),
        dry_run=args.dry_run,
    )

    output_dir = args.output or OUTPUT_ROOT
    ts = time.strftime("%Y%m%d_%H%M%S")
    run_dir = os.path.join(output_dir, ts)
    os.makedirs(run_dir, exist_ok=True)
    log(f"输出目录: {run_dir}")
    log(f"Skill 目录: {SKILL_DIR}")

    stop_at = (args.stop_at or "").lower()

    if args.dry_run:
        log("DRY RUN")
        log(f"  故事长度: {len(story)}")
        log(f"  --images-only: {images_only}")
        log(f"  --stop-at: {stop_at or '(全流程)'}")
        log(f"  输出: {run_dir}")
        return

    t_start = time.time()

    storyboard = stage1_analyze_story(
        story,
        args.style,
        args.panels,
        args.ratio,
        args.llm_model,
        api_key=openrouter_key,
    )
    sb_path = os.path.join(run_dir, "storyboard.json")
    with open(sb_path, "w", encoding="utf-8") as f:
        json.dump(storyboard, f, ensure_ascii=False, indent=2)
    log(f"分镜脚本: {sb_path}")

    if stop_at == "storyboard":
        log(f"停止于 storyboard ({time.time() - t_start:.1f}s)")
        return

    image_paths = stage2_generate_images(
        storyboard,
        args.style,
        run_dir,
        args.image_model,
        artsmcp_key,
        args.timeout,
        IMAGE_WORKERS,
    )

    if stop_at == "images" or images_only:
        log(
            f"停止于图片阶段 ({time.time() - t_start:.1f}s)。"
            "成片需配置 VIDEO_API_KEY / VIDEO_API_BASE 并去掉 --images-only。"
        )
        return

    video_prompts = stage3_write_video_prompts(storyboard, args.llm_model, openrouter_key)
    vp_path = os.path.join(run_dir, "video_prompts.json")
    with open(vp_path, "w", encoding="utf-8") as f:
        json.dump(video_prompts, f, ensure_ascii=False, indent=2)

    video_paths = stage4_generate_videos(
        image_paths,
        video_prompts,
        run_dir,
        args.video_model,
        args.timeout,
        api_key=video_key,
        base_url=video_base,
    )

    if stop_at == "videos":
        log(f"停止于 videos（未拼接）({time.time() - t_start:.1f}s)")
        return

    if video_paths and any(video_paths):
        stage5_concat_only(video_paths, run_dir, storyboard)
    else:
        log("无可用视频片段，未生成成片")

    log(f"═══ 完成 ({time.time() - t_start:.1f}s) ═══")


def main() -> None:
    p = argparse.ArgumentParser(description="故事到视频流水线（仅本地产物）")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--story", help="故事文本")
    g.add_argument("--story-file", help="故事文件")

    p.add_argument(
        "--style",
        default="Cinematic realistic style, film grain",
        help="画面风格",
    )
    p.add_argument("--ratio", default="16:9", choices=["16:9", "9:16", "1:1"])
    p.add_argument("--panels", type=int, default=8, help="分镜数量上限")
    p.add_argument("--stop-at", choices=["storyboard", "images", "videos"])
    p.add_argument(
        "--images-only",
        action="store_true",
        help="只运行到分镜图（不调用图生视频 API，也不要求 VIDEO_*）",
    )
    p.add_argument("--output", help=f"输出根目录 (default: {OUTPUT_ROOT})")
    p.add_argument("--timeout", type=int, default=300, help="单段视频轮询上限（秒）等")
    p.add_argument("--image-model", default=DEFAULT_IMAGE_MODEL)
    p.add_argument("--video-model", default=DEFAULT_VIDEO_MODEL)
    p.add_argument("--llm-model", default=DEFAULT_LLM_MODEL)
    p.add_argument("--dry-run", action="store_true")

    args = p.parse_args()
    run_pipeline(args)


if __name__ == "__main__":
    main()
