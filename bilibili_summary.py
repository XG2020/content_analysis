from __future__ import annotations

import asyncio
import hashlib
import json
import time
import urllib.parse
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from nekro_agent.api import core
from nekro_agent.api.plugin import dynamic_import_pkg
from nekro_agent.api.schemas import AgentCtx

from .common import (
    BILI_HEADERS,
    format_count,
    format_datetime,
    format_timestamp,
    merge_cookie_header,
    parse_cookie_header,
    safe_filename,
    normalize_url,
)
from .constants import (
    BILI_AID_JSON_RE,
    BILI_BVID_RE,
    BILI_URL_RE,
    WBI_MIXIN_KEY_ENC_TAB,
)

BCUT_HEADERS = {
    "User-Agent": "Bilibili/1.0.0 (https://www.bilibili.com)",
    "Content-Type": "application/json",
}

BCUT_API_BASE_URL = "https://member.bilibili.com/x/bcut/rubick-interface"
BCUT_API_REQ_UPLOAD = BCUT_API_BASE_URL + "/resource/create"
BCUT_API_COMMIT_UPLOAD = BCUT_API_BASE_URL + "/resource/create/complete"
BCUT_API_CREATE_TASK = BCUT_API_BASE_URL + "/task"
BCUT_API_QUERY_RESULT = BCUT_API_BASE_URL + "/task/result"

BILIBILI_STRUCTURED_SUMMARY_PROMPT = """你是一个专业的视频内容总结助手，擅长把 B站视频的转录内容整理成结构化 Markdown 总结。

输出要求：
1. 仅返回 Markdown，不要包裹代码块。
2. 第一行必须是一级标题，格式为 `# 视频标题 - UP主`。
3. 使用 `##` 二级标题组织内容，至少包含“内容概览”“核心内容”“总结”三个部分。
4. 关键要点尽量附带时间戳，格式使用 `[mm:ss]` 或 `[hh:mm:ss]`。
5. 省略寒暄、口头禅、广告和明显无关内容，保留结论、论据、案例和关键数据。
6. 语言使用中文，术语、人名、产品名可保留原文。
"""


class BilibiliSummaryService:
    def __init__(
        self,
        *,
        get_cfg: Callable[[], Any],
        make_client: Callable[..., Any],
        summarize_content: Callable[[str, Optional[str]], Awaitable[str]],
        summarize_content_with_prompt: Callable[..., Awaitable[str]],
        get_media_cache_dir: Callable[[AgentCtx], Path],
    ) -> None:
        self._get_cfg = get_cfg
        self._make_client = make_client
        self._summarize_content = summarize_content
        self._summarize_content_with_prompt = summarize_content_with_prompt
        self._get_media_cache_dir = get_media_cache_dir
        self._wbi_cache: Optional[tuple[str, float]] = None
        self._buvid3 = str(hashlib.md5(str(time.time()).encode()).hexdigest()) + "infoc"

    def _get_bili_cookie_dict(self) -> dict[str, str]:
        cookie = str(self._get_cfg().BILIBILI_COOKIE or "").strip()
        cookie_dict = parse_cookie_header(cookie)
        if "buvid3" not in cookie_dict:
            cookie_dict["buvid3"] = self._buvid3
        return cookie_dict

    def _get_bili_headers(self) -> dict[str, str]:
        return merge_cookie_header(BILI_HEADERS, self._get_bili_cookie_dict())

    async def _http_get_json(
        self,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        params: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        async with self._make_client(headers=headers) as client:
            response = await client.get(url, params=params)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError(f"接口返回异常: {url}")
        return data

    async def resolve_bili_url(self, url: str) -> str:
        cleaned = normalize_url(url)
        if "b23.tv" not in cleaned.lower():
            return cleaned
        async with self._make_client(headers=self._get_bili_headers()) as client:
            response = await client.get(cleaned)
        return str(response.url)

    async def _fetch_bili_view_by_params(self, params: dict[str, Any]) -> dict[str, Any]:
        data = await self._http_get_json(
            "https://api.bilibili.com/x/web-interface/view",
            headers=self._get_bili_headers(),
            params=params,
        )
        if data.get("code") != 0:
            raise ValueError(f"B站视频信息获取失败: {data.get('message') or data.get('msg') or data.get('code')}")
        view = data.get("data") or {}
        if not isinstance(view, dict):
            raise ValueError("B站视频信息为空")
        return view

    async def _fetch_bili_html(self, url: str) -> str:
        async with self._make_client(headers=self._get_bili_headers()) as client:
            response = await client.get(url)
        response.raise_for_status()
        return response.text

    def _extract_bili_identifiers_from_html(self, html: str) -> tuple[Optional[str], Optional[str]]:
        bvid_match = BILI_BVID_RE.search(html)
        aid_match = BILI_AID_JSON_RE.search(html)
        bvid = bvid_match.group(1).upper() if bvid_match else None
        aid = aid_match.group(1) if aid_match else None
        return bvid, aid

    async def fetch_bili_view_from_resolved_url(self, resolved_url: str) -> tuple[dict[str, Any], str]:
        primary_bvid = None
        if bvid_match := BILI_BVID_RE.search(resolved_url):
            primary_bvid = bvid_match.group(1).upper()

        errors: list[str] = []
        if primary_bvid:
            try:
                return await self._fetch_bili_view_by_params({"bvid": primary_bvid}), primary_bvid
            except Exception as exc:
                errors.append(str(exc))

        html = await self._fetch_bili_html(resolved_url)
        html_bvid, html_aid = self._extract_bili_identifiers_from_html(html)

        if html_bvid and html_bvid != primary_bvid:
            try:
                return await self._fetch_bili_view_by_params({"bvid": html_bvid}), html_bvid
            except Exception as exc:
                errors.append(str(exc))

        if html_aid:
            try:
                view = await self._fetch_bili_view_by_params({"aid": html_aid})
                final_bvid = str(view.get("bvid") or html_bvid or primary_bvid or "").upper()
                if not final_bvid:
                    raise ValueError("B站视频信息缺少 BV 号")
                return view, final_bvid
            except Exception as exc:
                errors.append(str(exc))

        if errors:
            raise ValueError(errors[-1])
        raise ValueError("无法从 B站页面提取视频标识")

    async def fetch_bili_subtitles(self, bvid: str, cid: int | str) -> list[dict[str, Any]]:
        cfg = self._get_cfg()
        if not cfg.ENABLE_BILIBILI_TRANSCRIPT:
            return []

        data = await self._http_get_json(
            "https://api.bilibili.com/x/player/v2",
            headers=self._get_bili_headers(),
            params={"bvid": bvid, "cid": cid},
        )
        subtitle_block = ((data.get("data") or {}).get("subtitle") or {}).get("subtitles") or []
        if not isinstance(subtitle_block, list) or not subtitle_block:
            return []

        lang_priority = [
            item.strip()
            for item in str(cfg.BILIBILI_SUBTITLE_LANGS or "").split(",")
            if item.strip()
        ]

        def sort_key(item: dict[str, Any]) -> tuple[int, str]:
            lang = str(item.get("lan") or "")
            try:
                return (lang_priority.index(lang), lang)
            except ValueError:
                return (999, lang)

        subtitles = sorted(
            [item for item in subtitle_block if isinstance(item, dict)],
            key=sort_key,
        )
        if not subtitles:
            return []

        subtitle_url = str(subtitles[0].get("subtitle_url") or "").strip()
        if not subtitle_url:
            return []
        if subtitle_url.startswith("//"):
            subtitle_url = "https:" + subtitle_url

        async with self._make_client(headers=self._get_bili_headers()) as client:
            response = await client.get(subtitle_url)
        response.raise_for_status()
        payload = response.json()
        body = payload.get("body") or []
        if not isinstance(body, list):
            return []

        segments: list[dict[str, Any]] = []
        for item in body:
            if not isinstance(item, dict):
                continue
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            segments.append(
                {
                    "from": float(item.get("from") or 0.0),
                    "to": float(item.get("to") or 0.0),
                    "content": content,
                }
            )
        return segments[: max(1, int(cfg.MAX_TRANSCRIPT_SEGMENTS))]

    def _format_bili_transcript(self, segments: list[dict[str, Any]]) -> str:
        if not segments:
            return ""
        lines = []
        for idx, item in enumerate(segments, start=1):
            start = format_timestamp(float(item.get("from") or 0.0))
            end = format_timestamp(float(item.get("to") or 0.0))
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            lines.append(f"{idx}. [{start}-{end}] {content}")
        return lines

    def _build_bili_segment_markdown(self, segments: list[dict[str, Any]]) -> str:
        lines = []
        for item in segments:
            start = format_timestamp(float(item.get("from") or 0.0))
            content = str(item.get("content") or "").strip()
            if content:
                lines.append(f"{start} - {content}")
        return "\n".join(lines)

    def _load_requests_module(self) -> Any:
        return dynamic_import_pkg("requests>=2.31.0", import_name="requests")

    def _audio_quality_to_format(self, quality: str) -> str:
        return {
            "fast": "bestaudio[abr<=64][ext=m4a]/bestaudio[abr<=64]/bestaudio[ext=m4a]/bestaudio/best",
            "medium": "bestaudio[abr<=128][ext=m4a]/bestaudio[abr<=128]/bestaudio[ext=m4a]/bestaudio/best",
            "slow": "bestaudio[ext=m4a]/bestaudio/best",
        }.get(str(quality or "").strip().lower(), "bestaudio[ext=m4a]/bestaudio/best")

    def _cleanup_local_file(self, path: Optional[Path]) -> None:
        if not path:
            return
        try:
            if path.exists():
                path.unlink()
        except Exception as exc:
            core.logger.debug(f"清理临时文件失败: {path} {exc}")

    async def _download_bilibili_audio_for_asr(self, _ctx: AgentCtx, source_url: str, title: str) -> Path:
        output_dir = self._get_media_cache_dir(_ctx) / "audio"
        output_dir.mkdir(parents=True, exist_ok=True)
        ytdlp = dynamic_import_pkg("yt-dlp>=2025.1.15", import_name="yt_dlp")
        cookie_file = self._write_bili_cookie_file(output_dir)
        audio_format = self._audio_quality_to_format(self._get_cfg().BILIBILI_AUDIO_QUALITY)
        filename_prefix = f"{safe_filename(title, 'bilibili_audio')}_{int(time.time())}"
        outtmpl = str(output_dir / f"{filename_prefix}.%(ext)s")

        def _download_audio() -> Path:
            opts = {
                "format": audio_format,
                "outtmpl": outtmpl,
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
                "overwrites": True,
                "retries": 2,
                "http_headers": self._get_bili_headers(),
            }
            if cookie_file and cookie_file.exists():
                opts["cookiefile"] = str(cookie_file)

            with ytdlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(source_url, download=True)
                if not isinstance(info, dict):
                    raise RuntimeError("yt-dlp 未返回有效音频信息")

                requested = info.get("requested_downloads") or []
                for item in requested:
                    filepath = item.get("filepath")
                    if filepath and Path(filepath).exists():
                        return Path(filepath)

                prepared = Path(ydl.prepare_filename(info))
                if prepared.with_suffix(".mp3").exists():
                    return prepared.with_suffix(".mp3")
                if prepared.exists():
                    return prepared

                for candidate in sorted(output_dir.glob(f"{filename_prefix}.*"), reverse=True):
                    if candidate.is_file():
                        return candidate
            raise RuntimeError("B站音频下载失败")

        return await asyncio.to_thread(_download_audio)

    def _bcut_transcribe_sync(self, file_path: Path, max_wait_seconds: int, max_segments: int) -> list[dict[str, Any]]:
        requests = self._load_requests_module()
        session = requests.Session()
        file_binary = file_path.read_bytes()
        if not file_binary:
            raise ValueError("无法读取音频文件")

        req_payload = json.dumps(
            {
                "type": 2,
                "name": file_path.name,
                "size": len(file_binary),
                "ResourceFileType": file_path.suffix.lstrip(".") or "mp3",
                "model_id": "8",
            }
        )
        response = session.post(BCUT_API_REQ_UPLOAD, data=req_payload, headers=BCUT_HEADERS, timeout=60)
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 0:
            raise RuntimeError(
                f"申请必剪上传失败: {payload.get('message') or payload.get('msg') or payload.get('code')}"
            )

        data = payload.get("data") or {}
        upload_urls = data.get("upload_urls") or []
        per_size = int(data.get("per_size") or 0)
        if not upload_urls or per_size <= 0:
            raise RuntimeError("必剪上传参数异常")

        etags: list[str] = []
        for clip, upload_url in enumerate(upload_urls):
            start_range = clip * per_size
            end_range = min((clip + 1) * per_size, len(file_binary))
            part_resp = session.put(
                upload_url,
                data=file_binary[start_range:end_range],
                headers={"Content-Type": "application/octet-stream"},
                timeout=300,
            )
            part_resp.raise_for_status()
            etag = str(part_resp.headers.get("Etag", "")).strip('"')
            if not etag:
                raise RuntimeError("必剪分片上传缺少 Etag")
            etags.append(etag)

        commit_payload = json.dumps(
            {
                "InBossKey": data.get("in_boss_key"),
                "ResourceId": data.get("resource_id"),
                "Etags": ",".join(etags),
                "UploadId": data.get("upload_id"),
                "model_id": "8",
            }
        )
        response = session.post(BCUT_API_COMMIT_UPLOAD, data=commit_payload, headers=BCUT_HEADERS, timeout=60)
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 0:
            raise RuntimeError(
                f"提交必剪上传失败: {payload.get('message') or payload.get('msg') or payload.get('code')}"
            )

        download_url = str((payload.get("data") or {}).get("download_url") or "")
        if not download_url:
            raise RuntimeError("必剪未返回转写资源地址")

        response = session.post(
            BCUT_API_CREATE_TASK,
            json={"resource": download_url, "model_id": "8"},
            headers=BCUT_HEADERS,
            timeout=60,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 0:
            raise RuntimeError(
                f"创建必剪转写任务失败: {payload.get('message') or payload.get('msg') or payload.get('code')}"
            )

        task_id = str((payload.get("data") or {}).get("task_id") or "")
        if not task_id:
            raise RuntimeError("必剪未返回 task_id")

        task_data: Optional[dict[str, Any]] = None
        for _ in range(max(1, max_wait_seconds)):
            response = session.get(
                BCUT_API_QUERY_RESULT,
                params={"model_id": 7, "task_id": task_id},
                headers=BCUT_HEADERS,
                timeout=60,
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get("code") != 0:
                raise RuntimeError(
                    f"查询必剪转写结果失败: {payload.get('message') or payload.get('msg') or payload.get('code')}"
                )
            task_data = payload.get("data") or {}
            state = int(task_data.get("state") or 0)
            if state == 4:
                break
            if state == 3:
                raise RuntimeError("必剪转写任务失败")
            time.sleep(1)

        if not task_data or int(task_data.get("state") or 0) != 4:
            raise RuntimeError("必剪转写超时")

        result_text = str(task_data.get("result") or "").strip()
        if not result_text:
            raise RuntimeError("必剪未返回转写结果")
        result_json = json.loads(result_text)

        segments: list[dict[str, Any]] = []
        for utterance in result_json.get("utterances") or []:
            if not isinstance(utterance, dict):
                continue
            text = str(utterance.get("transcript") or "").strip()
            if not text:
                continue
            segments.append(
                {
                    "from": float(utterance.get("start_time") or 0.0) / 1000.0,
                    "to": float(utterance.get("end_time") or 0.0) / 1000.0,
                    "content": text,
                }
            )
        return segments[: max(1, max_segments)]

    async def _transcribe_bili_audio_with_bcut(self, audio_path: Path) -> list[dict[str, Any]]:
        cfg = self._get_cfg()
        return await asyncio.to_thread(
            self._bcut_transcribe_sync,
            audio_path,
            int(cfg.BILIBILI_ASR_MAX_WAIT_SECONDS),
            int(cfg.MAX_TRANSCRIPT_SEGMENTS),
        )

    async def _get_bili_transcript_with_fallback(
        self,
        _ctx: AgentCtx,
        resolved_url: str,
        bvid: str,
        cid: int | str | None,
        title: str,
    ) -> tuple[list[dict[str, Any]], str]:
        cfg = self._get_cfg()

        if cid:
            try:
                transcript = await self.fetch_bili_subtitles(bvid, cid)
                if transcript:
                    return transcript, "platform_subtitle"
            except Exception as exc:
                core.logger.warning(f"B站字幕抓取失败: {exc}")

        if not cfg.ENABLE_BILIBILI_ASR_FALLBACK:
            return [], ""

        audio_path: Optional[Path] = None
        try:
            core.logger.info(f"B站视频无可用字幕，开始音频转写: {bvid}")
            audio_path = await self._download_bilibili_audio_for_asr(_ctx, resolved_url, title)
            transcript = await self._transcribe_bili_audio_with_bcut(audio_path)
            if transcript:
                return transcript, "bcut_asr"
        except Exception as exc:
            core.logger.warning(f"B站音频转写失败: {exc}")
        finally:
            self._cleanup_local_file(audio_path)
        return [], ""

    async def build_bilibili_report(self, _ctx: AgentCtx, url: str, include_transcript: bool) -> str:
        resolved_url = await self.resolve_bili_url(url)
        view, bvid = await self.fetch_bili_view_from_resolved_url(resolved_url)

        owner = view.get("owner") or {}
        stat = view.get("stat") or {}
        pages = view.get("pages") or []
        cid = view.get("cid") or ((pages[0] or {}).get("cid") if isinstance(pages, list) and pages else None)
        transcript: list[dict[str, Any]] = []
        transcript_source = ""
        if include_transcript:
            transcript, transcript_source = await self._get_bili_transcript_with_fallback(
                _ctx,
                resolved_url,
                bvid,
                cid,
                str(view.get("title") or bvid),
            )

        desc = str(view.get("desc") or "").strip()
        if len(desc) > 1200:
            desc = desc[:1168] + "\n\n...[truncated]..."
            
        transcript_lines = self._format_bili_transcript(transcript)
        transcript_text = "\n".join(transcript_lines)
        if len(transcript_text) > self._get_cfg().MAX_CONTENT_CHARS:
             transcript_text = transcript_text[:self._get_cfg().MAX_CONTENT_CHARS - 32] + "\n\n...[truncated]..."

        lines = [
            "[Platform] bilibili",
            "[Type] video",
            f"[Title] {view.get('title') or ''}",
            f"[URL] https://www.bilibili.com/video/{bvid}",
            f"[BV] {bvid}",
            f"[Uploader] {owner.get('name') or ''}",
            f"[Publish Time] {format_datetime(view.get('pubdate'))}",
            f"[Duration] {format_timestamp(float(view.get('duration') or 0))}",
            f"[Category] {view.get('tname') or ''}",
            f"[Views] {format_count(stat.get('view'))}",
            f"[Likes] {format_count(stat.get('like'))}",
            f"[Coins] {format_count(stat.get('coin'))}",
            f"[Favorites] {format_count(stat.get('favorite'))}",
            f"[Shares] {format_count(stat.get('share'))}",
            f"[Danmaku] {format_count(stat.get('danmaku'))}",
        ]
        if transcript_source:
            lines.append(f"[Transcript Source] {transcript_source}")
        if desc:
            lines.extend(["", "[Description]", desc])
        if transcript_text:
            lines.extend(
                [
                    "",
                    "[Transcript]",
                    transcript_text,
                    "",
                    "Use the transcript and metadata above to summarize or answer questions about this video.",
                ]
            )
        else:
            lines.extend(
                [
                    "",
                    "[Transcript]",
                    "No subtitle transcript or ASR transcript was available.",
                ]
            )
        return "\n".join(lines)

    async def build_bilibili_structured_summary(
        self,
        _ctx: AgentCtx,
        url: str,
        include_transcript: bool,
        model_group: Optional[str] = None,
    ) -> str:
        resolved_url = await self.resolve_bili_url(url)
        view, bvid = await self.fetch_bili_view_from_resolved_url(resolved_url)
        owner = view.get("owner") or {}
        stat = view.get("stat") or {}
        pages = view.get("pages") or []
        cid = view.get("cid") or ((pages[0] or {}).get("cid") if isinstance(pages, list) and pages else None)

        transcript: list[dict[str, Any]] = []
        transcript_source = ""
        if include_transcript:
            transcript, transcript_source = await self._get_bili_transcript_with_fallback(
                _ctx,
                resolved_url,
                bvid,
                cid,
                str(view.get("title") or bvid),
            )

        if not transcript:
            report = await self.build_bilibili_report(_ctx, resolved_url, include_transcript=include_transcript)
            return await self._summarize_content(report, model_group=model_group)

        transcript_block = self._build_bili_segment_markdown(transcript)
        desc = str(view.get("desc") or "").strip()
        if len(desc) > 1500:
             desc = desc[:1468] + "\n\n...[truncated]..."

        prompt_parts = [
            f"视频标题：{view.get('title') or ''}",
            f"UP主：{owner.get('name') or ''}",
            f"视频链接：https://www.bilibili.com/video/{bvid}",
            f"发布时间：{format_datetime(view.get('pubdate'))}",
            f"视频时长：{format_timestamp(float(view.get('duration') or 0))}",
            f"分区：{view.get('tname') or ''}",
            f"播放量：{format_count(stat.get('view'))}",
            f"点赞数：{format_count(stat.get('like'))}",
            f"投币数：{format_count(stat.get('coin'))}",
            f"收藏数：{format_count(stat.get('favorite'))}",
            f"弹幕数：{format_count(stat.get('danmaku'))}",
            f"转写来源：{transcript_source or 'unknown'}",
        ]
        if desc:
            prompt_parts.extend(["", "视频简介：", desc])
        prompt_parts.extend(["", "视频转录（格式：时间戳 - 内容）：", transcript_block])
        prompt_parts.extend(
            [
                "",
                "请根据以上内容生成一份结构化视频总结。",
                "重点提炼主题脉络、关键论点、案例/数据和最终结论。",
                "如果某段内容无法确定，请不要编造。",
            ]
        )
        return await self._summarize_content_with_prompt(
            "\n".join(prompt_parts),
            system_prompt=BILIBILI_STRUCTURED_SUMMARY_PROMPT,
            model_group=model_group,
        )

    def _write_bili_cookie_file(self, output_dir: Path) -> Optional[Path]:
        cookie_dict = self._get_bili_cookie_dict()
        if not cookie_dict or not any(cookie_dict.values()):
            return None

        cookie_file = output_dir / "bilibili_cookies.txt"
        lines = ["# Netscape HTTP Cookie File"]
        for name, value in cookie_dict.items():
            if not value:
                continue
            lines.append(f".bilibili.com\tTRUE\t/\tFALSE\t0\t{name}\t{value}")
        cookie_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return cookie_file

    async def _fetch_wbi_mixin_key(self) -> str:
        if self._wbi_cache and time.time() - self._wbi_cache[1] < 86400:
            return self._wbi_cache[0]

        data = await self._http_get_json("https://api.bilibili.com/x/web-interface/nav", headers=self._get_bili_headers())
        wbi_img = (data.get("data") or {}).get("wbi_img") or {}
        img_url = str(wbi_img.get("img_url") or "")
        sub_url = str(wbi_img.get("sub_url") or "")
        if not img_url or not sub_url:
            raise ValueError("无法获取 B站 WBI 签名信息")
        img_key = img_url.rsplit("/", 1)[-1].split(".")[0]
        sub_key = sub_url.rsplit("/", 1)[-1].split(".")[0]
        orig = img_key + sub_key
        mixin_key = "".join(orig[i] for i in WBI_MIXIN_KEY_ENC_TAB)[:32]
        self._wbi_cache = (mixin_key, time.time())
        return mixin_key

    async def sign_wbi_params(self, params: dict[str, Any]) -> dict[str, Any]:
        mixin_key = await self._fetch_wbi_mixin_key()
        signed = dict(params)
        signed["wts"] = int(time.time())
        sorted_params = dict(sorted(signed.items()))
        query = urllib.parse.urlencode(sorted_params)
        for ch in "!'()*":
            query = query.replace(urllib.parse.quote(ch), "")
        signed["w_rid"] = hashlib.md5((query + mixin_key).encode()).hexdigest()
        return signed

    async def search_bili_up(self, keyword: str) -> Optional[dict[str, str]]:
        data = await self._http_get_json(
            "https://api.bilibili.com/x/web-interface/search/type",
            headers=self._get_bili_headers(),
            params={
                "search_type": "bili_user",
                "keyword": keyword,
                "page": 1,
                "order": "fans",
            },
        )
        if data.get("code") != 0:
            return None
        results = ((data.get("data") or {}).get("result") or [])
        if not isinstance(results, list) or not results:
            return None

        for item in results:
            if not isinstance(item, dict):
                continue
            uname = str(item.get("uname") or "")
            clean_name = uname.replace('<em class="keyword">', "").replace("</em>", "")
            if clean_name == keyword:
                return {"mid": str(item.get("mid") or ""), "name": clean_name}

        first = results[0] or {}
        uname = str(first.get("uname") or "未知")
        clean_name = uname.replace('<em class="keyword">', "").replace("</em>", "")
        return {"mid": str(first.get("mid") or ""), "name": clean_name}

    async def get_bili_up_info(self, mid: str) -> Optional[dict[str, str]]:
        params = await self.sign_wbi_params({"mid": mid})
        data = await self._http_get_json(
            "https://api.bilibili.com/x/space/wbi/acc/info",
            headers=self._get_bili_headers(),
            params=params,
        )
        if data.get("code") != 0:
            return None
        info = data.get("data") or {}
        if not isinstance(info, dict):
            return None
        return {
            "mid": str(info.get("mid") or mid),
            "name": str(info.get("name") or ""),
            "face": str(info.get("face") or ""),
            "sign": str(info.get("sign") or ""),
        }

    async def get_bili_latest_videos(self, mid: str, count: int = 1) -> list[dict[str, Any]]:
        params = await self.sign_wbi_params(
            {
                "mid": mid,
                "ps": count,
                "pn": 1,
                "order": "pubdate",
            }
        )
        data = await self._http_get_json(
            "https://api.bilibili.com/x/space/wbi/arc/search",
            headers=self._get_bili_headers(),
            params=params,
        )
        if data.get("code") != 0:
            return []
        vlist = (((data.get("data") or {}).get("list") or {}).get("vlist") or [])
        if not isinstance(vlist, list):
            return []
        results = []
        for item in vlist[:count]:
            if not isinstance(item, dict):
                continue
            results.append(
                {
                    "bvid": str(item.get("bvid") or ""),
                    "title": str(item.get("title") or ""),
                    "desc": str(item.get("description") or ""),
                    "pic": str(item.get("pic") or ""),
                    "created": int(item.get("created") or 0),
                    "length": str(item.get("length") or ""),
                    "play": int(item.get("play") or 0),
                }
            )
        return results

    async def download_bilibili_video_to_sandbox(self, _ctx: AgentCtx, source_url: str, title: str) -> str:
        output_dir = self._get_media_cache_dir(_ctx)
        ytdlp = dynamic_import_pkg("yt-dlp>=2025.1.15", import_name="yt_dlp")
        cookie_file = self._write_bili_cookie_file(output_dir)
        filename_prefix = f"{safe_filename(title, 'bilibili_video')}_{int(time.time())}"
        outtmpl = str(output_dir / f"{filename_prefix}.%(ext)s")
        
        # 尝试寻找 ffmpeg
        ffmpeg_location = None
        import shutil
        system_ffmpeg = shutil.which("ffmpeg")
        if system_ffmpeg:
            ffmpeg_location = system_ffmpeg
        else:
            try:
                imageio_ffmpeg = dynamic_import_pkg("imageio-ffmpeg>=0.6.0", import_name="imageio_ffmpeg")
                get_ffmpeg_exe = getattr(imageio_ffmpeg, "get_ffmpeg_exe", None)
                if callable(get_ffmpeg_exe):
                    bundled_ffmpeg = Path(str(get_ffmpeg_exe()))
                    if bundled_ffmpeg.exists():
                        ffmpeg_location = str(bundled_ffmpeg)
            except Exception:
                pass
        
        has_ffmpeg = bool(ffmpeg_location)

        def _download() -> Path:
            base_opts = {
                "outtmpl": outtmpl,
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
                "overwrites": True,
                "retries": 2,
                "http_headers": self._get_bili_headers(),
            }
            if cookie_file and cookie_file.exists():
                base_opts["cookiefile"] = str(cookie_file)
            if ffmpeg_location:
                base_opts["ffmpeg_location"] = ffmpeg_location

            attempts: list[str] = []
            if has_ffmpeg:
                attempts.extend(
                    [
                        "best[ext=mp4][vcodec!=none][acodec!=none]/best[ext=mp4]/best",
                        "best/bestvideo*+bestaudio/bestvideo+bestaudio",
                    ]
                )
            else:
                with ytdlp.YoutubeDL({**base_opts, "skip_download": True}) as ydl:
                    info = ydl.extract_info(source_url, download=False)
                formats = info.get("formats") or []
                candidates: list[tuple[tuple[int, int, float, float], str]] = []
                for item in formats:
                    if not isinstance(item, dict):
                        continue
                    if str(item.get("vcodec") or "none") == "none":
                        continue
                    if str(item.get("acodec") or "none") == "none":
                        continue
                    format_id = str(item.get("format_id") or "").strip()
                    if not format_id:
                        continue
                    ext = str(item.get("ext") or "").lower()
                    score = (
                        1 if ext == "mp4" else 0,
                        int(item.get("height") or 0),
                        float(item.get("tbr") or 0.0),
                        float(item.get("fps") or 0.0),
                    )
                    candidates.append((score, format_id))
                candidates.sort(key=lambda item: item[0], reverse=True)
                attempts.extend([format_id for _, format_id in candidates[:6]])
                if not attempts:
                    raise RuntimeError("当前视频仅提供分离音视频流，且当前环境无法获取 ffmpeg，无法合并发送视频文件")

            errors: list[str] = []
            for format_selector in attempts:
                opts = {**base_opts, "format": format_selector}
                if has_ffmpeg:
                    opts["merge_output_format"] = "mp4"
                try:
                    with ytdlp.YoutubeDL(opts) as ydl:
                        info = ydl.extract_info(source_url, download=True)
                        if not isinstance(info, dict):
                            raise RuntimeError("yt-dlp 未返回有效视频信息")

                        requested = info.get("requested_downloads") or []
                        for item in requested:
                            filepath = item.get("filepath")
                            if filepath and Path(filepath).exists():
                                return Path(filepath)

                        prepared = Path(ydl.prepare_filename(info))
                        if prepared.exists():
                            return prepared

                        for candidate in sorted(output_dir.glob(f"{filename_prefix}.*"), reverse=True):
                            if candidate.is_file() and candidate.suffix.lower() not in {".part", ".ytdl"}:
                                return candidate
                except Exception as exc:
                    errors.append(f"{format_selector}: {exc}")
            raise RuntimeError("；".join(errors) or "B站视频下载失败")

        host_path = await asyncio.to_thread(_download)
        return str(_ctx.fs.forward_file(host_path))
