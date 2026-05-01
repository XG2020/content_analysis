from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Optional

import httpx

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

BILI_HEADERS = {
    "User-Agent": USER_AGENT,
    "Referer": "https://www.bilibili.com",
}
ZHIHU_HEADERS = {
    "User-Agent": USER_AGENT,
    "Referer": "https://www.zhihu.com",
    "Origin": "https://www.zhihu.com",
}
DOUYIN_IOS_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 "
        "Mobile/15E148 Safari/604.1"
    ),
    "Referer": "https://www.douyin.com/",
}
DOUYIN_ANDROID_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 15; SM-G998B) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/132.0.0.0 Mobile Safari/537.36"
    ),
    "Referer": "https://www.douyin.com/",
}
XHS_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
        "image/webp,image/apng,*/*;q=0.8"
    ),
}


def resolve_proxy(default_proxy: Any) -> Optional[str]:
    if not default_proxy:
        return None
    if isinstance(default_proxy, str) and default_proxy.startswith(("http://", "https://")):
        return default_proxy
    return f"http://{default_proxy}"


def make_client(
    *,
    request_timeout: int,
    default_proxy: Any,
    timeout: Optional[int] = None,
    headers: Optional[dict[str, str]] = None,
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=timeout or request_timeout,
        follow_redirects=True,
        headers=headers,
        proxy=resolve_proxy(default_proxy),
    )


def truncate_text(text: str, default_limit: int, max_chars: Optional[int] = None) -> str:
    limit = max_chars or default_limit
    if limit <= 0 or len(text) <= limit:
        return text
    return text[: max(0, limit - 32)] + "\n\n...[truncated]..."


def format_timestamp(seconds: float) -> str:
    total = max(0, int(seconds))
    minutes, sec = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{sec:02d}"
    return f"{minutes:02d}:{sec:02d}"


def format_datetime(timestamp: int | float | None) -> str:
    if not timestamp:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(timestamp)))
    except Exception:
        return ""


def format_count(value: Any) -> str:
    try:
        number = int(value or 0)
    except Exception:
        return str(value)
    if number >= 100000000:
        return f"{number / 100000000:.1f}亿"
    if number >= 10000:
        return f"{number / 10000:.1f}万"
    return str(number)


def pick_first_url(values: Any) -> Optional[str]:
    if not isinstance(values, list):
        return None
    for item in values:
        if isinstance(item, str) and item:
            return item
    return None


def parse_cookie_header(raw: str) -> dict[str, str]:
    if not raw:
        return {}
    ignore_attrs = {
        "path",
        "domain",
        "expires",
        "max-age",
        "secure",
        "httponly",
        "samesite",
    }
    cookies: dict[str, str] = {}
    for part in raw.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if not name or name.lower() in ignore_attrs:
            continue
        cookies[name] = value.strip()
    return cookies


def merge_cookie_header(headers: dict[str, str], cookie_dict: dict[str, str]) -> dict[str, str]:
    merged = dict(headers)
    cookie_parts = [f"{key}={value}" for key, value in cookie_dict.items() if value]
    if cookie_parts:
        merged["Cookie"] = "; ".join(cookie_parts)
    return merged


def safe_filename(text: str, fallback: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(text or "")).strip(" ._")
    return cleaned[:80] or fallback


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def normalize_url(url: str) -> str:
    cleaned = str(url or "").strip().strip("`'\"")
    cleaned = cleaned.rstrip("`'\".,!?;:)]}>，。！？；：、】）")
    if cleaned and not cleaned.startswith(("http://", "https://")):
        return f"https://{cleaned}"
    return cleaned
