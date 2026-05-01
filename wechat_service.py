from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Any, Callable, Optional

from .common import BILI_HEADERS, normalize_url, truncate_text, format_datetime


class WechatArticleContentParser(HTMLParser):
    VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr",
    }
    BLOCK_TAGS = {
        "article", "blockquote", "div", "figcaption", "h1", "h2", "h3", "h4", "h5", "h6", "li", "ol", "p", "section", "table", "tr", "ul",
    }
    SKIP_TAGS = {"script", "style", "noscript"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._content_depth = 0
        self._skip_depth = 0
        self._parts: list[str] = []

    def _append_break(self) -> None:
        if not self._parts or self._parts[-1] == "\n":
            return
        self._parts.append("\n")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        attr_map = dict(attrs)
        if self._content_depth == 0 and attr_map.get("id") == "js_content":
            self._content_depth = 1
            return
        if self._content_depth <= 0:
            return
        if tag in self.SKIP_TAGS:
            self._skip_depth += 1
        if self._skip_depth == 0 and (tag in self.BLOCK_TAGS or tag == "br"):
            self._append_break()
        if tag not in self.VOID_TAGS:
            self._content_depth += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if self._content_depth > 0 and self._skip_depth == 0 and (tag in self.BLOCK_TAGS or tag == "br"):
            self._append_break()

    def handle_endtag(self, tag: str) -> None:
        if self._content_depth <= 0:
            return
        if self._skip_depth == 0 and tag in self.BLOCK_TAGS:
            self._append_break()
        if tag in self.SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        if tag not in self.VOID_TAGS:
            self._content_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._content_depth <= 0 or self._skip_depth > 0:
            return
        text = data.replace("\xa0", " ")
        if text.strip():
            self._parts.append(text)

    def get_text(self) -> str:
        raw = "".join(self._parts)
        lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
        normalized_lines: list[str] = []
        previous_blank = False
        for line in lines:
            if not line:
                if normalized_lines and not previous_blank:
                    normalized_lines.append("")
                previous_blank = True
                continue
            normalized_lines.append(line)
            previous_blank = False
        return "\n".join(normalized_lines).strip()


class WechatService:
    def __init__(
        self,
        *,
        get_cfg: Callable[[], Any],
        make_client: Callable[..., Any],
    ) -> None:
        self._get_cfg = get_cfg
        self._make_client = make_client

    def _extract_meta(self, page_html: str, name: str) -> str:
        patterns = [
            rf'<meta[^>]+name="{re.escape(name)}"[^>]+content="([^"]*)"',
            rf"<meta[^>]+name='{re.escape(name)}'[^>]+content='([^']*)'",
            rf'<meta[^>]+property="{re.escape(name)}"[^>]+content="([^"]*)"',
            rf"<meta[^>]+property='{re.escape(name)}'[^>]+content='([^']*)'",
        ]
        for pattern in patterns:
            match = re.search(pattern, page_html, re.IGNORECASE)
            if match:
                return html.unescape(match.group(1)).strip()
        return ""

    def _extract_html_text_fragment(self, page_html: str, pattern: str) -> str:
        match = re.search(pattern, page_html, re.IGNORECASE | re.DOTALL)
        if not match:
            return ""
        fragment = str(match.group("content") or "")
        text = re.sub(r"<[^>]+>", "", fragment)
        return html.unescape(re.sub(r"\s+", " ", text)).strip()

    def _extract_publish_time(self, page_html: str) -> str:
        publish_time = self._extract_html_text_fragment(
            page_html,
            r'<[^>]+id="publish_time"[^>]*>(?P<content>.*?)</[^>]+>',
        )
        if publish_time:
            return publish_time

        timestamp_match = re.search(r"\b(?:ct|publish_time)\s*=\s*[\"']?(\d{10})[\"']?", page_html, re.IGNORECASE)
        if timestamp_match:
            return format_datetime(int(timestamp_match.group(1)))
        return ""

    async def resolve_article(self, url: str) -> dict[str, str]:
        normalized_url = normalize_url(url)
        headers = {
            "User-Agent": str(BILI_HEADERS.get("User-Agent") or ""),
            "Referer": "https://mp.weixin.qq.com/",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        async with self._make_client(headers=headers) as client:
            response = await client.get(normalized_url)
        response.raise_for_status()

        page_html = response.text
        parser = WechatArticleContentParser()
        parser.feed(page_html)
        content_text = parser.get_text()

        title = (
            self._extract_meta(page_html, "og:title")
            or self._extract_html_text_fragment(
                page_html,
                r'<[^>]+id="activity-name"[^>]*>(?P<content>.*?)</[^>]+>',
            )
            or self._extract_html_text_fragment(page_html, r"<title>(?P<content>.*?)</title>")
        )
        author = (
            self._extract_html_text_fragment(
                page_html,
                r'<[^>]+id="js_name"[^>]*>(?P<content>.*?)</[^>]+>',
            )
            or self._extract_meta(page_html, "author")
        )
        digest = self._extract_meta(page_html, "description")
        publish_time = self._extract_publish_time(page_html)

        if not title and not digest and not content_text:
            raise ValueError("微信文章内容解析失败")

        return {
            "title": title or "未知标题",
            "author": author or "未知作者",
            "digest": digest or "",
            "publish_time": publish_time or "",
            "content_text": content_text or digest or "",
            "source_url": str(response.url),
        }

    async def build_wechat_report(self, url: str) -> str:
        article = await self.resolve_article(url)
        cfg = self._get_cfg()
        lines = [
            "[Platform] wechat",
            "[Type] article",
            f"[Title] {article.get('title') or ''}",
            f"[URL] {article.get('source_url') or url}",
            f"[Author] {article.get('author') or ''}",
            f"[Publish Time] {article.get('publish_time') or ''}",
        ]
        digest = str(article.get("digest") or "").strip()
        if digest:
            lines.extend(["", "[Digest]", truncate_text(digest, cfg.MAX_CONTENT_CHARS, 1200)])
        content_text = str(article.get("content_text") or "").strip()
        if content_text:
            lines.extend(["", "[Content]", truncate_text(content_text, cfg.MAX_CONTENT_CHARS, 6000)])
        return "\n".join(lines)
