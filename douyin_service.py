from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any, Callable, Optional

from .common import (
    DOUYIN_ANDROID_HEADERS,
    DOUYIN_IOS_HEADERS,
    format_count,
    normalize_url,
    pick_first_url,
)


class DouyinService:
    def __init__(
        self,
        *,
        get_cfg: Callable[[], Any],
        make_client: Callable[..., Any],
    ) -> None:
        self._get_cfg = get_cfg
        self._make_client = make_client

    def _build_info_from_aweme_item(
        self,
        item: dict[str, Any],
        *,
        source_url: str,
        item_id: str,
    ) -> dict[str, Any]:
        author = item.get("author") or {}
        video = item.get("video") or {}
        statistics = item.get("statistics") or {}
        play_addr_candidates = [
            video.get("play_addr_h264"),
            video.get("download_addr"),
            video.get("play_addr"),
            video.get("play_addr_lowbr"),
        ]
        video_url = None
        for play_addr in play_addr_candidates:
            if not isinstance(play_addr, dict):
                continue
            video_url = pick_first_url(play_addr.get("url_list"))
            if video_url:
                break
        if video_url:
            video_url = video_url.replace("playwm", "play")
        cover = video.get("cover") or video.get("origin_cover") or video.get("cover_hd") or {}
        cover_url = pick_first_url(cover.get("url_list"))

        image_entries = item.get("images") or ((item.get("image_post_info") or {}).get("images")) or []
        image_urls: list[str] = []
        dynamic_urls: list[str] = []
        for image in image_entries:
            if not isinstance(image, dict):
                continue
            image_url = pick_first_url(
                image.get("url_list")
                or (image.get("display_image") or {}).get("url_list")
                or (image.get("owner_watermark_image") or {}).get("url_list")
            )
            if image_url:
                image_urls.append(image_url)
            image_video = image.get("video") or image.get("image_video") or {}
            dynamic_url = pick_first_url((image_video.get("play_addr") or {}).get("url_list"))
            if dynamic_url:
                dynamic_urls.append(dynamic_url.replace("playwm", "play"))

        return {
            "title": item.get("desc") or "",
            "author": author.get("nickname") or "",
            "author_avatar": pick_first_url(
                (author.get("avatar_thumb") or {}).get("url_list")
                or (author.get("avatar_larger") or {}).get("url_list")
                or (author.get("avatar_medium") or {}).get("url_list")
            ),
            "duration": item.get("duration") or video.get("duration") or 0,
            "video_url": video_url,
            "cover_url": cover_url,
            "image_urls": image_urls,
            "dynamic_urls": dynamic_urls,
            "source_url": source_url,
            "likes": statistics.get("digg_count"),
            "comments": statistics.get("comment_count"),
            "item_id": str(item.get("aweme_id") or item.get("item_id") or item_id),
        }

    def _extract_share_page_aweme(self, html: str, item_id: str) -> Optional[dict[str, Any]]:
        match = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})</script>", html, re.IGNORECASE | re.DOTALL)
        if not match:
            return None

        try:
            router_data = json.loads(match.group(1))
        except Exception:
            return None

        loader_data = router_data.get("loaderData") or {}
        if not isinstance(loader_data, dict):
            return None

        page_payload: Optional[dict[str, Any]] = None
        for value in loader_data.values():
            if not isinstance(value, dict):
                continue
            if isinstance(value.get("videoInfoRes"), dict):
                page_payload = value
                break
            if isinstance(value.get("itemInfo"), dict):
                page_payload = value
                break
        if not page_payload:
            return None

        item_container = page_payload.get("videoInfoRes") or page_payload.get("itemInfo") or {}
        if not isinstance(item_container, dict):
            return None

        items = item_container.get("item_list") or item_container.get("aweme_details") or item_container.get("aweme_list") or []
        if not isinstance(items, list) or not items:
            return None

        for item in items:
            if not isinstance(item, dict):
                continue
            current_id = str(item.get("aweme_id") or item.get("item_id") or "").strip()
            if current_id and current_id == item_id:
                return item

        first_item = items[0]
        return first_item if isinstance(first_item, dict) else None

    async def resolve_douyin_url(self, url: str) -> str:
        normalized = normalize_url(url)
        async with self._make_client(headers=DOUYIN_IOS_HEADERS) as client:
            try:
                response = await client.head(normalized)
                if response.status_code >= 400:
                    response = await client.get(normalized)
            except Exception:
                response = await client.get(normalized)
        return str(response.url)

    def extract_douyin_type_and_id(self, url: str) -> tuple[Optional[str], Optional[str]]:
        patterns = [
            re.compile(r"(?:https?://)?(?:www\.)?douyin\.com/(?P<ty>video|note)/(?P<vid>\d+)", re.IGNORECASE),
            re.compile(r"(?:https?://)?(?:www\.)?iesdouyin\.com/share/(?P<ty>slides|video|note)/(?P<vid>\d+)", re.IGNORECASE),
            re.compile(r"(?:https?://)?m\.douyin\.com/share/(?P<ty>slides|video|note)/(?P<vid>\d+)", re.IGNORECASE),
            re.compile(r"(?:https?://)?jingxuan\.douyin\.com/m/(?P<ty>slides|video|note)/(?P<vid>\d+)", re.IGNORECASE),
        ]
        for pattern in patterns:
            if match := pattern.search(url):
                return match.group("ty"), match.group("vid")

        try:
            parsed = urllib.parse.urlparse(url)
            params = urllib.parse.parse_qs(parsed.query)
        except Exception:
            return None, None
        for key in ("modal_id", "aweme_id", "item_id", "video_id", "note_id", "id"):
            values = params.get(key) or []
            for value in values:
                if value and value.isdigit():
                    return None, value
        return None, None

    async def fetch_douyin_iteminfo(self, video_id: str, source_url: str) -> Optional[dict[str, Any]]:
        async with self._make_client(headers=DOUYIN_ANDROID_HEADERS) as client:
            response = await client.get(
                "https://www.iesdouyin.com/web/api/v2/aweme/iteminfo/",
                params={"item_ids": video_id},
            )
        if response.status_code != 200:
            return None
        data = response.json()
        items = data.get("item_list") or data.get("aweme_details") or data.get("aweme_list") or []
        if not isinstance(items, list) or not items:
            return None
        item = items[0] or {}
        if not isinstance(item, dict):
            return None
        return self._build_info_from_aweme_item(item, source_url=source_url, item_id=video_id)

    async def fetch_douyin_slides(self, video_id: str, source_url: str) -> Optional[dict[str, Any]]:
        async with self._make_client(headers=DOUYIN_ANDROID_HEADERS) as client:
            response = await client.get(
                "https://www.iesdouyin.com/web/api/v2/aweme/slidesinfo/",
                params={"aweme_ids": f"[{video_id}]", "request_source": "200"},
            )
        if response.status_code != 200:
            return None
        data = response.json()
        details = data.get("aweme_details") or []
        if not isinstance(details, list) or not details:
            return None
        slides = details[0] or {}
        if not isinstance(slides, dict):
            return None
        return self._build_info_from_aweme_item(slides, source_url=source_url, item_id=video_id)

    async def fetch_douyin_share_page_info(self, source_url: str, video_id: str) -> Optional[dict[str, Any]]:
        async with self._make_client(headers=DOUYIN_IOS_HEADERS) as client:
            response = await client.get(source_url)
        if response.status_code != 200:
            return None

        item = self._extract_share_page_aweme(response.text, video_id)
        if not item:
            return None
        return self._build_info_from_aweme_item(item, source_url=source_url, item_id=video_id)

    async def resolve_douyin_media(self, url: str) -> dict[str, Any]:
        resolved_url = await self.resolve_douyin_url(url)
        content_type, video_id = self.extract_douyin_type_and_id(resolved_url)
        if not video_id:
            raise ValueError("无法从抖音链接中提取内容 ID")

        info = await self.fetch_douyin_share_page_info(resolved_url, video_id)
        if not info and content_type == "slides":
            info = await self.fetch_douyin_slides(video_id, resolved_url)
            if not info:
                info = await self.fetch_douyin_iteminfo(video_id, resolved_url)
        elif not info:
            info = await self.fetch_douyin_iteminfo(video_id, resolved_url)
            if not info:
                info = await self.fetch_douyin_slides(video_id, resolved_url)
        if not info:
            raise ValueError("抖音内容解析失败")
        return info

    async def build_douyin_report(self, url: str) -> str:
        info = await self.resolve_douyin_media(url)

        lines = [
            "[Platform] douyin",
            f"[Type] {'image_note' if info.get('image_urls') and not info.get('video_url') else 'video_or_note'}",
            f"[Title] {info.get('title') or ''}",
            f"[URL] {info.get('source_url') or url}",
            f"[Author] {info.get('author') or ''}",
            f"[Likes] {format_count(info.get('likes')) if info.get('likes') is not None else ''}",
            f"[Comments] {format_count(info.get('comments')) if info.get('comments') is not None else ''}",
            f"[Duration ms] {info.get('duration') or 0}",
        ]
        if info.get("video_url"):
            lines.extend(["", "[Video URL]", str(info["video_url"])])
        if info.get("image_urls"):
            lines.extend(["", "[Image URLs]", *[str(item) for item in info["image_urls"][:20]]])
        if info.get("dynamic_urls"):
            lines.extend(["", "[Dynamic Image URLs]", *[str(item) for item in info["dynamic_urls"][:20]]])
        return "\n".join(lines)
