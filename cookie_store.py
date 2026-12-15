"""各平台的 Cookie 只在插件内使用，运行时更新不回写用户配置。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import threading
import time
from contextlib import suppress
from dataclasses import asdict, dataclass
from http.cookiejar import Cookie, parse_ns_headers
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Callable, Iterator

import httpx

logger = logging.getLogger(__name__)
LEGACY_PATH = Path(__file__).with_name("runtime_cookies.json")

# 仅允许对应站点使用配置。独立短链域名、第三方媒体域名不继承主站 Cookie。
COOKIE_DOMAINS = {
    "BILIBILI_COOKIE": ("bilibili.com",),
    "ZHIHU_COOKIE": ("zhihu.com",),
    "DOUYIN_COOKIE": ("douyin.com", "iesdouyin.com"),
    "XIAOHONGSHU_COOKIE": ("xiaohongshu.com",),
    "WECHAT_ARTICLE_COOKIE": ("mp.weixin.qq.com",),
    "XIAOHEIHE_COOKIE": ("xiaoheihe.cn",),
    "TIEBA_COOKIE": ("tieba.baidu.com",),
    "NGA_COOKIE": ("ngabbs.com", "nga.178.com", "bbs.nga.cn"),
    "WECHAT_CHANNELS_COOKIE": ("channels.weixin.qq.com", "finder.video.qq.com"),
    "ACFUN_COOKIE": ("acfun.cn",),
    "YOUTUBE_COOKIE": ("youtube.com",),
    "TIKTOK_COOKIE": ("tiktok.com",),
    "INSTAGRAM_COOKIE": ("instagram.com",),
    "TWITTER_COOKIE": ("x.com", "twitter.com"),
    "IWARA_COOKIE": ("iwara.tv",),
    "PIXIV_COOKIE": ("pixiv.net",),
    "KUAISHOU_COOKIE": ("kuaishou.com", "kwai.com"),
    "WEIBO_COOKIE": ("weibo.com", "weibo.cn"),
}

# 这些地址仅标识跳转所属平台，不接收主站 Cookie。
_SHORT_LINKS = {
    "xhslink.com": "XIAOHONGSHU_COOKIE",
    "youtu.be": "YOUTUBE_COOKIE",
    "instagr.am": "INSTAGRAM_COOKIE",
    "chenzhongtech.com": "KUAISHOU_COOKIE",
}


def _matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def cookie_key(host: str) -> str | None:
    if host == "weixin.qq.com":
        return "WECHAT_CHANNELS_COOKIE"
    for key, domains in COOKIE_DOMAINS.items():
        if any(_matches(host, domain) for domain in domains):
            return key
    return None


def _valid_pair(name: str, value: str) -> bool:
    return bool(
        re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_|~-]+", name)
        and value.isascii() and value.isprintable() and ";" not in value
    )


def _fingerprint(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest() if raw else ""


def _configured(raw: str) -> dict[str, str]:
    result = {}
    for part in raw.split(";"):
        name, _, value = part.strip().partition("=")
        if name.lower() in {"path", "domain", "expires", "max-age", "secure", "httponly", "samesite"}:
            continue
        if value and _valid_pair(name.strip(), value.strip()):
            result[name.strip()] = value.strip()
    return result


@dataclass(frozen=True)
class StoredCookie:
    name: str
    value: str
    domain: str
    path: str = "/"
    host_only: bool = True
    expires: int | None = None

    def matches(self, host: str, path: str) -> bool:
        if host != self.domain and (self.host_only or not _matches(host, self.domain)):
            return False
        prefix = self.path if self.path.endswith("/") else self.path + "/"
        return path == self.path or path.startswith(prefix)

    def as_cookie(self) -> Cookie:
        return Cookie(
            version=0, name=self.name, value=self.value, port=None, port_specified=False,
            domain=self.domain if self.host_only else "." + self.domain,
            domain_specified=not self.host_only, domain_initial_dot=not self.host_only,
            path=self.path, path_specified=True, secure=True, expires=self.expires,
            discard=self.expires is None, comment=None, comment_url=None, rest={},
        )


def _response_cookies(url: httpx.URL, headers: list[str], now: int) -> Iterator[StoredCookie]:
    default_path = url.raw_path.split(b"?")[0].decode("ascii").rsplit("/", 1)[0] or "/"
    for pairs in parse_ns_headers(headers):
        name, value = pairs[0]
        attrs = dict(pairs[1:])
        if value is None or not _valid_pair(name, value):
            continue
        domain = (attrs.get("domain", url.host) or "").lower().lstrip(".")
        if "." not in domain or not _matches(url.host, domain):
            continue
        path = attrs.get("path") or ""
        if not path.startswith("/"):
            path = default_path
        expires = attrs.get("expires")
        if "max-age" in attrs:
            try:
                expires = now + int(attrs["max-age"])
            except (TypeError, ValueError):
                pass
        yield StoredCookie(
            name, value, domain, path, "domain" not in attrs,
            int(expires) if expires is not None else None,
        )


class CookieStore:
    def __init__(self, path: Path, get_cfg: Callable[[], Any]):
        self.path = path
        self.get_cfg = get_cfg
        self._lock = threading.Lock()
        self._cookies: dict[str, list[StoredCookie]] = {}
        self._fingerprints: dict[str, str] = {}
        self._loaded = False
        self._dirty = False

    def _load(self) -> None:
        try:
            source = self.path if self.path.exists() else LEGACY_PATH
            if not source.exists():
                return
            payload = json.loads(source.read_text(encoding="utf-8"))
            if payload.get("version") == 2:
                for key, state in payload["platforms"].items():
                    if key not in COOKIE_DOMAINS:
                        continue
                    cookies = [StoredCookie(**item) for item in state["cookies"]]
                    self._fingerprints[key] = state["fingerprint"]
                    self._cookies[key] = [
                        c for c in cookies if _valid_pair(c.name, c.value) and "." in c.domain
                        and (cookie_key(c.domain) == key or any(_matches(d, c.domain) for d in COOKIE_DOMAINS[key]))
                        and c.path.startswith("/") and (c.expires is None or isinstance(c.expires, int))
                    ]
                return
            # 旧版缺少作用域和有效期。只在原域名使用，已手动配置的平台优先使用配置。
            for domain, values in payload.items():
                host = domain.lower().lstrip(".")
                key = cookie_key(host)
                if key and isinstance(values, dict):
                    self._fingerprints[key] = ""
                    self._cookies.setdefault(key, []).extend(
                        StoredCookie(name, value, host) for name, value in values.items()
                        if isinstance(value, str) and _valid_pair(name, value)
                    )
            self._save()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self._cookies.clear()
            self._fingerprints.clear()
            logger.warning("无法读取 Cookie 缓存，将使用插件配置")

    def _save(self) -> None:
        platforms = {
            key: {"fingerprint": self._fingerprints[key], "cookies": [asdict(c) for c in cookies]}
            for key, cookies in self._cookies.items() if cookies
        }
        temp_path = None
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent,
                prefix="runtime_cookies.", suffix=".tmp", delete=False,
            ) as temp:
                temp_path = Path(temp.name)
                json.dump({"version": 2, "platforms": platforms}, temp, ensure_ascii=True)
            temp_path.replace(self.path)
            self._dirty = False
        except OSError:
            self._dirty = True
            logger.warning("Cookie 缓存写入失败，更新仅在本次运行中有效")
            if temp_path:
                with suppress(OSError):
                    temp_path.unlink(missing_ok=True)

    def _update(
        self, key: str, raw: str, url: httpx.URL, headers: list[str] | None = None
    ) -> list[StoredCookie]:
        fingerprint = _fingerprint(raw)
        configured = _configured(raw)
        with self._lock:
            if not self._loaded:
                self._load()
                self._loaded = True
            now = int(time.time())
            previous = self._cookies.get(key, [])
            if headers and self._fingerprints.get(key) != fingerprint:
                # 不接收换号前尚未完成的请求返回的 Cookie。
                return []
            records = {}
            if self._fingerprints.get(key) == fingerprint:
                records = {(c.domain, c.path, c.name): c for c in previous}
            if headers:
                for cookie in _response_cookies(url, headers, now):
                    records[cookie.domain, cookie.path, cookie.name] = cookie
            for scope, cookie in list(records.items()):
                if not cookie.value or (cookie.expires is not None and cookie.expires <= now):
                    if cookie.name in configured:
                        # 只保留删除标记，防止重启后继续发送配置里的旧值。
                        records[scope] = StoredCookie(cookie.name, "", cookie.domain, cookie.path, cookie.host_only)
                    else:
                        del records[scope]
            current = list(records.values())
            if (
                key == "BILIBILI_COOKIE" and "buvid3" not in configured
                and not any(c.name == "buvid3" for c in current)
            ):
                current.append(StoredCookie(
                    "buvid3", secrets.token_hex(16) + "infoc", "bilibili.com", host_only=False
                ))
            self._fingerprints[key] = fingerprint
            self._cookies[key] = current
            if previous != current or self._dirty:
                self._save()
        return sorted(current, key=lambda c: (len(c.path), len(c.domain)))

    async def inject(self, request: httpx.Request) -> None:
        url = request.url
        key = cookie_key(url.host)
        request.headers.pop("Cookie", None)
        # HTTPX 在重定向时保留 extensions。只允许回到发起请求的平台。
        origin = key or next((v for d, v in _SHORT_LINKS.items() if _matches(url.host, d)), None)
        allowed = request.extensions.setdefault("content_cookie_origin", origin)
        if not key or allowed != key or url.scheme != "https":
            return
        raw = str(getattr(self.get_cfg(), key, "") or "").strip()
        request.extensions["content_cookie_key"] = (key, _fingerprint(raw))
        records = await asyncio.to_thread(self._update, key, raw, url)
        path = url.raw_path.split(b"?")[0].decode("ascii")
        values = _configured(raw)
        values.update((c.name, c.value) for c in records if c.matches(url.host, path))
        header = "; ".join(f"{name}={value}" for name, value in values.items() if value)
        if header:
            request.headers["Cookie"] = header

    async def persist(self, response: httpx.Response) -> None:
        headers = response.headers.get_list("set-cookie")
        url = response.request.url
        key = cookie_key(url.host)
        if not headers or not key or url.scheme != "https":
            return
        raw = str(getattr(self.get_cfg(), key, "") or "").strip()
        if response.request.extensions.get("content_cookie_key") == (key, _fingerprint(raw)):
            await asyncio.to_thread(self._update, key, raw, url, headers)

    async def bilibili_cookies(self) -> list[Cookie]:
        """按原作用域交给下载器，不在媒体共享目录创建 Cookie 文件。"""
        url = httpx.URL("https://www.bilibili.com/")
        raw = str(self.get_cfg().BILIBILI_COOKIE or "").strip()
        records = await asyncio.to_thread(self._update, "BILIBILI_COOKIE", raw, url)
        configured = _configured(raw)
        for cookie in records:
            configured.pop(cookie.name, None)
        cookies = [c.as_cookie() for c in records if c.value]
        cookies.extend(
            StoredCookie(k, v, "bilibili.com", host_only=False).as_cookie()
            for k, v in configured.items()
        )
        return cookies
