from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import re
import time
import urllib.parse
import shutil
from pathlib import Path
from typing import Any, Optional

from nekro_agent.core.config import config as core_config
from nekro_agent.core.os_env import OsEnv
from nekro_agent.adapters.onebot_v11.core.bot import get_bot
from nekro_agent.api import core

from .common import (
    USER_AGENT,
    make_client,
    parse_cookie_header,
    merge_cookie_header,
    truncate_text,
    format_count,
    format_datetime,
    format_timestamp,
    safe_filename,
    ensure_dir,
    normalize_url,
)

def get_platform_display_name(platform: str) -> str:
    return {
        "bilibili": "B站",
        "zhihu": "知乎",
        "douyin": "抖音",
        "xiaohongshu": "小红书",
        "wechat": "微信文章",
        "xiaoheihe": "小黑盒",
        "tieba": "百度贴吧",
        "nga": "NGA",
        "wechat_channels": "微信视频号",
        "acfun": "AcFun",
        "youtube": "YouTube",
        "tiktok": "TikTok",
        "instagram": "Instagram",
        "twitter": "Twitter / X",
        "iwara": "Iwara",
        "pixiv": "Pixiv",
        "kuaishou": "快手",
        "weibo": "微博",
    }.get(platform, platform)

def sanitize_clickable_urls(text: str) -> str:
    sanitized = str(text or "")
    wrappers = [
        (re.compile(r"`(https?://[^`\s]+)`", re.IGNORECASE), r"\1"),
        (re.compile(r"<(https?://[^>\s]+)>", re.IGNORECASE), r"\1"),
        (re.compile(r"\((https?://[^)\s]+)\)", re.IGNORECASE), r"\1"),
        (re.compile(r"（(https?://[^）\s]+)）", re.IGNORECASE), r"\1"),
    ]
    for pattern, replacement in wrappers:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized

def guess_remote_file_suffix(url: str, path: str, content_type: str, content: bytes) -> str:
    suffix = Path(path).suffix.lower()
    if suffix:
        return suffix

    normalized_type = str(content_type or "").split(";", 1)[0].strip().lower()
    mime_suffix_map = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/gif": ".gif",
        "image/webp": ".webp",
        "image/bmp": ".bmp",
        "image/avif": ".avif",
        "video/mp4": ".mp4",
        "video/webm": ".webm",
        "video/quicktime": ".mov",
    }
    if normalized_type in mime_suffix_map:
        return mime_suffix_map[normalized_type]
    guessed_ext = mimetypes.guess_extension(normalized_type) if normalized_type else None
    if guessed_ext:
        return guessed_ext

    url_lower = str(url or "").lower()
    marker_match = re.search(r"(?<![a-z])(jpe?g|png|gif|webp|bmp|avif|mp4|webm|mov)(?![a-z])", url_lower)
    if marker_match:
        ext = marker_match.group(1)
        return ".jpg" if ext == "jpeg" else f".{ext}"

    header = content[:32]
    if header.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return ".webp"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        if b"avif" in header[8:16]:
            return ".avif"
        return ".mp4"

    return ".bin"

def parse_onebot_chat_key(chat_key: str) -> tuple[str, str]:
    if not chat_key.startswith("onebot_v11-"):
        raise ValueError("该发送功能仅支持 onebot_v11 会话")

    channel_key = chat_key.split("-", 1)[1]
    if "_" not in channel_key:
        raise ValueError(f"无法解析聊天标识: {chat_key}")

    chat_type, chat_id = channel_key.split("_", 1)
    if chat_type not in {"group", "private"}:
        raise ValueError(f"暂不支持的聊天类型: {chat_type}")
    if not chat_id.isdigit():
        raise ValueError(f"聊天 ID 非法: {chat_id}")
    return chat_type, chat_id

def is_remote_image_ref(image_ref: str) -> bool:
    return image_ref.startswith(("http://", "https://"))

def is_local_image_ref(image_ref: str) -> bool:
    return image_ref.startswith(("/", "shared/", "uploads/"))

def build_onebot_server_path(host_path: Path) -> Optional[str]:
    mount_dir = str(getattr(core_config, "SANDBOX_ONEBOT_SERVER_MOUNT_DIR", "") or "").strip()
    if not mount_dir:
        return None
    try:
        data_dir = Path(OsEnv.DATA_DIR).resolve()
        rel = host_path.resolve().relative_to(data_dir)
        return str(Path(mount_dir) / rel)
    except Exception:
        return None

def resolve_ffmpeg_location() -> Optional[str]:
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    return None

async def download_remote_file_to_sandbox(
    _ctx: Any,
    url: str,
    make_client_func: Any,
    headers: Optional[dict[str, str]] = None,
    filename_prefix: str = "media",
) -> str:
    normalized_url = str(url or "").strip()
    if not normalized_url:
        raise ValueError("远程文件地址不能为空")
    if normalized_url.startswith("http://"):
        normalized_url = "https://" + normalized_url[len("http://") :]

    async with make_client_func(timeout=300, headers=headers) as client:
        async with client.stream("GET", normalized_url, follow_redirects=True) as response:
            response.raise_for_status()

            parsed = urllib.parse.urlparse(normalized_url)
            content_type = str(response.headers.get("content-type") or "")
            content_length = response.headers.get("content-length")
            total_bytes = int(content_length) if content_length and content_length.isdigit() else None

            stream_iter = response.aiter_bytes()
            try:
                first_chunk = await stream_iter.__anext__()
            except StopAsyncIteration:
                first_chunk = b""

            suffix = guess_remote_file_suffix(
                normalized_url,
                parsed.path,
                content_type,
                first_chunk,
            )

            filename = (
                f"{safe_filename(filename_prefix, 'media')}"
                f"_{hashlib.md5(normalized_url.encode('utf-8')).hexdigest()[:10]}{suffix}"
            )
            host_path = ensure_dir(Path(_ctx.fs.shared_path) / "nekro_content_agent") / filename

            downloaded_bytes = len(first_chunk)
            with open(host_path, "wb") as f:
                f.write(first_chunk)
                async for chunk in stream_iter:
                    f.write(chunk)
                    downloaded_bytes += len(chunk)

            if total_bytes is not None and downloaded_bytes < total_bytes:
                if host_path.exists():
                    host_path.unlink()
                raise RuntimeError(f"文件下载不完整: 预期 {total_bytes} 字节, 实际 {downloaded_bytes} 字节")

    return str(_ctx.fs.forward_file(host_path))
