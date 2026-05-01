from __future__ import annotations

import json
import re
from typing import Any, Awaitable, Callable, Optional

from nekro_agent.api import core
from .common import XHS_HEADERS, normalize_url, truncate_text
from .constants import XHS_NOTE_ID_RE


class XiaohongshuService:
    def __init__(
        self,
        *,
        get_cfg: Callable[[], Any],
        make_client: Callable[..., Any],
    ) -> None:
        self._get_cfg = get_cfg
        self._make_client = make_client

    async def resolve_xhs_url(self, url: str) -> str:
        normalized = normalize_url(url)
        async with self._make_client(headers=XHS_HEADERS) as client:
            response = await client.get(normalized)
        return str(response.url)

    def sanitize_xhs_initial_state(self, raw_text: str) -> str:
        result: list[str] = []
        i = 0
        in_string = False
        escape = False
        length = len(raw_text)

        while i < length:
            ch = raw_text[i]
            if in_string:
                result.append(ch)
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
                i += 1
                continue

            if ch == '"':
                in_string = True
                result.append(ch)
                i += 1
                continue

            if raw_text.startswith("undefined", i):
                result.append("null")
                i += len("undefined")
                continue
            if raw_text.startswith("NaN", i):
                result.append("null")
                i += len("NaN")
                continue
            if raw_text.startswith("Infinity", i):
                result.append("null")
                i += len("Infinity")
                continue
            if raw_text.startswith("-Infinity", i):
                result.append("null")
                i += len("-Infinity")
                continue

            result.append(ch)
            i += 1

        return "".join(result)

    def extract_xhs_initial_state(self, html_text: str) -> dict[str, Any]:
        marker = "window.__INITIAL_STATE__="
        marker_index = html_text.find(marker)
        if marker_index < 0:
            raise ValueError("无法从小红书页面提取初始化数据")

        raw_text = html_text[marker_index + len(marker) :].lstrip()
        sanitized = self.sanitize_xhs_initial_state(raw_text)
        try:
            payload, _ = json.JSONDecoder().raw_decode(sanitized)
        except json.JSONDecodeError as exc:
            raise ValueError(f"小红书初始化数据解析失败: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("小红书初始化数据格式异常")
        return payload

    def xhs_best_image_url(self, img: dict[str, Any]) -> Optional[str]:
        url = img.get("urlDefault") or img.get("urlPre") or img.get("url")
        if not isinstance(url, str) or not url:
            return None
        if url.startswith("http://"):
            url = "https://" + url[len("http://") :]
        return url

    def xhs_extract_image_urls(self, note: dict[str, Any]) -> list[str]:
        image_urls: list[str] = []
        seen: set[str] = set()

        for item in note.get("imageList") or []:
            if not isinstance(item, dict):
                continue
            best = self.xhs_best_image_url(item)
            if best and best not in seen:
                seen.add(best)
                image_urls.append(best)

        return image_urls

    def xhs_extract_video_url(self, note: dict[str, Any]) -> Optional[str]:
        if note.get("type") != "video":
            return None
        video = note.get("video")
        if not isinstance(video, dict):
            return None
        media = video.get("media")
        if not isinstance(media, dict):
            return None
        stream = media.get("stream")
        if not isinstance(stream, dict):
            return None
        for codec in ("h265", "h264", "av1", "h266"):
            codec_streams = stream.get(codec)
            if isinstance(codec_streams, list) and codec_streams:
                master_url = codec_streams[0].get("masterUrl")
                if master_url:
                    return str(master_url)
        return None

    def xhs_build_result(
        self,
        note: dict[str, Any],
        source_url: str,
        preload: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        title = note.get("title") or note.get("shareTitle") or ""
        desc = note.get("desc") or note.get("shareDesc") or ""
        user = note.get("user") or note.get("author") or {}
        author = user.get("nickname") or user.get("nickName") or user.get("name") or ""

        image_urls = self.xhs_extract_image_urls(note)

        cover_url = image_urls[0] if image_urls else None
        if preload:
            preload_images = preload.get("imagesList") or []
            if isinstance(preload_images, list) and preload_images and isinstance(preload_images[0], dict):
                cover_url = preload_images[0].get("urlSizeLarge") or preload_images[0].get("url") or cover_url

        return {
            "title": title,
            "author": author,
            "text": desc,
            "image_urls": image_urls,
            "video_url": self.xhs_extract_video_url(note),
            "cover_url": cover_url,
            "source_url": source_url,
            "note_id": note.get("noteId") or note.get("id"),
            "type": note.get("type") or "",
        }

    async def fetch_xhs_html(self, url: str, headers: dict[str, str]) -> str:
        async with self._make_client(headers=headers) as client:
            response = await client.get(url)
        response.raise_for_status()
        return response.text

    async def resolve_xhs_note_result(self, url: str) -> dict[str, Any]:
        resolved_url = await self.resolve_xhs_url(url)
        note_match = XHS_NOTE_ID_RE.search(resolved_url)
        if not note_match:
            raise ValueError("无法从小红书链接中提取 note_id")
        note_id = note_match.group("id")

        query = ""
        if "?" in resolved_url:
            query = "?" + resolved_url.split("?", 1)[1]
        explore_url = f"https://www.xiaohongshu.com/explore/{note_id}{query}"

        note_result: Optional[dict[str, Any]] = None
        try:
            explore_html = await self.fetch_xhs_html(explore_url, XHS_HEADERS)
            payload = self.extract_xhs_initial_state(explore_html)
            note = (
                payload.get("note", {})
                .get("noteDetailMap", {})
                .get(note_id, {})
                .get("note", {})
            )
            if isinstance(note, dict) and note:
                note_result = self.xhs_build_result(note, explore_url)
        except Exception as exc:
            core.logger.warning(f"小红书 explore 解析失败: {exc}")

        if note_result is None:
            discovery_html = await self.fetch_xhs_html(resolved_url, XHS_HEADERS)
            payload = self.extract_xhs_initial_state(discovery_html)
            note_wrapper = payload.get("noteData") or {}
            preload = (note_wrapper.get("normalNotePreloadData") or {}) if isinstance(note_wrapper, dict) else {}
            note = (
                ((note_wrapper.get("data") or {}).get("noteData") or {})
                if isinstance(note_wrapper, dict)
                else {}
            )
            if not isinstance(note, dict) or not note:
                raise ValueError("小红书内容解析失败")
            note_result = self.xhs_build_result(note, resolved_url, preload)
        return note_result

    async def build_xiaohongshu_report(self, url: str) -> str:
        note_result = await self.resolve_xhs_note_result(url)
        resolved_url = str(note_result.get("source_url") or url)
        lines = [
            "[Platform] xiaohongshu",
            f"[Type] {note_result.get('type') or 'note'}",
            f"[Title] {note_result.get('title') or ''}",
            f"[URL] {resolved_url}",
            f"[Author] {note_result.get('author') or ''}",
        ]
        text = truncate_text(str(note_result.get("text") or ""), self._get_cfg().MAX_CONTENT_CHARS, 4000)
        if text:
            lines.extend(["", "[Text]", text])
        if note_result.get("video_url"):
            lines.extend(["", "[Video URL]", str(note_result["video_url"])])
        if note_result.get("image_urls"):
            lines.extend(["", "[Image URLs]", *[str(item) for item in note_result["image_urls"][:20]]])
        return "\n".join(lines)
