from __future__ import annotations

import ast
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

    async def _request_json_post(
        self,
        url: str,
        *,
        data: Any = None,
        headers: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        """安全发送公开 JSON/表单接口请求；错误页或非对象响应统一降级为空字典。"""
        try:
            async with self._make_client(timeout=self._get_cfg().REQUEST_TIMEOUT, headers=headers) as client:
                response = await client.post(url, data=data, follow_redirects=True)
                response.raise_for_status()
                payload = json.loads(response.text)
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
            "weibo": "https://weibo.com/",
            "bilibili": "https://www.bilibili.com/",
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

    @staticmethod
    def _decode_embedded_json(raw: str) -> Any:
        """解析页面脚本中的 JSON 或 JSON.parse(\"...\")，失败时返回 None。"""
        decoder = json.JSONDecoder()
        value = raw.lstrip()
        try:
            parsed, _ = decoder.raw_decode(value)
            return parsed
        except (TypeError, ValueError):
            pass
        parse_match = re.match(r"JSON\.parse\(\s*([\"'])(.*?)\1\s*\)", value, re.IGNORECASE | re.DOTALL)
        if parse_match:
            try:
                if parse_match.group(1) == '"':
                    encoded = json.loads(parse_match.group(1) + parse_match.group(2) + parse_match.group(1))
                else:
                    encoded = ast.literal_eval(parse_match.group(1) + parse_match.group(2) + parse_match.group(1))
                return json.loads(encoded)
            except (TypeError, ValueError, SyntaxError, UnicodeDecodeError):
                return None
        return None

    @classmethod
    def _extract_json_assignment(cls, page_html: str, names: tuple[str, ...]) -> Any:
        """从 window/全局变量赋值中安全提取 JSON，避免直接对 HTML 调用 response.json。"""
        for name in names:
            pattern = re.compile(
                rf"(?:window\.|globalThis\.|var\s+|let\s+|const\s+)?{re.escape(name)}\s*=\s*",
                re.IGNORECASE,
            )
            for match in pattern.finditer(page_html):
                value = cls._decode_embedded_json(page_html[match.end():])
                if value is not None:
                    return value
        return None

    @classmethod
    def _extract_script_payloads(cls, page_html: str, names: tuple[str, ...]) -> list[Any]:
        """提取 Next.js/平台 JSON script 标签；这些数据通常不是变量赋值形式。"""
        payloads: list[Any] = []
        for name in names:
            pattern = re.compile(
                rf"<script\b[^>]*(?:id|data-name)=[\"']{re.escape(name)}[\"'][^>]*>(.*?)</script\s*>",
                re.IGNORECASE | re.DOTALL,
            )
            for match in pattern.finditer(page_html):
                value = cls._decode_embedded_json(html.unescape(match.group(1)))
                if value is not None:
                    payloads.append(value)
        return payloads

    @staticmethod
    def _walk_payload(value: Any):
        """遍历平台初始状态，抽取常见标题、作者和媒体字段。"""
        if isinstance(value, dict):
            yield value
            for child in value.values():
                yield from ExtendedContentService._walk_payload(child)
        elif isinstance(value, list):
            for child in value:
                yield from ExtendedContentService._walk_payload(child)

    @staticmethod
    def _payload_urls(value: Any, *, video: bool = False) -> list[str]:
        urls: list[str] = []
        for item in ExtendedContentService._walk_payload(value):
            for key, raw in item.items():
                key_lower = str(key).lower()
                if video:
                    wanted = any(token in key_lower for token in ("video", "playurl", "play_url", "stream", "m3u8", "masterurl", "mainmv"))
                else:
                    wanted = any(token in key_lower for token in ("image", "cover", "thumbnail", "avatar", "headurl", "imgurl", "picture", "pic"))
                    # 作者头像属于元数据，不应被当成帖子媒体发送；保留 cover/pic/image 等正文图片。
                    if wanted and any(token in key_lower for token in ("avatar", "head", "profile")) and not any(token in key_lower for token in ("cover", "image", "picture", "pic")):
                        wanted = False
                if not wanted:
                    continue
                candidates: list[Any] = [raw]
                if isinstance(raw, dict):
                    candidates.extend(raw.get(key2) for key2 in ("url", "url_list", "urlList", "src", "uri", "masterUrl", "videoUrl") if raw.get(key2))
                elif isinstance(raw, list):
                    candidates = raw
                for candidate in candidates:
                    if isinstance(candidate, str):
                        candidate = candidate.replace("\\/", "/")
                        if candidate.startswith("//"):
                            candidate = "https:" + candidate
                        if candidate.startswith(("http://", "https://")) and candidate not in urls:
                            urls.append(candidate)
                    elif isinstance(candidate, dict):
                        for nested_key in ("url", "src", "uri", "masterUrl", "videoUrl"):
                            nested = candidate.get(nested_key)
                            if isinstance(nested, str):
                                nested = nested.replace("\\/", "/")
                                if nested.startswith("//"):
                                    nested = "https:" + nested
                                if nested.startswith(("http://", "https://")) and nested not in urls:
                                    urls.append(nested)
        return urls

    @staticmethod
    def _extract_media_urls_from_html(page_html: str) -> tuple[list[str], list[str]]:
        """补充未被 HTMLParser/JSON-LD 捕获的显式媒体 URL。"""
        candidates = re.findall(
            r"(?:https?:)?//[^\s\"'<>\\]+|https?://[^\s\"'<>]+",
            page_html,
            re.IGNORECASE,
        )
        images: list[str] = []
        videos: list[str] = []
        for item in candidates:
            item = html.unescape(item).replace("\\/", "/")
            if item.startswith("//"):
                item = "https:" + item
            item = item.rstrip("\\.,;)]}")
            if not item.startswith(("http://", "https://")):
                continue
            lower = item.lower()
            if re.search(r"\.(?:jpg|jpeg|png|gif|webp|avif|bmp)(?:[?#]|$)", lower) or any(token in lower for token in ("image", "img", "avatar", "cover", "thumbnail")):
                if item not in images:
                    images.append(item)
            elif re.search(r"\.(?:mp4|webm|mov|m4v|m3u8)(?:[?#]|$)", lower) or any(token in lower for token in ("video", "playurl", "play_url", "m3u8", "stream")):
                if item not in videos:
                    videos.append(item)
        return images[:30], videos[:30]

    @classmethod
    def _merge_special_payload(cls, platform: str, page_html: str, result: dict[str, Any]) -> dict[str, Any]:
        """吸收 AstrBot 各平台解析器依赖的公开初始状态字段。"""
        payloads: list[Any] = []
        assignment_names = {
            "acfun": ("videoInfo",),
            "kuaishou": ("INIT_STATE", "initState"),
            "weibo": ("__INITIAL_STATE__", "$CONFIG", "pageData"),
            "pixiv": ("preloadData", "__INITIAL_STATE__"),
            "tiktok": ("SIGI_STATE", "__UNIVERSAL_DATA_FOR_REHYDRATION__", "__NEXT_DATA__"),
            "instagram": ("__NEXT_DATA__", "__additionalDataLoaded", "_sharedData"),
            "twitter": ("__NEXT_DATA__",),
            "wechat_channels": ("feedInfo", "__INITIAL_STATE__"),
        }.get(platform, ("__NEXT_DATA__", "__INITIAL_STATE__"))
        for name in assignment_names:
            value = cls._extract_json_assignment(page_html, (name,))
            if value is not None:
                payloads.append(value)
        payloads.extend(cls._extract_script_payloads(page_html, assignment_names + ("__NEXT_DATA__", "meta-preload-data")))
        # Pixiv 的 meta-preload-data 经常是 HTML 属性中的 JSON。
        for tag in re.findall(r"<meta\b[^>]*>", page_html, re.IGNORECASE):
            if not re.search(r"(?:id|name)=[\"']meta-preload-data[\"']", tag, re.IGNORECASE):
                continue
            content = re.search(r"content=[\"'](.*?)[\"']", tag, re.IGNORECASE | re.DOTALL)
            if content:
                value = cls._decode_embedded_json(html.unescape(content.group(1)))
                if value is not None:
                    payloads.append(value)

        all_images: list[str] = []
        all_videos: list[str] = []
        for payload in payloads:
            if platform == "acfun" and isinstance(payload, dict):
                result["title"] = result.get("title") or str(payload.get("title") or "")
                result["description"] = result.get("description") or str(payload.get("description") or "")
                result["author"] = result.get("author") or str((payload.get("user") or {}).get("name") or "")
                current = payload.get("currentVideoInfo") or {}
                raw_play = current.get("ksPlayJson") if isinstance(current, dict) else None
                if isinstance(raw_play, str):
                    try:
                        raw_play = json.loads(raw_play.replace('\\\\"', '"').replace('\\"', '"'))
                    except (TypeError, ValueError):
                        raw_play = None
                if isinstance(raw_play, dict):
                    representations = ((raw_play.get("adaptationSet") or [{}])[0].get("representation") or [])
                    for representation in representations:
                        if isinstance(representation, dict) and representation.get("url"):
                            all_videos.append(str(representation["url"]))
            elif platform == "kuaishou":
                for item in cls._walk_payload(payload):
                    photo = item.get("photo") if isinstance(item.get("photo"), dict) else item
                    if not isinstance(photo, dict):
                        continue
                    result["title"] = result.get("title") or str(photo.get("caption") or "")
                    result["author"] = result.get("author") or str(photo.get("userName") or photo.get("name") or "")
                    all_images.extend(cls._payload_urls(photo, video=False))
                    all_videos.extend(cls._payload_urls(photo, video=True))
            elif platform == "weibo":
                for item in cls._walk_payload(payload):
                    result["title"] = result.get("title") or str(item.get("title") or item.get("status_title") or "")
                    result["description"] = result.get("description") or str(item.get("text") or item.get("content") or "")
                    user = item.get("user") or item.get("userinfo") or {}
                    if isinstance(user, dict):
                        result["author"] = result.get("author") or str(user.get("screen_name") or user.get("screenName") or "")
                    all_images.extend(cls._payload_urls(item, video=False))
                    all_videos.extend(cls._payload_urls(item, video=True))
            elif platform == "pixiv":
                for item in cls._walk_payload(payload):
                    result["title"] = result.get("title") or str(item.get("title") or "")
                    result["description"] = result.get("description") or str(item.get("description") or item.get("caption") or "")
                    user = item.get("user") or {}
                    if isinstance(user, dict):
                        result["author"] = result.get("author") or str(user.get("name") or user.get("userName") or "")
                    all_images.extend(cls._payload_urls(item, video=False))
            else:
                for item in cls._walk_payload(payload):
                    result["title"] = result.get("title") or str(item.get("title") or item.get("desc") or item.get("caption") or item.get("headline") or "")
                    result["description"] = result.get("description") or str(item.get("description") or item.get("desc") or item.get("text") or "")
                    user = item.get("author") or item.get("user") or item.get("owner") or {}
                    if isinstance(user, dict):
                        result["author"] = result.get("author") or str(user.get("name") or user.get("nickname") or user.get("screen_name") or "")
                    all_images.extend(cls._payload_urls(item, video=False))
                    all_videos.extend(cls._payload_urls(item, video=True))

        html_images, html_videos = cls._extract_media_urls_from_html(page_html)
        result["image_urls"] = list(dict.fromkeys([*result.get("image_urls", []), *all_images, *html_images]))[:30]
        result["video_urls"] = list(dict.fromkeys([*result.get("video_urls", []), *all_videos, *html_videos]))[:30]
        if not result.get("text") and result.get("description"):
            result["text"] = result["description"]
        return result

    async def _merge_weibo_api_result(self, normalized: str, result: dict[str, Any]) -> dict[str, Any]:
        """参考 AstrBot 的 m.weibo statuses/show，补足微博正文、图片和视频。"""
        parsed = urlparse(normalized)
        wid = ""
        for pattern in (r"/status/(\d+)", r"/detail/(\d+)"):
            match = re.search(pattern, parsed.path, re.IGNORECASE)
            if match:
                wid = match.group(1)
                break
        if not wid or not (wid.isdigit() or re.fullmatch(r"[0-9A-Za-z]+", wid)):
            return result
        api_url = "https://m.weibo.cn/statuses/show?id=" + quote(wid, safe="")
        payload = await self._request_json(api_url, headers={
            **self._generic_headers("weibo"),
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://m.weibo.cn",
            "Referer": f"https://m.weibo.cn/detail/{wid}",
            "X-Requested-With": "XMLHttpRequest",
        })
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return result
        result["title"] = result.get("title") or str(data.get("status_title") or data.get("title") or "")
        result["description"] = result.get("description") or self._clean_text(data.get("text") or data.get("content") or "")
        result["text"] = result.get("text") or result["description"]
        user = data.get("user") or data.get("userinfo") or {}
        if isinstance(user, dict):
            result["author"] = result.get("author") or str(user.get("screen_name") or user.get("screenName") or "")
        image_urls = []
        for pic in data.get("pics") or []:
            if isinstance(pic, dict):
                large = pic.get("large") or {}
                image_urls.append(str((large.get("url") if isinstance(large, dict) else large) or pic.get("url") or ""))
        page_info = data.get("page_info") or {}
        if isinstance(page_info, dict):
            urls = page_info.get("urls") or {}
            if isinstance(urls, dict):
                result["video_urls"] = [*result.get("video_urls", []), *[str(value) for value in urls.values() if isinstance(value, str)]]
            cover = page_info.get("page_pic") or {}
            if isinstance(cover, dict):
                image_urls.append(str(cover.get("url") or ""))
        result["image_urls"] = list(dict.fromkeys([*result.get("image_urls", []), *[item for item in image_urls if item.startswith(("http://", "https://"))]]))[:30]
        return result

    async def _merge_weibo_article_result(self, normalized: str, result: dict[str, Any]) -> dict[str, Any]:
        parsed = urlparse(normalized)
        article_id = (parse_qs(parsed.query).get("id") or [""])[0]
        if not article_id:
            match = re.search(r"/article/(?:m/)?(?:show/)?(?:id/)?(\d+)", parsed.path, re.IGNORECASE)
            article_id = match.group(1) if match else ""
        if not article_id.isdigit():
            return result
        payload = await self._request_json_post(
            "https://card.weibo.com/article/m/aj/detail",
            data={"_rid": article_id, "id": article_id},
            headers={**self._generic_headers("weibo"), "Content-Type": "application/x-www-form-urlencoded"},
        )
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return result
        result["title"] = result.get("title") or str(data.get("title") or "")
        result["author"] = result.get("author") or str((data.get("userinfo") or {}).get("screen_name") if isinstance(data.get("userinfo"), dict) else "")
        content = str(data.get("content") or "")
        if content:
            result["description"] = result.get("description") or self._clean_text(re.sub(r"<[^>]+>", " ", content))
            result["text"] = result.get("text") or result["description"]
            article_images = re.findall(r"(?:src|data-src)=[\"'](https?://[^\"']+)", content, re.IGNORECASE)
            result["image_urls"] = list(dict.fromkeys([*result.get("image_urls", []), *article_images]))[:30]
        if data.get("url"):
            result["canonical_url"] = str(data["url"])
        return result

    async def _merge_weibo_fid_result(self, normalized: str, result: dict[str, Any]) -> dict[str, Any]:
        parsed = urlparse(normalized)
        fid = (parse_qs(parsed.query).get("fid") or [""])[0]
        if not fid:
            return result
        api_url = f"https://h5.video.weibo.com/api/component?page=/show/{quote(fid, safe=':')}"
        payload = await self._request_json_post(
            api_url,
            data='data={"Component_Play_Playinfo":{"oid":"' + fid + '"}}',
            headers={**self._generic_headers("weibo"), "Content-Type": "application/x-www-form-urlencoded", "Referer": normalized},
        )
        data = ((payload.get("data") or {}).get("Component_Play_Playinfo") if isinstance(payload, dict) else None)
        if not isinstance(data, dict):
            return result
        result["title"] = result.get("title") or str(data.get("title") or "")
        result["description"] = result.get("description") or self._clean_text(data.get("text") or "")
        result["text"] = result.get("text") or result["description"]
        user = ((data.get("reward") or {}).get("user") if isinstance(data.get("reward"), dict) else {})
        if isinstance(user, dict):
            result["author"] = result.get("author") or str(user.get("name") or "")
        cover = str(data.get("cover_image") or "")
        if cover.startswith("//"):
            cover = "https:" + cover
        if cover.startswith(("http://", "https://")):
            result["image_urls"] = list(dict.fromkeys([*result.get("image_urls", []), cover]))[:30]
        urls = data.get("urls")
        if isinstance(urls, dict):
            result["video_urls"] = list(dict.fromkeys([*result.get("video_urls", []), *[str(value) if str(value).startswith(("http://", "https://")) else "https:" + str(value) for value in urls.values() if value]]))[:30]
        elif isinstance(data.get("stream_url"), str):
            result["video_urls"] = list(dict.fromkeys([*result.get("video_urls", []), str(data["stream_url"])]))[:30]
        return result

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
            result = self._merge_special_payload(platform, page, result)
            if platform == "weibo":
                try:
                    result = await self._merge_weibo_api_result(normalized, result)
                    path_lower = urlparse(normalized).path.lower()
                    if "article" in path_lower or "ttarticle" in path_lower or "article" in urlparse(normalized).query.lower():
                        result = await self._merge_weibo_article_result(normalized, result)
                    if urlparse(normalized).netloc.lower() == "video.weibo.com":
                        result = await self._merge_weibo_fid_result(normalized, result)
                except Exception:
                    pass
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

    async def build_bilibili_special_report(self, url: str) -> str:
        """B站非视频链接的公开页面降级解析（动态、专栏、直播、收藏夹、Opus 等）。"""
        result = await self.resolve_generic("bilibili", url)
        lines = [
            "[Platform] bilibili",
            "[Type] special_content",
            f"[Title] {result.get('title') or 'B站内容'}",
            f"[Author] {result.get('author') or '未知'}",
            f"[Source URL] {result.get('canonical_url') or result.get('source_url')}",
        ]
        text = result.get("description") or result.get("text")
        if text:
            lines.extend(["", "[Content]", truncate_text(str(text), self._get_cfg().MAX_CONTENT_CHARS, 6000)])
        if result.get("image_urls"):
            lines.append(f"[Images] {len(result['image_urls'])} 张")
            lines.extend(f"- {item}" for item in result["image_urls"][:20])
        if result.get("video_url"):
            lines.extend(["[Video URL]", str(result["video_url"])])
        return "\n".join(lines)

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
