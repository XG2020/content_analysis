from __future__ import annotations

from email.utils import parsedate_to_datetime
import json
import re
import threading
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

_COOKIE_STORE_PATH = Path(__file__).with_name("runtime_cookies.json")
_COOKIE_STORE_LOCK = threading.Lock()
def resolve_proxy(default_proxy: Any) -> Optional[str]:
    if not default_proxy:
        return None
    if isinstance(default_proxy, str) and default_proxy.startswith(("http://", "https://")):
        return default_proxy
    return f"http://{default_proxy}"


def _load_runtime_cookie_store() -> dict[str, dict[str, str]]:
    if not _COOKIE_STORE_PATH.exists():
        return {}
    with _COOKIE_STORE_LOCK:
        try:
            payload = json.loads(_COOKIE_STORE_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    if not isinstance(payload, dict):
        return {}

    result: dict[str, dict[str, str]] = {}
    for domain, cookies in payload.items():
        if not isinstance(domain, str) or not isinstance(cookies, dict):
            continue
        normalized_domain = domain.strip().lower().lstrip(".")
        if not normalized_domain:
            continue
        normalized_cookies = {
            str(name).strip(): str(value)
            for name, value in cookies.items()
            if str(name).strip() and value is not None and str(value) != ""
        }
        if normalized_cookies:
            result[normalized_domain] = normalized_cookies
    return result


def _save_runtime_cookie_store(store: dict[str, dict[str, str]]) -> None:
    serialized = {
        domain: cookies
        for domain, cookies in store.items()
        if domain and isinstance(cookies, dict) and cookies
    }
    with _COOKIE_STORE_LOCK:
        _COOKIE_STORE_PATH.write_text(
            json.dumps(serialized, ensure_ascii=True, indent=2, sort_keys=True),
            encoding="utf-8",
        )


def _cookie_domains_for_host(host: str) -> list[str]:
    normalized_host = str(host or "").strip().lower().rstrip(".")
    if not normalized_host:
        return []
    parts = normalized_host.split(".")
    return [".".join(parts[idx:]) for idx in range(len(parts))]


def _get_runtime_cookies_for_host(host: str) -> dict[str, str]:
    store = _load_runtime_cookie_store()
    merged: dict[str, str] = {}
    for domain in sorted(_cookie_domains_for_host(host), key=len):
        merged.update(store.get(domain, {}))
    return merged


def _extract_cookie_domain(set_cookie: str, request_host: str) -> str:
    for part in set_cookie.split(";")[1:]:
        item = part.strip()
        if not item or "=" not in item:
            continue
        key, value = item.split("=", 1)
        if key.strip().lower() == "domain":
            domain = value.strip().lower().lstrip(".")
            if domain:
                return domain
    return request_host


def _should_delete_cookie(set_cookie: str, value: str) -> bool:
    if value == "":
        return True
    for part in set_cookie.split(";")[1:]:
        item = part.strip()
        if not item:
            continue
        if "=" in item:
            key, attr_value = item.split("=", 1)
            key = key.strip().lower()
            attr_value = attr_value.strip()
        else:
            key = item.strip().lower()
            attr_value = ""

        if key == "max-age":
            try:
                if int(attr_value) <= 0:
                    return True
            except Exception:
                continue
        if key == "expires" and attr_value:
            try:
                if parsedate_to_datetime(attr_value).timestamp() <= time.time():
                    return True
            except Exception:
                continue
    return False


def _format_cookie_header(cookie_dict: dict[str, str]) -> str:
    return "; ".join(f"{name}={value}" for name, value in cookie_dict.items() if value)


def _get_config_cookie_key(host: str) -> Optional[str]:
    lowered = str(host or "").strip().lower()
    if lowered.endswith("bilibili.com") or lowered.endswith("b23.tv"):
        return "BILIBILI_COOKIE"
    if lowered.endswith("zhihu.com"):
        return "ZHIHU_COOKIE"
    return None


def _yaml_escape_double_quoted(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _get_plugin_config_path() -> Optional[Path]:
    try:
        from .plugin import plugin
    except Exception:
        return None
    try:
        plugin_path = plugin.get_plugin_path()
    except Exception:
        return None
    return Path(plugin_path) / "config.yaml"


def _upsert_yaml_scalar(file_path: Path, key: str, value: str) -> None:
    if not file_path.exists():
        return

    original = file_path.read_text(encoding="utf-8")
    newline = "\r\n" if "\r\n" in original else "\n"
    lines = original.splitlines(keepends=True)
    replacement = f'{key}: "{_yaml_escape_double_quoted(value)}"{newline}'

    result_lines: list[str] = []
    found = False
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        match = re.match(rf"^(\s*){re.escape(key)}\s*:\s*(.*?)(\r?\n)?$", line)
        if not match:
            result_lines.append(line)
            idx += 1
            continue

        indent = match.group(1)
        result_lines.append(f'{indent}{replacement}')
        found = True
        idx += 1

        current_indent = len(indent)
        # Skip all continuation lines that belong to the original YAML value,
        # including indented wrapped plain scalars and block scalar bodies.
        while idx < len(lines):
            next_line = lines[idx]
            stripped = next_line.strip()
            if not stripped:
                idx += 1
                continue
            next_indent = len(next_line) - len(next_line.lstrip(" "))
            if next_indent <= current_indent:
                break
            idx += 1
        break

    if not found:
        if result_lines and not result_lines[-1].endswith(("\n", "\r\n")):
            result_lines[-1] = result_lines[-1] + newline
        result_lines.append(replacement)
        result_lines.extend(lines[idx:])
    else:
        result_lines.extend(lines[idx:])

    updated = "".join(result_lines)
    if updated != original:
        file_path.write_text(updated, encoding="utf-8")


def _sync_cookie_to_plugin_config(host: str, cookie_dict: dict[str, str]) -> None:
    cookie_key = _get_config_cookie_key(host)
    if not cookie_key or not cookie_dict:
        return
    config_path = _get_plugin_config_path()
    if not config_path:
        return
    _upsert_yaml_scalar(config_path, cookie_key, _format_cookie_header(cookie_dict))


async def _inject_runtime_cookies(request: httpx.Request) -> None:
    host = str(request.url.host or "").strip().lower()
    if not host:
        return
    runtime_cookies = _get_runtime_cookies_for_host(host)
    if not runtime_cookies:
        return

    header_cookies = parse_cookie_header(request.headers.get("Cookie", ""))
    # Runtime cookies should override stale configured cookies with the same name.
    merged = dict(header_cookies)
    merged.update(runtime_cookies)
    if merged:
        request.headers["Cookie"] = _format_cookie_header(merged)


async def _persist_response_cookies(response: httpx.Response) -> None:
    request_host = str(response.request.url.host or "").strip().lower()
    if not request_host:
        return
    set_cookie_headers = response.headers.get_list("set-cookie")
    if not set_cookie_headers:
        return

    store = _load_runtime_cookie_store()
    effective_cookies = parse_cookie_header(response.request.headers.get("Cookie", ""))
    store_changed = False
    config_changed = False
    for set_cookie in set_cookie_headers:
        if "=" not in set_cookie:
            continue
        cookie_pair = set_cookie.split(";", 1)[0].strip()
        if not cookie_pair or "=" not in cookie_pair:
            continue
        name, value = cookie_pair.split("=", 1)
        cookie_name = name.strip()
        if not cookie_name:
            continue
        domain = _extract_cookie_domain(set_cookie, request_host)
        if not domain:
            continue

        domain_cookies = store.setdefault(domain, {})
        if _should_delete_cookie(set_cookie, value.strip()):
            if cookie_name in domain_cookies:
                del domain_cookies[cookie_name]
                store_changed = True
            if effective_cookies.pop(cookie_name, None) is not None:
                config_changed = True
            if not domain_cookies:
                store.pop(domain, None)
            continue

        cookie_value = value.strip()
        if domain_cookies.get(cookie_name) != cookie_value:
            domain_cookies[cookie_name] = cookie_value
            store_changed = True
        if effective_cookies.get(cookie_name) != cookie_value:
            effective_cookies[cookie_name] = cookie_value
            config_changed = True
        else:
            effective_cookies[cookie_name] = cookie_value

    if store_changed:
        _save_runtime_cookie_store(store)
    if config_changed:
        _sync_cookie_to_plugin_config(request_host, effective_cookies)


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
        event_hooks={
            "request": [_inject_runtime_cookies],
            "response": [_persist_response_cookies],
        },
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
