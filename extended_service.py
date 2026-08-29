from __future__ import annotations

import html
import json
import re
from html.parser import HTMLParser
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, quote, urljoin, urlparse

from .common import truncate_text, normalize_url


class _PageParser(HTMLParser):
    """提取社交/社区页面常见的 OG 元数据、正文和图片。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.images: list[str] = []
        self.videos: list[str] = []
        self.meta: dict[str, str] = {}
        self._in_title = False
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        attr = {str(k).lower(): str(v or "") for k, v in attrs}
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "title":
            self._in_title = True
        if tag == "meta":
            key = (attr.get("property") or attr.get("name") or attr.get("itemprop") or "").lower()
            value = attr.get("content", "").strip()
            if key and value:
                self.meta.setdefault(key, html.unescape(value))
        elif tag == "img":
            for key in ("src", "data-src", "data-original", "data-lazy-src"):
                value = attr.get(key, "").strip()
                if value and value.startswith(("http://", "https://", "//")):
                    self.images.append(value)
                    break
        elif tag in {"video", "source"}:
            value = (attr.get("src") or attr.get("data-src") or "").strip()
            if value and value.startswith(("http://", "https://", "//")):
                self.videos.append(value)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg"} and self._skip_depth:
            self._skip_depth -= 1
            return
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        value = " ".join(data.split())
        if not value:
            return
        if self._in_title:
            self.title_parts.append(value)
        self.text_parts.append(value)


class ExtendedContentService:
    """提供社区平台及国际社交/短视频页面的统一解析与媒体降级能力。"""

    def __init__(self, get_cfg: Callable[[], Any], make_client: Callable[..., Any]) -> None:
        self._get_cfg = get_cfg
        self._make_client = make_client

    async def _request_text(self, url: str, headers: Optional[dict[str, str]] = None) -> str:
        async with self._make_client(timeout=self._get_cfg().REQUEST_TIMEOUT, headers=headers) as client:
            response = await client.get(normalize_url(url), follow_redirects=True)
            response.raise_for_status()
            return response.text

    @staticmethod
    def _clean_text(value: Any) -> str:
        text = html.unescape(str(value or ""))
        text = re.sub(r"\s+", " ", text).strip()
        return text

    @staticmethod
    def _parse_json_ld(page_html: str) -> dict[str, Any]:
        """提取 JSON-LD 中对社交页面最有用的公开字段。"""
        merged: dict[str, Any] = {"images": [], "videos": [], "authors": []}
        blocks = re.findall(
            r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
            page_html,
            re.IGNORECASE | re.DOTALL,
        )

        def visit(value: Any) -> None:
            if isinstance(value, list):
                for item in value:
                    visit(item)
                return
            if not isinstance(value, dict):
                return
            for key in ("headline", "name", "description", "url", "contentUrl", "embedUrl"):
                item = value.get(key)
                if isinstance(item, str) and item.strip() and key not in merged:
                    merged[key] = item.strip()
            image = value.get("image")
            if isinstance(image, str):
                merged["images"].append(image)
            elif isinstance(image, list):
                merged["images"].extend(item for item in image if isinstance(item, str))
            elif isinstance(image, dict) and isinstance(image.get("url"), str):
                merged["images"].append(image["url"])
            author = value.get("author")
            if isinstance(author, str):
                merged["authors"].append(author)
            elif isinstance(author, dict) and isinstance(author.get("name"), str):
                merged["authors"].append(author["name"])
            elif isinstance(author, list):
                for item in author:
                    if isinstance(item, str):
                        merged["authors"].append(item)
                    elif isinstance(item, dict) and isinstance(item.get("name"), str):
                        merged["authors"].append(item["name"])
            for key in ("video", "associatedMedia", "subjectOf"):
                media = value.get(key)
                if isinstance(media, dict):
                    media_url = media.get("contentUrl") or media.get("url")
                    if isinstance(media_url, str):
                        merged["videos"].append(media_url)
                    visit(media)
                elif isinstance(media, list):
                    visit(media)
            visit(value.get("@graph"))

        for block in blocks:
            try:
                visit(json.loads(html.unescape(block.strip())))
            except (TypeError, ValueError):
                continue
        return merged

    @staticmethod
    def _parse_page(url: str, page_html: str) -> dict[str, Any]:
        parser = _PageParser()
        try:
            parser.feed(page_html)
        except Exception:
            pass
        meta = parser.meta
        json_ld = ExtendedContentService._parse_json_ld(page_html)
        canonical_match = re.search(
            r"<link[^>]+rel=[\"'][^\"']*canonical[^\"']*[\"'][^>]+href=[\"']([^\"']+)",
            page_html,
            re.IGNORECASE,
        )
        title = (
            meta.get("og:title")
            or meta.get("twitter:title")
            or str(json_ld.get("headline") or json_ld.get("name") or "")
            or " ".join(parser.title_parts)
        )
        description = (
            meta.get("og:description")
            or meta.get("description")
            or meta.get("twitter:description")
            or str(json_ld.get("description") or "")
        )
        image_urls: list[str] = []
        for value in [
            meta.get("og:image"),
            meta.get("twitter:image"),
            *parser.images,
            *json_ld.get("images", []),
        ]:
            if not value:
                continue
            normalized = urljoin(url, str(value))
            if normalized not in image_urls and normalized.startswith(("http://", "https://")):
                image_urls.append(normalized)
        video_urls: list[str] = []
        for value in [
            meta.get("og:video"),
            meta.get("og:video:url"),
            meta.get("twitter:player:stream"),
            *parser.videos,
            *json_ld.get("videos", []),
        ]:
            if not value:
                continue
            normalized = urljoin(url, str(value))
            if normalized not in video_urls and normalized.startswith(("http://", "https://")):
                video_urls.append(normalized)
        text = description or " ".join(parser.text_parts)
        # 页面文本中重复的标题/导航很多，只保留有意义的片段。
        text = re.sub(r"\s+", " ", html.unescape(text)).strip()
        return {
            "title": " ".join(str(title).split()),
            "text": text,
            "description": description,
            "author": meta.get("author") or meta.get("article:author") or str((json_ld.get("authors") or [""])[0]),
            "image_urls": image_urls[:20],
            "video_urls": video_urls[:20],
            "canonical_url": urljoin(url, canonical_match.group(1)) if canonical_match else meta.get("og:url") or str(json_ld.get("url") or ""),
            "source_url": url,
        }

    async def _request_json(self, url: str, headers: Optional[dict[str, str]] = None) -> dict[str, Any]:
        """安全读取 JSON；平台返回 HTML 错误页时降级为空字典。"""
        try:
            payload = json.loads(await self._request_text(url, headers=headers))
        except (TypeError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _generic_headers(platform: str) -> dict[str, str]:
        hosts = {
            "wechat_channels": "https://channels.weixin.qq.com/",
            "acfun": "https://www.acfun.cn/",
            "youtube": "https://www.youtube.com/",
            "tiktok": "https://www.tiktok.com/",
            "instagram": "https://www.instagram.com/",
            "twitter": "https://x.com/",
            "iwara": "https://www.iwara.tv/",
            "pixiv": "https://www.pixiv.net/",
            "kuaishou": "https://www.kuaishou.com/",
        }
        return {
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
            "Referer": hosts.get(platform, "https://www.google.com/"),
        }

    @staticmethod
    def _generic_platform_name(platform: str) -> str:
        return {
            "wechat_channels": "微信视频号", "acfun": "AcFun", "youtube": "YouTube",
            "tiktok": "TikTok", "instagram": "Instagram", "twitter": "Twitter / X",
            "iwara": "Iwara", "pixiv": "Pixiv", "kuaishou": "快手",
        }.get(platform, platform)

    @staticmethod
    def _is_direct_video_url(url: str) -> bool:
        parsed = urlparse(url)
        path = parsed.path.lower()
        query = parsed.query.lower()
        return (
            path.endswith((".mp4", ".webm", ".mov", ".m4v", ".m3u8"))
            or "mime=video" in query
            or "video_url=" in query
        )

    async def resolve_generic(self, platform: str, url: str) -> dict[str, Any]:
        normalized = normalize_url(url)
        result: dict[str, Any] = {
            "platform": platform,
            "title": "",
            "text": "",
            "description": "",
            "author": "",
            "image_urls": [],
            "video_urls": [],
            "video_url": "",
            "canonical_url": "",
            "source_url": normalized,
        }
        try:
            page = await self._request_text(normalized, headers=self._generic_headers(platform))
            result.update(self._parse_page(normalized, page))
        except Exception as exc:
            # 登录、地区限制或风控页面不可读时，仍返回原链接，避免把 HTML 当 JSON 抛给 Agent。
            result["error"] = self._clean_text(exc)
        if platform == "youtube":
            try:
                oembed_url = "https://www.youtube.com/oembed?url=" + quote(normalized, safe="") + "&format=json"
                oembed = await self._request_json(oembed_url, headers=self._generic_headers(platform))
                result["title"] = result.get("title") or str(oembed.get("title") or "")
                result["author"] = result.get("author") or str(oembed.get("author_name") or "")
                if oembed.get("thumbnail_url"):
                    result["image_urls"] = list(dict.fromkeys([*result.get("image_urls", []), str(oembed["thumbnail_url"])]))[:20]
            except Exception:
                pass
        direct_videos = [item for item in result.get("video_urls", []) if self._is_direct_video_url(str(item))]
        result["video_url"] = direct_videos[0] if direct_videos else ""
        result["source_url"] = normalized
        return result

    async def build_generic_report(self, platform: str, url: str) -> str:
        result = await self.resolve_generic(platform, url)
        display_name = self._generic_platform_name(platform)
        lines = [
            f"[Platform] {platform}",
            f"[Title] {result.get('title') or display_name + ' 内容'}",
            f"[Author] {result.get('author') or '未知'}",
            f"[Source URL] {result.get('canonical_url') or result.get('source_url')}",
        ]
        if result.get("description") or result.get("text"):
            lines.extend(["", "[Content]", truncate_text(result.get("description") or result.get("text"), self._get_cfg().MAX_CONTENT_CHARS, 6000)])
        if result.get("image_urls"):
            lines.append(f"[Images] {len(result['image_urls'])} 张")
            lines.extend(f"- {item}" for item in result["image_urls"][:10])
        if result.get("video_url"):
            lines.extend(["[Video URL]", str(result["video_url"])])
        if result.get("error"):
            lines.extend(["", "[Notice] 页面公开元数据暂不可用，保留源链接供后续访问。"])
        return "\n".join(lines)

    @staticmethod
    def _xiaoheihe_page_url(url: str) -> tuple[str, str, str]:
        """把小黑盒 API 分享链接转换为可解析的网页链接。"""
        normalized = normalize_url(url)
        parsed = urlparse(normalized)
        query = parse_qs(parsed.query)
        path = parsed.path.rstrip("/")
        if path.endswith("/v3/bbs/app/api/web/share"):
            link_id = (query.get("link_id") or [""])[0]
            if link_id:
                return f"https://www.xiaoheihe.cn/app/bbs/link/{link_id}", "bbs", link_id
        if path.endswith("/game/share_game_detail"):
            appid = (query.get("appid") or [""])[0]
            game_type = (query.get("game_type") or ["steam"])[0]
            if appid:
                return f"https://www.xiaoheihe.cn/app/topic/game/{game_type}/{appid}", "game", appid
        if "/app/topic/game/" in path:
            parts = path.split("/")
            return normalized, "game", parts[-1] if parts else ""
        if "/app/bbs/link/" in path:
            return normalized, "bbs", path.rsplit("/", 1)[-1]
        return normalized, "bbs", ""

    async def resolve_xiaoheihe(self, url: str) -> dict[str, Any]:
        normalized = normalize_url(url)
        page_url, content_type, content_id = self._xiaoheihe_page_url(normalized)
        try:
            page = await self._request_text(
                page_url,
                headers={
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Referer": "https://www.xiaoheihe.cn/",
                },
            )
        except Exception:
            # 某些部署只允许访问 API 分享地址，网页地址失败时保留原链接重试。
            if page_url == normalized:
                raise
            page_url = normalized
            page = await self._request_text(
                page_url,
                headers={"Accept": "application/json,text/html,*/*;q=0.8", "Referer": "https://www.xiaoheihe.cn/"},
            )
        result = self._parse_page(page_url, page)
        result["source_url"] = normalized
        result["type"] = content_type
        if content_id:
            result["content_id"] = content_id
        if content_type == "game":
            parsed_page = urlparse(page_url)
            result["game_type"] = (
                parsed_page.path.rstrip("/").split("/")[-2]
                if "/app/topic/game/" in parsed_page.path
                else (parse_qs(urlparse(normalized).query).get("game_type") or [""])[0]
            )
        # 部分小黑盒页面把帖子内容放在初始 JSON 中，补充常见字段。
        for pattern in (r'"content"\s*:\s*"((?:\\.|[^"\\])*)"', r'"description"\s*:\s*"((?:\\.|[^"\\])*)"'):
            match = re.search(pattern, page, re.IGNORECASE)
            if match and len(result.get("text", "")) < 80:
                try:
                    result["text"] = self._clean_text(json.loads('"' + match.group(1) + '"'))
                except Exception:
                    result["text"] = self._clean_text(match.group(1))
                break
        return result

    async def build_xiaoheihe_report(self, url: str) -> str:
        result = await self.resolve_xiaoheihe(url)
        lines = [
            "[Platform] xiaoheihe",
            f"[Type] {result.get('type') or 'bbs'}",
            f"[Title] {result.get('title') or '小黑盒内容'}",
            f"[Author] {result.get('author') or '未知'}",
            f"[Source URL] {result.get('source_url')}",
        ]
        if result.get("text"):
            lines.extend(["", "[Content]", truncate_text(result["text"], self._get_cfg().MAX_CONTENT_CHARS, 6000)])
        if result.get("image_urls"):
            lines.append(f"[Images] {len(result['image_urls'])} 张")
            lines.extend(f"- {item}" for item in result["image_urls"][:10])
        return "\n".join(lines)

    async def _build_forum_report(self, platform: str, url: str) -> dict[str, Any]:
        normalized = normalize_url(url)
        page = await self._request_text(normalized, headers={"Referer": normalized})
        result = self._parse_page(normalized, page)
        result["platform"] = platform
        if platform == "tieba":
            result["title"] = result["title"] or f"百度贴吧帖子 {self._extract_id(normalized, 'p')}"
        else:
            result["title"] = result["title"] or f"NGA 帖子 {self._extract_id(normalized, 'tid')}"
        # 贴吧/NGA 正文常在 JSON 或正文节点中，尽量过滤导航文本。
        if len(result.get("text", "")) > 10000:
            result["text"] = result["text"][:10000]
        return result

    @staticmethod
    def _extract_id(url: str, key: str) -> str:
        parsed = urlparse(url)
        if key == "p":
            match = re.search(r"/p/(\d+)", parsed.path)
            return match.group(1) if match else "未知"
        value = (parse_qs(parsed.query).get("tid") or [""])[0]
        return value if value.isdigit() else "未知"

    async def build_tieba_report(self, url: str) -> str:
        result = await self._build_forum_report("tieba", url)
        return self._format_forum_report(result, "百度贴吧")

    async def build_nga_report(self, url: str) -> str:
        result = await self._build_forum_report("nga", url)
        return self._format_forum_report(result, "NGA")

    @staticmethod
    def _format_forum_report(result: dict[str, Any], display_name: str) -> str:
        lines = [
            f"[Platform] {result.get('platform')}",
            f"[Type] forum_post",
            f"[Title] {result.get('title') or display_name}",
            f"[Author] {result.get('author') or '未知'}",
            f"[Source URL] {result.get('source_url')}",
        ]
        if result.get("text"):
            lines.extend(["", "[Content]", result["text"]])
        if result.get("image_urls"):
            lines.append(f"[Images] {len(result['image_urls'])} 张")
            lines.extend(f"- {item}" for item in result["image_urls"][:10])
        return "\n".join(lines)

    async def resolve_forum_media(self, platform: str, url: str) -> dict[str, Any]:
        result = await self._build_forum_report(platform, url)
        return {
            "platform": platform,
            "title": result.get("title") or "",
            "author": result.get("author") or "",
            "source_url": result.get("source_url") or url,
            "image_urls": result.get("image_urls") or [],
        }
