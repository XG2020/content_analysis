from __future__ import annotations

import asyncio
import html as html_lib
import json
import re
import time
from html.parser import HTMLParser
from typing import Any, Optional, Callable

from .common import (
    ZHIHU_HEADERS,
    format_count,
    merge_cookie_header,
    parse_cookie_header,
)
from .constants import (
    ZHIHU_ANSWER_RE,
    ZHIHU_ARTICLE_RE,
    ZHIHU_QUESTION_RE,
    ZHIHU_URL_RE,
)

class ZhihuHtmlToMarkdown(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.output: list[str] = []
        self.tag_stack: list[str] = []
        self.list_depth = 0
        self.in_pre = False
        self.in_code = False
        self.in_link = False
        self.link_href = ""
        self.link_text = ""
        self.skip_tag = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        attr_dict = dict(attrs)
        if tag in ("script", "style", "noscript", "svg"):
            self.skip_tag = True
            return
        self.tag_stack.append(tag)

        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.output.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "p":
            self.output.append("\n\n")
        elif tag == "br":
            self.output.append("\n")
        elif tag == "hr":
            self.output.append("\n\n---\n\n")
        elif tag in ("strong", "b"):
            self.output.append("**")
        elif tag in ("em", "i"):
            self.output.append("*")
        elif tag == "a":
            self.in_link = True
            self.link_href = attr_dict.get("href") or ""
            self.link_text = ""
        elif tag == "img":
            alt = attr_dict.get("alt") or ""
            src = attr_dict.get("data-original") or attr_dict.get("src") or ""
            if src and not src.startswith("data:image/svg"):
                self.output.append(f"![{alt}]({src})")
        elif tag in ("ul", "ol"):
            self.list_depth += 1
            self.output.append("\n")
        elif tag == "li":
            indent = "  " * max(0, self.list_depth - 1)
            bullet = "- "
            if len(self.tag_stack) >= 2 and self.tag_stack[-2] == "ol":
                bullet = "1. "
            self.output.append(f"\n{indent}{bullet}")
        elif tag == "blockquote":
            self.output.append("\n\n> ")
        elif tag == "pre":
            self.in_pre = True
            self.output.append("\n\n```\n")
        elif tag == "code" and not self.in_pre:
            self.in_code = True
            self.output.append("`")

    def handle_endtag(self, tag: str) -> None:
        if self.skip_tag:
            if tag in ("script", "style", "noscript", "svg"):
                self.skip_tag = False
            return
        if self.tag_stack and self.tag_stack[-1] == tag:
            self.tag_stack.pop()

        if tag == "p":
            self.output.append("\n")
        elif tag in ("strong", "b"):
            self.output.append("**")
        elif tag in ("em", "i"):
            self.output.append("*")
        elif tag == "a":
            text = self.link_text.strip()
            href = self.link_href.strip()
            if text and href:
                self.output.append(f"[{text}]({href})")
            elif text:
                self.output.append(text)
            self.in_link = False
            self.link_href = ""
            self.link_text = ""
        elif tag in ("ul", "ol"):
            self.list_depth = max(0, self.list_depth - 1)
            self.output.append("\n")
        elif tag == "blockquote":
            self.output.append("\n")
        elif tag == "pre":
            self.in_pre = False
            self.output.append("\n```\n")
        elif tag == "code" and self.in_code:
            self.in_code = False
            self.output.append("`")

    def handle_data(self, data: str) -> None:
        if self.skip_tag:
            return
        if self.in_link:
            self.link_text += data
            return
        if self.in_pre:
            self.output.append(data)
            return
        self.output.append(html_lib.unescape(data))

    def get_markdown(self) -> str:
        result = "".join(self.output)
        result = re.sub(r"\n{3,}", "\n\n", result)
        lines = [line.rstrip() for line in result.splitlines()]
        return "\n".join(lines).strip()


class ZhihuService:
    def __init__(
        self,
        *,
        get_cfg: Callable[[], Any],
        make_client: Callable[..., Any],
    ) -> None:
        self._get_cfg = get_cfg
        self._make_client = make_client
        self._rate_lock = asyncio.Lock()
        self._last_request_ts = 0.0

    def zhihu_html_to_markdown(self, html_content: str) -> str:
        parser = ZhihuHtmlToMarkdown()
        parser.feed(html_content or "")
        return parser.get_markdown()

    def _get_headers(self) -> dict[str, str]:
        headers = dict(ZHIHU_HEADERS)
        cookie = str(self._get_cfg().ZHIHU_COOKIE or "").strip()
        cookie_dict = parse_cookie_header(cookie)
        if cookie_dict:
            headers = merge_cookie_header(headers, cookie_dict)
        elif cookie:
            headers["Cookie"] = cookie
        headers.setdefault(
            "Accept",
            "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
        )
        return headers

    async def _rate_limit(self) -> None:
        async with self._rate_lock:
            now = time.monotonic()
            elapsed = now - self._last_request_ts
            if elapsed < 0.3:
                await asyncio.sleep(0.3 - elapsed)
            self._last_request_ts = time.monotonic()

    async def _fetch_json(self, url: str, params: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
        await self._rate_limit()
        async with self._make_client(headers=self._get_headers()) as client:
            response = await client.get(url, params=params)
        if response.status_code in (401, 403):
            raise ValueError("知乎接口鉴权失败或触发风控")
        if response.status_code == 404:
            return None
        if response.status_code == 429:
            await asyncio.sleep(2)
            async with self._make_client(headers=self._get_headers()) as client:
                response = await client.get(url, params=params)
        if response.status_code != 200:
            return None
        data = response.json()
        return data if isinstance(data, dict) else None

    async def _fetch_page_html(self, url: str) -> Optional[str]:
        await self._rate_limit()
        async with self._make_client(headers=self._get_headers()) as client:
            response = await client.get(url)
        if response.status_code == 404:
            return None
        if response.status_code == 429:
            await asyncio.sleep(2)
            async with self._make_client(headers=self._get_headers()) as client:
                response = await client.get(url)
        if response.status_code != 200:
            return None

        page_html = response.text
        if "id=\"zh-zse-ck\"" in page_html and "欢迎来到知乎" in page_html:
            return None
        return page_html

    def _extract_initial_state(self, page_html: str) -> Optional[dict[str, Any]]:
        patterns = [
            r'<script[^>]+id="js-initialData"[^>]*>(?P<data>.*?)</script>',
            r"<script[^>]+id='js-initialData'[^>]*>(?P<data>.*?)</script>",
            r"window\.__INITIAL_STATE__\s*=\s*(?P<data>\{.*?\})\s*;",
        ]
        for pattern in patterns:
            match = re.search(pattern, page_html, re.IGNORECASE | re.DOTALL)
            if not match:
                continue
            payload = html_lib.unescape(match.group("data")).strip()
            if not payload:
                continue
            try:
                data = json.loads(payload)
            except Exception:
                continue
            if isinstance(data, dict):
                return data
        return None

    def _initial_entities(self, initial_state: Optional[dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(initial_state, dict):
            return {}
        root = initial_state.get("initialState") if isinstance(initial_state.get("initialState"), dict) else initial_state
        entities = root.get("entities") or {}
        return entities if isinstance(entities, dict) else {}

    def _find_entity_by_id(self, entity_map: Any, content_id: str) -> Optional[dict[str, Any]]:
        if not isinstance(entity_map, dict):
            return None
        direct = entity_map.get(content_id)
        if isinstance(direct, dict):
            return direct
        for value in entity_map.values():
            if not isinstance(value, dict):
                continue
            current_id = str(value.get("id") or value.get("answerId") or value.get("articleId") or "").strip()
            if current_id == content_id:
                return value
        return None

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
                return html_lib.unescape(match.group(1)).strip()
        return ""

    def _extract_title_from_html(self, page_html: str) -> str:
        if title := self._extract_meta(page_html, "og:title"):
            return title
        match = re.search(r"<title>(.*?)</title>", page_html, re.IGNORECASE | re.DOTALL)
        if not match:
            return ""
        return html_lib.unescape(match.group(1)).strip()

    def _build_content_result(
        self,
        *,
        content_type: str,
        content_id: str,
        title: str,
        content_html: str,
        author_name: str,
        voteup_count: Any,
        comment_count: Any,
        source_url: str,
    ) -> dict[str, Any]:
        return {
            "type": content_type,
            "id": content_id,
            "title": title or "未知标题",
            "content_html": content_html or "",
            "author_name": author_name or "匿名用户",
            "voteup_count": voteup_count or 0,
            "comment_count": comment_count or 0,
            "source_url": source_url,
        }

    def _extract_answer_from_state(self, initial_state: Optional[dict[str, Any]], content_id: str) -> Optional[dict[str, Any]]:
        entities = self._initial_entities(initial_state)
        answers = entities.get("answers") or {}
        answer = self._find_entity_by_id(answers, content_id)
        if not answer:
            return None

        questions = entities.get("questions") or {}
        question_ref = answer.get("question")
        if isinstance(question_ref, dict):
            question = question_ref
            question_id = str(question_ref.get("id") or "")
        else:
            question_id = str(question_ref or "")
            question = questions.get(question_id) if isinstance(questions, dict) else {}
        question = question if isinstance(question, dict) else {}

        author = answer.get("author") or {}
        author_name = author.get("name") if isinstance(author, dict) else str(author or "")
        return self._build_content_result(
            content_type="answer",
            content_id=str(answer.get("id") or content_id),
            title=str(question.get("title") or "未知问题"),
            content_html=str(answer.get("content") or answer.get("excerpt") or ""),
            author_name=str(author_name or ""),
            voteup_count=answer.get("voteup_count") or answer.get("voteupCount"),
            comment_count=answer.get("comment_count") or answer.get("commentCount"),
            source_url=f"https://www.zhihu.com/question/{question_id}/answer/{content_id}" if question_id else "",
        )

    def _extract_article_from_state(self, initial_state: Optional[dict[str, Any]], content_id: str) -> Optional[dict[str, Any]]:
        entities = self._initial_entities(initial_state)
        articles = entities.get("articles") or {}
        article = self._find_entity_by_id(articles, content_id)
        if not article:
            return None

        author = article.get("author") or {}
        author_name = author.get("name") if isinstance(author, dict) else str(author or "")
        return self._build_content_result(
            content_type="article",
            content_id=str(article.get("id") or content_id),
            title=str(article.get("title") or "未知文章"),
            content_html=str(article.get("content") or article.get("excerpt") or ""),
            author_name=str(author_name or ""),
            voteup_count=article.get("voteup_count") or article.get("voteupCount"),
            comment_count=article.get("comment_count") or article.get("commentCount"),
            source_url=f"https://zhuanlan.zhihu.com/p/{content_id}",
        )

    def _extract_question_from_state(self, initial_state: Optional[dict[str, Any]], content_id: str) -> Optional[dict[str, Any]]:
        entities = self._initial_entities(initial_state)
        questions = entities.get("questions") or {}
        question = self._find_entity_by_id(questions, content_id)
        answers = entities.get("answers") or {}
        if not question and not answers:
            return None

        question = question if isinstance(question, dict) else {}
        candidate_answer: Optional[dict[str, Any]] = None
        answer_ids = question.get("answers") or question.get("answerIds") or []
        if isinstance(answer_ids, list):
            for answer_id in answer_ids:
                candidate_answer = self._find_entity_by_id(answers, str(answer_id))
                if candidate_answer:
                    break
        if not candidate_answer and isinstance(answers, dict):
            for value in answers.values():
                if not isinstance(value, dict):
                    continue
                question_ref = value.get("question")
                question_id = ""
                if isinstance(question_ref, dict):
                    question_id = str(question_ref.get("id") or "")
                else:
                    question_id = str(question_ref or "")
                if question_id == content_id:
                    candidate_answer = value
                    break
        if not candidate_answer:
            return None

        author = candidate_answer.get("author") or {}
        author_name = author.get("name") if isinstance(author, dict) else str(author or "")
        return self._build_content_result(
            content_type="answer",
            content_id=str(candidate_answer.get("id") or ""),
            title=str(question.get("title") or "未知问题"),
            content_html=str(candidate_answer.get("content") or candidate_answer.get("excerpt") or ""),
            author_name=str(author_name or ""),
            voteup_count=candidate_answer.get("voteup_count") or candidate_answer.get("voteupCount"),
            comment_count=candidate_answer.get("comment_count") or candidate_answer.get("commentCount"),
            source_url=f"https://www.zhihu.com/question/{content_id}/answer/{candidate_answer.get('id', '')}",
        )

    async def _fetch_content_from_page(self, content_type: str, content_id: str) -> Optional[dict[str, Any]]:
        source_url = {
            "answer": f"https://www.zhihu.com/answer/{content_id}",
            "article": f"https://zhuanlan.zhihu.com/p/{content_id}",
            "question": f"https://www.zhihu.com/question/{content_id}",
        }.get(content_type, "")
        if not source_url:
            return None

        page_html = await self._fetch_page_html(source_url)
        if not page_html:
            return None

        initial_state = self._extract_initial_state(page_html)
        if content_type == "answer":
            if result := self._extract_answer_from_state(initial_state, content_id):
                if result.get("source_url") and "/question/0/" not in str(result.get("source_url")):
                    return result
                result["source_url"] = source_url
                return result
        elif content_type == "article":
            if result := self._extract_article_from_state(initial_state, content_id):
                return result
        elif content_type == "question":
            if result := self._extract_question_from_state(initial_state, content_id):
                return result

        title = self._extract_title_from_html(page_html)
        description = self._extract_meta(page_html, "description")
        if not title and not description:
            return None
        return self._build_content_result(
            content_type="article" if content_type == "article" else "answer",
            content_id=content_id,
            title=title,
            content_html=f"<p>{html_lib.escape(description)}</p>" if description else "",
            author_name="",
            voteup_count=0,
            comment_count=0,
            source_url=source_url,
        )

    async def fetch_zhihu_content(self, content_type: str, content_id: str) -> Optional[dict[str, Any]]:
        cookie = str(self._get_cfg().ZHIHU_COOKIE or "").strip()
        api_error: Optional[Exception] = None

        if content_type == "answer":
            try:
                data = await self._fetch_json(
                    f"https://www.zhihu.com/api/v4/answers/{content_id}",
                    params={
                        "include": (
                            "content,voteup_count,comment_count,"
                            "author.name,author.avatar_url,author.headline,"
                            "question.id,question.title,question.detail"
                        )
                    },
                )
                if data:
                    author = data.get("author", {})
                    question = data.get("question", {})
                    return {
                        "type": "answer",
                        "id": str(data.get("id", content_id)),
                        "title": question.get("title", "未知问题"),
                        "content_html": data.get("content", ""),
                        "author_name": author.get("name", "匿名用户"),
                        "voteup_count": data.get("voteup_count", 0),
                        "comment_count": data.get("comment_count", 0),
                        "source_url": f"https://www.zhihu.com/question/{question.get('id', '')}/answer/{content_id}",
                    }
            except Exception as exc:
                api_error = exc
            if page_result := await self._fetch_content_from_page(content_type, content_id):
                return page_result
            if not cookie:
                raise ValueError("未配置知乎 Cookie，且页面兜底抓取失败")
            if api_error:
                raise ValueError(f"知乎内容获取失败：{api_error}")
            return None

        if content_type == "article":
            try:
                data = await self._fetch_json(f"https://api.zhihu.com/articles/{content_id}")
                if not data:
                    data = await self._fetch_json(f"https://www.zhihu.com/api/v4/articles/{content_id}")
                if data:
                    author = data.get("author", {})
                    return {
                        "type": "article",
                        "id": str(data.get("id", content_id)),
                        "title": data.get("title", "未知文章"),
                        "content_html": data.get("content", ""),
                        "author_name": author.get("name", "匿名用户"),
                        "voteup_count": data.get("voteup_count", 0),
                        "comment_count": data.get("comment_count", 0),
                        "source_url": f"https://zhuanlan.zhihu.com/p/{content_id}",
                    }
            except Exception as exc:
                api_error = exc
            if page_result := await self._fetch_content_from_page(content_type, content_id):
                return page_result
            if not cookie:
                raise ValueError("未配置知乎 Cookie，且页面兜底抓取失败")
            if api_error:
                raise ValueError(f"知乎内容获取失败：{api_error}")
            return None

        if content_type == "question":
            try:
                data = await self._fetch_json(
                    f"https://www.zhihu.com/api/v4/questions/{content_id}/answers",
                    params={
                        "limit": "1",
                        "sort_by": "default",
                        "include": (
                            "content,voteup_count,comment_count,"
                            "author.name,author.avatar_url,author.headline,"
                            "question.id,question.title"
                        ),
                    },
                )
                if data:
                    answers = data.get("data") or []
                    if isinstance(answers, list) and answers:
                        answer = answers[0] or {}
                        author = answer.get("author", {})
                        question = answer.get("question", {})
                        return {
                            "type": "answer",
                            "id": str(answer.get("id", "")),
                            "title": question.get("title", "未知问题"),
                            "content_html": answer.get("content", ""),
                            "author_name": author.get("name", "匿名用户"),
                            "voteup_count": answer.get("voteup_count", 0),
                            "comment_count": answer.get("comment_count", 0),
                            "source_url": f"https://www.zhihu.com/question/{content_id}/answer/{answer.get('id', '')}",
                        }
            except Exception as exc:
                api_error = exc
            if page_result := await self._fetch_content_from_page(content_type, content_id):
                return page_result
            if not cookie:
                raise ValueError("未配置知乎 Cookie，且页面兜底抓取失败")
            if api_error:
                raise ValueError(f"知乎内容获取失败：{api_error}")
            return None

        raise ValueError(f"不支持的知乎内容类型: {content_type}")

    def detect_zhihu_content(self, url: str) -> tuple[str, str]:
        if match := ZHIHU_ANSWER_RE.search(url):
            return "answer", match.group(1)
        if match := ZHIHU_ARTICLE_RE.search(url):
            return "article", match.group(1)
        if match := ZHIHU_QUESTION_RE.search(url):
            return "question", match.group(1)
        raise ValueError("无法识别知乎链接类型")

    async def build_zhihu_report(self, url: str) -> str:
        content_type, content_id = self.detect_zhihu_content(url)
        content = await self.fetch_zhihu_content(content_type, content_id)
        if not content:
            raise ValueError("未能获取知乎内容，可能是 Cookie 失效、内容不存在或接口受限")

        markdown = self.zhihu_html_to_markdown(str(content.get("content_html") or ""))
        if not markdown:
            markdown = re.sub(r"<[^>]+>", "", str(content.get("content_html") or ""))
        
        cfg = self._get_cfg()
        # 这里可以使用 plugin.py 传入的 truncate_text 逻辑，或者自己实现
        # 为了保持一致性，我们在 plugin.py 中传入这些工具函数

        return "\n".join(
            [
                "[Platform] zhihu",
                f"[Type] {content.get('type') or content_type}",
                f"[Title] {content.get('title') or ''}",
                f"[URL] {content.get('source_url') or url}",
                f"[Author] {content.get('author_name') or ''}",
                f"[Voteups] {format_count(content.get('voteup_count'))}",
                f"[Comments] {format_count(content.get('comment_count'))}",
                "",
                "[Content Markdown]",
                markdown,
                "",
                "Use the markdown above as the source material for summarization or QA.",
            ]
        )
