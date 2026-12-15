from __future__ import annotations

import asyncio
import time
from functools import lru_cache
from urllib.parse import urlparse
from pathlib import Path
from typing import Any, Optional

from pydantic import Field, field_validator
from nekro_agent.core.config import config as core_config
from nekro_agent.services.agent.openai import gen_openai_chat_response
from nekro_agent.adapters.onebot_v11.core.bot import get_bot
from nekro_agent.api import core
from nekro_agent.api.message import ChatMessage
from nekro_agent.api.plugin import (
    ConfigBase,
    ExtraField,
    NekroPlugin,
    SandboxMethodType,
)
from nekro_agent.api.schemas import AgentCtx

from .common import (
    DOUYIN_ANDROID_HEADERS,
    XHS_HEADERS,
    ensure_dir,
    make_client,
    normalize_url,
)
from .cookie_store import CookieStore
from .constants import (
    BILI_BVID_RE,
    BILI_AID_RE,
    BILI_SHORT_DOMAINS,
    BILI_URL_RE,
    NGA_URL_RE,
    TIEBA_URL_RE,
    XIAOHEIHE_URL_RE,
    DOUYIN_LONG_RE,
    DOUYIN_SHORT_RE,
    WECHAT_ARTICLE_RE,
    XHS_LONG_RE,
    XHS_SHORT_RE,
    ZHIHU_URL_RE,
    WECHAT_CHANNELS_URL_RE,
    ACFUN_URL_RE,
    YOUTUBE_URL_RE,
    TIKTOK_URL_RE,
    INSTAGRAM_URL_RE,
    TWITTER_URL_RE,
    IWARA_URL_RE,
    PIXIV_URL_RE,
    PIXIV_PID_RE,
    KUAISHOU_URL_RE,
    WEIBO_URL_RE,
)
from .utils import (
    download_remote_file_to_sandbox,
    get_platform_display_name,
    is_remote_image_ref,
    parse_onebot_chat_key,
    sanitize_clickable_urls,
    build_onebot_server_path,
)

# Services
from .bilibili_summary import BilibiliSummaryService
from .douyin_service import DouyinService
from .wechat_service import WechatService
from .xiaohongshu_service import XiaohongshuService
from .zhihu_service import ZhihuService
from .extended_service import ExtendedContentService

plugin = NekroPlugin(
    name="多平台内容解析",
    module_name="content_analysis",
    description="整合 B 站、知乎、抖音、小红书、微信文章、小黑盒、贴吧、NGA、微信视频号、AcFun、YouTube、TikTok、Instagram、Twitter/X、Iwara、Pixiv、快手、微博的链接解析与内容提取能力",
    author="XGGM",
    version="1.6.0",
    url="https://github.com/XG2020/content_analysis",
    allow_sleep=True,
    sleep_brief="用于读取 B 站、知乎、抖音、小红书、微信文章、小黑盒、贴吧、NGA、微信视频号、AcFun、YouTube、TikTok、Instagram、Twitter/X、Iwara、Pixiv、快手、微博链接内容，只在需要解析外部内容时激活。",
)


def _cookie_field(platform: str):
    return Field(
        default="",
        title=f"{platform} Cookie",
        description=f"可选，填写{platform}的 Cookie 请求头内容。更新或清空后，该平台旧缓存将失效。",
        json_schema_extra=ExtraField(is_secret=True, required=False).model_dump(),
    )


class ContentAgentConfig(ConfigBase):
    # 各平台独立开关：默认开启，升级后保持原有解析行为；关闭后自动识别会跳过该平台。
    ENABLE_BILIBILI: bool = Field(default=True, title="启用 B站解析", description="是否启用 B站链接识别、解析和总结")
    ENABLE_ZHIHU: bool = Field(default=True, title="启用知乎解析", description="是否启用知乎回答、文章和问题链接解析")
    ENABLE_DOUYIN: bool = Field(default=True, title="启用抖音解析", description="是否启用抖音链接解析和媒体提取")
    ENABLE_XIAOHONGSHU: bool = Field(default=True, title="启用小红书解析", description="是否启用小红书笔记链接解析和媒体提取")
    ENABLE_WECHAT_ARTICLE: bool = Field(default=True, title="启用微信文章解析", description="是否启用微信公众号文章链接解析")
    ENABLE_XIAOHEIHE: bool = Field(default=True, title="启用小黑盒解析", description="是否启用小黑盒帖子和游戏分享链接解析")
    ENABLE_TIEBA: bool = Field(default=True, title="启用百度贴吧解析", description="是否启用百度贴吧帖子链接解析")
    ENABLE_NGA: bool = Field(default=True, title="启用 NGA 解析", description="是否启用 NGA 帖子链接解析")
    ENABLE_WECHAT_CHANNELS: bool = Field(default=True, title="启用微信视频号解析", description="是否启用微信视频号链接解析")
    ENABLE_ACFUN: bool = Field(default=True, title="启用 AcFun 解析", description="是否启用 AcFun 视频和文章链接解析")
    ENABLE_YOUTUBE: bool = Field(default=True, title="启用 YouTube 解析", description="是否启用 YouTube 视频、Shorts 和直播链接解析")
    ENABLE_TIKTOK: bool = Field(default=True, title="启用 TikTok 解析", description="是否启用 TikTok 视频和图文链接解析")
    ENABLE_INSTAGRAM: bool = Field(default=True, title="启用 Instagram 解析", description="是否启用 Instagram 帖子、Reels 和视频链接解析")
    ENABLE_TWITTER: bool = Field(default=True, title="启用 Twitter / X 解析", description="是否启用 Twitter / X 状态链接解析")
    ENABLE_IWARA: bool = Field(default=True, title="启用 Iwara 解析", description="是否启用 Iwara 视频和图片链接解析")
    ENABLE_PIXIV: bool = Field(default=True, title="启用 Pixiv 解析", description="是否启用 Pixiv 插画链接解析")
    ENABLE_KUAISHOU: bool = Field(default=True, title="启用快手解析", description="是否启用快手和 Kwai 链接解析")
    ENABLE_WEIBO: bool = Field(default=True, title="启用微博解析", description="是否启用微博博文、视频和文章链接解析")

    BILIBILI_COOKIE: str = _cookie_field("B站")
    ZHIHU_COOKIE: str = _cookie_field("知乎")
    DOUYIN_COOKIE: str = _cookie_field("抖音")
    XIAOHONGSHU_COOKIE: str = _cookie_field("小红书")
    WECHAT_ARTICLE_COOKIE: str = _cookie_field("微信文章")
    XIAOHEIHE_COOKIE: str = _cookie_field("小黑盒")
    TIEBA_COOKIE: str = _cookie_field("百度贴吧")
    NGA_COOKIE: str = _cookie_field("NGA")
    WECHAT_CHANNELS_COOKIE: str = _cookie_field("微信视频号")
    ACFUN_COOKIE: str = _cookie_field("AcFun")
    YOUTUBE_COOKIE: str = _cookie_field("YouTube")
    TIKTOK_COOKIE: str = _cookie_field("TikTok")
    INSTAGRAM_COOKIE: str = _cookie_field("Instagram")
    TWITTER_COOKIE: str = _cookie_field("Twitter / X")
    IWARA_COOKIE: str = _cookie_field("Iwara")
    PIXIV_COOKIE: str = _cookie_field("Pixiv")
    KUAISHOU_COOKIE: str = _cookie_field("快手")
    WEIBO_COOKIE: str = _cookie_field("微博")

    REQUEST_TIMEOUT: int = Field(
        default=20,
        title="请求超时秒数",
        description="访问外部平台接口的统一超时设置",
    )
    ENABLE_DEFAULT_PROXY: bool = Field(
        default=True,
        title="启用默认代理",
        description="开启后跟随系统默认代理访问外部平台；关闭后本插件请求将直连",
    )
    MAX_CONTENT_CHARS: int = Field(
        default=16000,
        title="返回内容最大长度",
        description="长文本会被截断到这个长度，避免上下文过长",
    )
    MAX_TRANSCRIPT_SEGMENTS: int = Field(
        default=120,
        title="B站字幕最大段数",
        description="提取 B 站字幕时最多保留多少个分段",
    )
    ENABLE_BILIBILI_TRANSCRIPT: bool = Field(
        default=True,
        title="启用 B 站字幕提取",
        description="开启后会尝试从 B 站接口抓取字幕，供 Agent 总结视频内容",
    )
    BILIBILI_SUBTITLE_LANGS: str = Field(
        default="zh-CN,zh-Hans,zh,ai-zh,en,en-US",
        title="B站字幕语言优先级",
        description="按逗号分隔的语言代码优先级列表",
    )
    ENABLE_BILIBILI_ASR_FALLBACK: bool = Field(
        default=True,
        title="B站无字幕时启用音频转写",
        description="公开字幕不可用时，自动下载音频并调用必剪接口进行语音转写",
    )
    BILIBILI_AUDIO_QUALITY: str = Field(
        default="fast",
        title="B站音频下载质量",
        description="用于音频转写的下载质量，可选 fast / medium / slow",
    )
    BILIBILI_ASR_MAX_WAIT_SECONDS: int = Field(
        default=300,
        title="B站音频转写最长等待秒数",
        description="轮询必剪转写结果的最长等待时间",
        ge=30,
        le=1800,
    )
    MAX_FORWARD_MEDIA_ITEMS: int = Field(
        default=9,
        title="合并转发最大媒体数",
        description="单次合并转发最多附带多少个视频/图片文件",
        ge=1,
        le=20,
    )
    MAX_FORWARD_SUMMARY_CHARS: int = Field(
        default=1800,
        title="合并转发总结最大长度",
        description="发送到合并转发首节点中的总结文本最长保留字符数",
        ge=200,
        le=8000,
    )
    SUMMARY_MODEL: str = Field(
        default="default",
        title="总结内容模型组",
        description="用于总结链接内容的模型组名称，可在 `系统配置` -> `模型组` 选项卡配置",
        json_schema_extra=ExtraField(
            ref_model_groups=True,
            required=True,
            model_type="chat",
        ).model_dump(),
    )
    SUMMARY_PROMPT: str = Field(
        default="你是一个专业的内容分析助手。请根据提供的元数据和内容（如视频标题、描述、字幕或文章正文），用简洁生动的语言总结其核心内容、亮点和结论。如果内容包含多个部分，请分点列出。",
        title="总结提示词",
        description="生成内容总结时使用的系统提示词",
    )
    ENABLE_AUTO_PARSE_LINKS: bool = Field(
        default=False,
        title="开启全会话自动解析",
        description="开启时对所有会话自动解析；关闭时仅对白名单会话自动解析",
    )
    ENABLE_AUTO_PARSE_MEDIA_FORWARD: bool = Field(
        default=True,
        title="自动解析附带媒体发送",
        description="开启后，onebot_v11 会话中的自动解析会附带发送图片/视频；关闭后仅发送文字总结",
    )
    AUTO_PARSE_CHAT_WHITELIST: list[str] = Field(
        default=[],
        title="自动解析白名单会话",
        description="当自动解析总开关关闭时生效；仅在这些会话中自动解析链接，格式如 group_123456 或 private_78910",
        json_schema_extra=ExtraField(sub_item_name="会话").model_dump(),
    )

    @field_validator("AUTO_PARSE_CHAT_WHITELIST", mode="before")
    @classmethod
    def validate_auto_parse_chat_whitelist(cls, v: Any) -> list[str]:
        if isinstance(v, list):
            return [str(item).strip() for item in v if str(item).strip()]
        if isinstance(v, str):
            if not v.strip():
                return []
            return [key.strip() for key in v.strip().splitlines() if key.strip()]
        return []


@plugin.mount_config()
class _ContentAgentConfig(ContentAgentConfig):
    pass


def get_cfg() -> ContentAgentConfig:
    return plugin.get_config(ContentAgentConfig)


PLATFORM_CONFIG_FIELDS: dict[str, str] = {
    "bilibili": "ENABLE_BILIBILI",
    "zhihu": "ENABLE_ZHIHU",
    "douyin": "ENABLE_DOUYIN",
    "xiaohongshu": "ENABLE_XIAOHONGSHU",
    "wechat": "ENABLE_WECHAT_ARTICLE",
    "xiaoheihe": "ENABLE_XIAOHEIHE",
    "tieba": "ENABLE_TIEBA",
    "nga": "ENABLE_NGA",
    "wechat_channels": "ENABLE_WECHAT_CHANNELS",
    "acfun": "ENABLE_ACFUN",
    "youtube": "ENABLE_YOUTUBE",
    "tiktok": "ENABLE_TIKTOK",
    "instagram": "ENABLE_INSTAGRAM",
    "twitter": "ENABLE_TWITTER",
    "iwara": "ENABLE_IWARA",
    "pixiv": "ENABLE_PIXIV",
    "kuaishou": "ENABLE_KUAISHOU",
    "weibo": "ENABLE_WEIBO",
}
GENERIC_SOCIAL_PLATFORMS = {
    "wechat_channels", "acfun", "youtube", "tiktok", "instagram", "twitter", "iwara", "pixiv", "kuaishou", "weibo",
}
MEDIA_FORWARD_PLATFORMS = {
    "bilibili", "douyin", "xiaohongshu", "xiaoheihe", "tieba", "nga", *GENERIC_SOCIAL_PLATFORMS,
}

def _is_platform_enabled(platform: str) -> bool:
    field_name = PLATFORM_CONFIG_FIELDS.get(platform)
    return bool(getattr(get_cfg(), field_name, True)) if field_name else False


def _ensure_platform_enabled(platform: str) -> None:
    if not _is_platform_enabled(platform):
        raise ValueError(f"{get_platform_display_name(platform)}解析已关闭，请在插件配置中开启对应开关")


# Global service instances
_bilibili_summary_service: Optional[BilibiliSummaryService] = None
_zhihu_service: Optional[ZhihuService] = None
_douyin_service: Optional[DouyinService] = None
_wechat_service: Optional[WechatService] = None
_xiaohongshu_service: Optional[XiaohongshuService] = None
_extended_content_service: Optional[ExtendedContentService] = None

_auto_parse_message_cache: dict[str, float] = {}


@lru_cache(maxsize=1)
def _get_cookie_store() -> CookieStore:
    data_dir = getattr(plugin, "get_plugin_data_dir", None) or plugin.get_plugin_path
    return CookieStore(Path(data_dir()) / "runtime_cookies.json", get_cfg)


def _make_client(
    timeout: Optional[int] = None,
    headers: Optional[dict[str, str]] = None,
    *,
    use_runtime_cookies: bool = True,
):
    cfg = get_cfg()
    return make_client(
        request_timeout=cfg.REQUEST_TIMEOUT,
        default_proxy=getattr(core.config, "DEFAULT_PROXY", None) if cfg.ENABLE_DEFAULT_PROXY else None,
        timeout=timeout,
        headers=headers,
        cookie_store=_get_cookie_store() if use_runtime_cookies else None,
    )


def _get_model_group_config(model_group: Optional[str] = None) -> Any:
    cfg = get_cfg()
    mg_name = model_group or cfg.SUMMARY_MODEL
    try:
        return core_config.MODEL_GROUPS[mg_name]
    except KeyError:
        if mg_name != "default":
            try:
                return core_config.MODEL_GROUPS["default"]
            except KeyError:
                raise ValueError(f"模型组 '{mg_name}' 未找到，且默认模型组也不存在")
        raise ValueError(f"模型组 '{mg_name}' 未找到")


async def _summarize_content(content_text: str, model_group: Optional[str] = None) -> str:
    cfg = get_cfg()
    model_group_config = _get_model_group_config(model_group)

    try:
        response = await gen_openai_chat_response(
            model=model_group_config.CHAT_MODEL,
            messages=[
                {"role": "system", "content": cfg.SUMMARY_PROMPT},
                {"role": "user", "content": content_text},
            ],
            base_url=model_group_config.BASE_URL,
            api_key=model_group_config.API_KEY,
            stream_mode=False,
        )
        return response.response_content.strip()
    except Exception as e:
        core.logger.error(f"内容总结失败: {e}")
        raise RuntimeError(f"内容总结失败: {e}")


async def _summarize_content_with_prompt(
    content_text: str,
    *,
    system_prompt: str,
    model_group: Optional[str] = None,
) -> str:
    model_group_config = _get_model_group_config(model_group)

    try:
        response = await gen_openai_chat_response(
            model=model_group_config.CHAT_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content_text},
            ],
            base_url=model_group_config.BASE_URL,
            api_key=model_group_config.API_KEY,
            stream_mode=False,
        )
        return response.response_content.strip()
    except Exception as e:
        core.logger.error(f"内容总结失败: {e}")
        raise RuntimeError(f"内容总结失败: {e}")


def _get_media_cache_dir(_ctx: AgentCtx) -> Path:
    return ensure_dir(Path(_ctx.fs.shared_path) / "nekro_content_agent")


def _get_bilibili_summary_service() -> BilibiliSummaryService:
    global _bilibili_summary_service
    if _bilibili_summary_service is None:
        _bilibili_summary_service = BilibiliSummaryService(
            get_cfg=get_cfg,
            make_client=_make_client,
            get_cookie_store=_get_cookie_store,
            summarize_content=_summarize_content,
            summarize_content_with_prompt=_summarize_content_with_prompt,
            get_media_cache_dir=_get_media_cache_dir,
        )
    return _bilibili_summary_service


def _get_zhihu_service() -> ZhihuService:
    global _zhihu_service
    if _zhihu_service is None:
        _zhihu_service = ZhihuService(
            get_cfg=get_cfg,
            make_client=_make_client,
        )
    return _zhihu_service


def _get_douyin_service() -> DouyinService:
    global _douyin_service
    if _douyin_service is None:
        _douyin_service = DouyinService(
            get_cfg=get_cfg,
            make_client=_make_client,
        )
    return _douyin_service


def _get_xiaohongshu_service() -> XiaohongshuService:
    global _xiaohongshu_service
    if _xiaohongshu_service is None:
        _xiaohongshu_service = XiaohongshuService(
            get_cfg=get_cfg,
            make_client=_make_client,
        )
    return _xiaohongshu_service


def _get_extended_content_service() -> ExtendedContentService:
    global _extended_content_service
    if _extended_content_service is None:
        _extended_content_service = ExtendedContentService(
            get_cfg=get_cfg,
            make_client=_make_client,
        )
    return _extended_content_service


def _get_wechat_service() -> WechatService:
    global _wechat_service
    if _wechat_service is None:
        _wechat_service = WechatService(
            get_cfg=get_cfg,
            make_client=_make_client,
        )
    return _wechat_service


def _extract_first_supported_url(text_or_url: str, *, include_disabled: bool = False) -> tuple[str, str]:
    text = str(text_or_url or "").strip()
    if not text:
        raise ValueError("参数不能为空")

    patterns = [
        ("bilibili", BILI_URL_RE, False),
        ("zhihu", ZHIHU_URL_RE, False),
        ("douyin", DOUYIN_SHORT_RE, True),
        ("douyin", DOUYIN_LONG_RE, True),
        ("xiaoheihe", XIAOHEIHE_URL_RE, True),
        ("tieba", TIEBA_URL_RE, True),
        ("nga", NGA_URL_RE, True),
        ("xiaohongshu", XHS_SHORT_RE, True),
        ("xiaohongshu", XHS_LONG_RE, True),
        ("wechat", WECHAT_ARTICLE_RE, True),
        ("wechat_channels", WECHAT_CHANNELS_URL_RE, True),
        ("acfun", ACFUN_URL_RE, True),
        ("youtube", YOUTUBE_URL_RE, True),
        ("tiktok", TIKTOK_URL_RE, True),
        ("instagram", INSTAGRAM_URL_RE, True),
        ("twitter", TWITTER_URL_RE, True),
        ("iwara", IWARA_URL_RE, True),
        ("pixiv", PIXIV_URL_RE, True),
        ("kuaishou", KUAISHOU_URL_RE, True),
        ("weibo", WEIBO_URL_RE, True),
    ]
    for platform, pattern, should_normalize in patterns:
        match = pattern.search(text)
        if match:
            if not include_disabled and not _is_platform_enabled(platform):
                continue
            url = normalize_url(match.group(0)) if should_normalize else match.group(0)
            return platform, url

    pixiv_pid_match = PIXIV_PID_RE.search(text)
    if pixiv_pid_match and (include_disabled or _is_platform_enabled("pixiv")):
        return "pixiv", f"https://www.pixiv.net/artworks/{pixiv_pid_match.group(1)}"

    bvid_match = BILI_BVID_RE.search(text)
    if bvid_match and (include_disabled or _is_platform_enabled("bilibili")):
        return "bilibili", f"https://www.bilibili.com/video/{bvid_match.group(1).upper()}"

    aid_match = BILI_AID_RE.search(text)
    if aid_match and (include_disabled or _is_platform_enabled("bilibili")):
        return "bilibili", f"https://www.bilibili.com/video/av{aid_match.group(1)}"

    raise ValueError("未识别到受支持的平台链接，或该平台解析已关闭")


def _get_message_text(message: ChatMessage) -> str:
    content_text = getattr(message, "content_text", None)
    if isinstance(content_text, str) and content_text.strip():
        return content_text.strip()
    return str(message or "").strip()


def _make_auto_parse_cache_key(_ctx: AgentCtx, message: ChatMessage, text: str) -> str:
    message_id = str(getattr(message, "message_id", "") or "").strip()
    if message_id:
        return f"{_ctx.chat_key}:{message_id}"
    return f"{_ctx.chat_key}:{hash(text)}"


def _cleanup_auto_parse_cache(now_ts: Optional[float] = None) -> None:
    now = now_ts or time.time()
    expired_keys = [
        key
        for key, ts in _auto_parse_message_cache.items()
        if now - ts > 3600
    ]
    for key in expired_keys:
        _auto_parse_message_cache.pop(key, None)


def _extract_chat_session_key(chat_key: str) -> str:
    raw = str(chat_key or "").strip()
    if not raw:
        return ""
    if "-" in raw:
        return raw.split("-", 1)[1].strip()
    return raw


def _is_auto_parse_chat_allowed(chat_key: str) -> bool:
    cfg = get_cfg()
    if cfg.ENABLE_AUTO_PARSE_LINKS:
        return True
    whitelist = {
        _extract_chat_session_key(item)
        for item in cfg.AUTO_PARSE_CHAT_WHITELIST
        if _extract_chat_session_key(item)
    }
    return _extract_chat_session_key(chat_key) in whitelist


def _is_bilibili_video_url(url: str) -> bool:
    """区分 B站视频链接与动态、专栏、直播、收藏夹等特殊链接。"""
    parsed = urlparse(normalize_url(url))
    return parsed.hostname in BILI_SHORT_DOMAINS or "/video/" in parsed.path.lower()


def _extract_bilibili_mid(text: str) -> Optional[str]:
    raw = str(text or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        return raw

    import re

    match = re.search(r"space\.bilibili\.com/(\d+)", raw, re.IGNORECASE)
    return match.group(1) if match else None


@plugin.mount_on_user_message()
async def auto_parse_supported_links(_ctx: AgentCtx, message: ChatMessage) -> None:
    cfg = get_cfg()
    if not _is_auto_parse_chat_allowed(_ctx.chat_key):
        return
    if getattr(message, "is_self", False):
        return

    text = _get_message_text(message)
    if not text:
        return

    try:
        platform, _ = _extract_first_supported_url(text)
    except ValueError:
        return

    _cleanup_auto_parse_cache()
    cache_key = _make_auto_parse_cache_key(_ctx, message, text)
    if cache_key in _auto_parse_message_cache:
        return

    _auto_parse_message_cache[cache_key] = time.time()

    try:
        summary = await summarize_content_link(
            _ctx,
            text,
            include_transcript=cfg.ENABLE_BILIBILI_TRANSCRIPT,
            model_group=cfg.SUMMARY_MODEL,
        )
        reply_text = (
            f"【自动解析】检测到{get_platform_display_name(platform)}链接，摘要如下：\n\n"
            f"{sanitize_clickable_urls(summary.strip())}"
        )
        ref_msg_id = str(getattr(message, "message_id", "") or "").strip() or None
        if (
            cfg.ENABLE_AUTO_PARSE_MEDIA_FORWARD
            and _ctx.chat_key.startswith("onebot_v11-")
            and platform in MEDIA_FORWARD_PLATFORMS
        ):
            try:
                await send_supported_content_forward(
                    _ctx,
                    text,
                    summary=reply_text,
                    chat_key=_ctx.chat_key,
                )
            except Exception as media_exc:
                core.logger.warning(f"自动解析媒体发送失败，回退为文本发送: {media_exc}")
                await _ctx.ms.send_text(_ctx.chat_key, reply_text, _ctx, ref_msg_id=ref_msg_id)
        else:
            await _ctx.ms.send_text(_ctx.chat_key, reply_text, _ctx, ref_msg_id=ref_msg_id)
    except Exception as exc:
        _auto_parse_message_cache.pop(cache_key, None)
        core.logger.warning(f"自动解析链接失败: {exc}")


@plugin.mount_prompt_inject_method("content_link_tools")
async def content_link_tools_prompt(_ctx: AgentCtx) -> str:
    enabled = [name for name in PLATFORM_CONFIG_FIELDS if _is_platform_enabled(name)]
    display_names = ", ".join(get_platform_display_name(name) for name in enabled)
    tools = [
        f"parse_supported_content_link for enabled platforms: {display_names}",
        "summarize_content_link to get an AI summary of supported content",
        "get_bilibili_latest_video for creator latest uploads",
    ]
    if _ctx.adapter_key == "onebot_v11":
        tools.append("send_supported_content_forward to download available media and send a merged forward message with summary")
    return "Available external content tools: " + ", ".join(tools) + "."


@plugin.mount_sandbox_method(
    SandboxMethodType.AGENT,
    name="parse_supported_content_link",
    description="解析已启用平台的链接并返回结构化内容，支持 B站（视频、动态、专栏、Opus、直播、收藏夹）、知乎、抖音、小红书、微信文章、小黑盒、贴吧、NGA、微信视频号、AcFun、YouTube、TikTok、Instagram、Twitter/X、Iwara、Pixiv、快手、微博；适合后续总结与问答。",
)
async def parse_supported_content_link(
    _ctx: AgentCtx,
    text_or_url: str,
    include_transcript: bool = True,
) -> str:
    """解析一个已启用平台的内容链接，并返回供模型继续理解的结构化报告。

    Args:
        text_or_url (str): 包含受支持平台链接的文本，或单独的内容链接。
        include_transcript (bool): 解析 B 站视频时是否尽量包含字幕/转录文本。

    Returns:
        str: 包含平台、标题、作者、正文、媒体信息等内容的结构化文本报告。

    Raises:
        ValueError: 输入中没有受支持的链接，或链接所属平台已被关闭。
        Exception: 底层平台解析服务请求失败时，向上抛出原始异常。
    """
    platform, url = _extract_first_supported_url(text_or_url, include_disabled=True)
    _ensure_platform_enabled(platform)
    if platform == "bilibili":
        if _is_bilibili_video_url(url):
            return await _get_bilibili_summary_service().build_bilibili_report(_ctx, url, include_transcript=include_transcript)
        return await _get_extended_content_service().build_bilibili_special_report(url)
    if platform == "zhihu":
        return await _get_zhihu_service().build_zhihu_report(url)
    if platform == "douyin":
        return await _get_douyin_service().build_douyin_report(url)
    if platform == "xiaohongshu":
        return await _get_xiaohongshu_service().build_xiaohongshu_report(url)
    if platform == "wechat":
        return await _get_wechat_service().build_wechat_report(url)
    if platform == "xiaoheihe":
        return await _get_extended_content_service().build_xiaoheihe_report(url)
    if platform == "tieba":
        return await _get_extended_content_service().build_tieba_report(url)
    if platform == "nga":
        return await _get_extended_content_service().build_nga_report(url)
    if platform in GENERIC_SOCIAL_PLATFORMS:
        return await _get_extended_content_service().build_generic_report(platform, url)
    raise ValueError(f"暂不支持的平台: {platform}")


@plugin.mount_sandbox_method(
    SandboxMethodType.AGENT,
    name="summarize_content_link",
    description="自动解析已启用平台的链接并调用 LLM 生成精简总结。相比 parse_supported_content_link，它会额外调用模型进行总结。",
)
async def summarize_content_link(
    _ctx: AgentCtx,
    text_or_url: str,
    include_transcript: bool = True,
    model_group: Optional[str] = None,
) -> str:
    """解析内容链接并调用模型生成适合直接回复用户的摘要。

    Args:
        text_or_url (str): 包含受支持平台链接的文本，或单独的内容链接。
        include_transcript (bool): 解析 B 站视频时是否尽量使用字幕/转录文本。
        model_group (Optional[str]): 可选的模型组名称；为空时使用插件或系统默认模型。

    Returns:
        str: 面向用户的精简内容摘要，包含必要的来源与关键信息。

    Raises:
        ValueError: 输入中没有受支持的链接，或链接所属平台已被关闭。
        Exception: 内容解析或模型总结失败时，向上抛出原始异常。
    """
    platform, url = _extract_first_supported_url(text_or_url, include_disabled=True)
    _ensure_platform_enabled(platform)
    if platform == "bilibili" and _is_bilibili_video_url(url):
        return await _get_bilibili_summary_service().build_bilibili_structured_summary(
            _ctx,
            url,
            include_transcript=include_transcript,
            model_group=model_group,
        )

    report = await parse_supported_content_link(_ctx, text_or_url, include_transcript=include_transcript)
    return await _summarize_content(report, model_group=model_group)


@plugin.mount_sandbox_method(
    SandboxMethodType.AGENT,
    name="get_bilibili_latest_video",
    description="根据 B站 UID、空间链接或 UP 主昵称，获取 UP 主最新一条视频信息。",
)
async def get_bilibili_latest_video(_ctx: AgentCtx, up_input: str) -> str:
    """获取指定 B 站 UP 主最新发布的一条视频信息。

    Args:
        up_input (str): B 站用户 UID、个人空间链接或可搜索的 UP 主昵称。

    Returns:
        str: 包含 UP 主信息、最新视频标题、链接、发布时间、时长和简介的结构化文本。

    Raises:
        ValueError: 输入为空、未找到对应 UP 主，或该 UP 主没有可用的最新视频。
        Exception: B 站接口请求或数据解析失败时，向上抛出原始异常。
    """
    _ensure_platform_enabled("bilibili")
    raw = str(up_input or "").strip()
    if not raw:
        raise ValueError("up_input 不能为空")

    mid = _extract_bilibili_mid(raw)
    service = _get_bilibili_summary_service()

    if mid:
        up_info = await service.get_bili_up_info(mid)
    else:
        search_result = await service.search_bili_up(raw)
        if not search_result:
            raise ValueError("未找到对应的 B站 UP 主")
        mid = search_result["mid"]
        up_info = await service.get_bili_up_info(mid) or search_result

    if not mid:
        raise ValueError("无法解析 B站 UP 主 ID")

    latest_videos = await service.get_bili_latest_videos(mid, count=1)
    if not latest_videos:
        raise ValueError("未获取到该 UP 主的最新视频")

    latest = latest_videos[0]
    video_url = f"https://www.bilibili.com/video/{latest.get('bvid')}"
    from .common import format_datetime

    lines = [
        "[Platform] bilibili",
        "[Type] latest_video",
        f"[UP Name] {up_info.get('name') if isinstance(up_info, dict) else ''}",
        f"[UP UID] {mid}",
        f"[UP Sign] {up_info.get('sign') if isinstance(up_info, dict) else ''}",
        "",
        f"[Video Title] {latest.get('title') or ''}",
        f"[Video URL] {video_url}",
        f"[Publish Time] {format_datetime(latest.get('pubdate'))}",
        f"[Duration] {latest.get('duration') or ''}",
        "",
        "[Description]",
        str(latest.get("description") or "")[:2000],
    ]
    return "\n".join(lines)


@plugin.mount_sandbox_method(
    SandboxMethodType.TOOL,
    name="发送解析内容合并转发",
    description="发送解析内容及媒体文件：QQ 适配器走合并转发，其他适配器按 NekroAgent 标准消息顺序发送总结、图片和文件。",
)
async def send_supported_content_forward(
    _ctx: AgentCtx,
    text_or_url: str,
    summary: str = "",
    chat_key: str = "",
) -> str:
    """发送已解析内容及其可下载媒体。

    Args:
        text_or_url (str): 包含受支持平台链接的文本，或单独的内容链接。
        summary (str): 可选的发送摘要；为空时会先解析内容并自动生成摘要。
        chat_key (str): 可选的目标聊天标识；为空时使用当前上下文所在频道。

    Returns:
        str: 发送结果说明，包括目标频道、发送的媒体数量以及是否使用合并转发。

    Raises:
        ValueError: 缺少目标频道、链接不受支持或所属平台已被关闭。
        Exception: 媒体下载、适配器发送或合并转发失败时，向上抛出原始异常。
    """
    target_chat_key = str(chat_key or _ctx.chat_key or "").strip()
    if not target_chat_key:
        raise ValueError("缺少目标 chat_key")

    platform, url = _extract_first_supported_url(text_or_url, include_disabled=True)
    _ensure_platform_enabled(platform)
    cfg = get_cfg()

    # 如果未提供总结，则自动生成
    final_summary = summary.strip()
    if not final_summary:
        report = await parse_supported_content_link(_ctx, text_or_url)
        final_summary = await _summarize_content(report)

    # Build Media Bundle logic
    async def _build_bundle():
        max_items = max(1, int(cfg.MAX_FORWARD_MEDIA_ITEMS))
        if platform == "bilibili" and _is_bilibili_video_url(url):
            service = _get_bilibili_summary_service()
            resolved = await service.resolve_bili_url(url)
            view, bvid = await service.fetch_bili_view_from_resolved_url(resolved)
            cover_image_paths = []
            if str(view.get("pic")).strip():
                cover_image_paths.append(str(await _ctx.fs.mixed_forward_file(str(view.get("pic")).strip())))
            video_path = await service.download_bilibili_video_to_sandbox(_ctx, resolved, str(view.get("title") or bvid))
            return {
                "platform": "bilibili", "title": str(view.get("title") or ""),
                "author": str((view.get("owner") or {}).get("name") or ""),
                "source_url": resolved, "cover_image_paths": cover_image_paths,
                "video_paths": [video_path], "image_paths": [],
            }
        if platform == "bilibili":
            # 动态、专栏、Opus、直播、收藏夹等不是单个视频，不能走视频下载接口。
            service = _get_extended_content_service()
            result = await service.resolve_generic(platform, url)
            source_url = str(result.get("source_url") or url)
            headers = {"Referer": source_url, **service._generic_headers(platform)}
            image_urls = [str(item) for item in (result.get("image_urls") or [])[:max_items]]
            image_paths = []
            for idx, item in enumerate(image_urls):
                try:
                    image_paths.append(await download_remote_file_to_sandbox(
                        _ctx, item, _make_client, headers=headers,
                        filename_prefix=f"{result.get('title') or 'bilibili'}_{idx + 1}",
                    ))
                except Exception as media_exc:
                    core.logger.warning(f"B站特殊页面图片下载失败，跳过该媒体: {media_exc}")
            return {
                "platform": "bilibili", "title": str(result.get("title") or ""),
                "author": str(result.get("author") or ""), "source_url": source_url,
                "cover_image_paths": image_paths[:1], "video_paths": [],
                "image_paths": image_paths, "file_paths": [],
            }
        if platform == "douyin":
            service = _get_douyin_service()
            info = await service.resolve_douyin_media(url)
            douyin_source_url = str(info.get("source_url") or url)
            douyin_headers = {"Referer": douyin_source_url, **DOUYIN_ANDROID_HEADERS}
            if info.get("video_url"):
                cover_image_paths = []
                if info.get("cover_url"):
                    cover_image_paths.append(await download_remote_file_to_sandbox(_ctx, str(info["cover_url"]), _make_client, headers=douyin_headers, filename_prefix=f"{info.get('title') or 'douyin'}_cover"))
                video_path = await download_remote_file_to_sandbox(_ctx, str(info["video_url"]), _make_client, headers=douyin_headers, filename_prefix=f"{info.get('title') or 'douyin'}_video")
                return {
                    "platform": "douyin", "title": str(info.get("title") or ""), "author": str(info.get("author") or ""),
                    "source_url": douyin_source_url, "cover_image_paths": cover_image_paths, "video_paths": [video_path], "image_paths": [],
                }
            image_urls = [str(item) for item in (info.get("image_urls") or [])[:max_items]]
            if not image_urls: image_urls = [str(item) for item in (info.get("dynamic_urls") or [])[:max_items]]
            image_paths = await asyncio.gather(*[download_remote_file_to_sandbox(_ctx, item, _make_client, headers=douyin_headers, filename_prefix=f"{info.get('title') or 'douyin'}_{idx+1}") for idx, item in enumerate(image_urls)])
            return {
                "platform": "douyin", "title": str(info.get("title") or ""), "author": str(info.get("author") or ""),
                "source_url": douyin_source_url, "cover_image_paths": image_paths[:1], "video_paths": [], "image_paths": image_paths,
            }
        if platform == "xiaohongshu":
            service = _get_xiaohongshu_service()
            note = await service.resolve_xhs_note_result(url)
            xhs_source_url = str(note.get("source_url") or url)
            xhs_headers = {"Referer": "https://www.xiaohongshu.com/", **XHS_HEADERS}
            if note.get("video_url"):
                cover_image_paths = []
                if note.get("cover_url"):
                    cover_image_paths.append(await download_remote_file_to_sandbox(_ctx, str(note["cover_url"]), _make_client, headers=xhs_headers, filename_prefix=f"{note.get('title') or 'xhs'}_cover"))
                video_path = await download_remote_file_to_sandbox(_ctx, str(note["video_url"]), _make_client, headers=xhs_headers, filename_prefix=f"{note.get('title') or 'xhs'}_video")
                return {
                    "platform": "xiaohongshu", "title": str(note.get("title") or ""), "author": str(note.get("author") or ""),
                    "source_url": xhs_source_url, "cover_image_paths": cover_image_paths, "video_paths": [video_path], "image_paths": [],
                }
            image_urls = [str(item) for item in (note.get("image_urls") or [])[:max_items]]
            image_paths = await asyncio.gather(*[download_remote_file_to_sandbox(_ctx, item, _make_client, headers=xhs_headers, filename_prefix=f"{note.get('title') or 'xhs'}_{idx+1}") for idx, item in enumerate(image_urls)])
            return {
                "platform": "xiaohongshu", "title": str(note.get("title") or ""), "author": str(note.get("author") or ""),
                "source_url": xhs_source_url, "cover_image_paths": image_paths[:1], "video_paths": [], "image_paths": image_paths,
            }
        if platform in {"xiaoheihe", "tieba", "nga"}:
            service = _get_extended_content_service()
            if platform == "xiaoheihe":
                result = await service.resolve_xiaoheihe(url)
            else:
                result = await service.resolve_forum_media(platform, url)
            image_urls = [str(item) for item in (result.get("image_urls") or [])[:max_items]]
            image_paths = await asyncio.gather(*[
                download_remote_file_to_sandbox(
                    _ctx, item, _make_client,
                    headers={"Referer": str(result.get("source_url") or url)},
                    filename_prefix=f"{result.get('title') or platform}_{idx + 1}",
                )
                for idx, item in enumerate(image_urls)
            ])
            return {
                "platform": platform, "title": str(result.get("title") or ""),
                "author": str(result.get("author") or ""), "source_url": str(result.get("source_url") or url),
                "cover_image_paths": image_paths[:1], "video_paths": [], "image_paths": image_paths,
                "file_paths": [],
            }
        if platform in GENERIC_SOCIAL_PLATFORMS:
            service = _get_extended_content_service()
            result = await service.resolve_generic(platform, url)
            source_url = str(result.get("source_url") or url)
            headers = {"Referer": source_url, **service._generic_headers(platform)}
            image_urls = [str(item) for item in (result.get("image_urls") or [])[:max_items]]
            image_paths = []
            for idx, item in enumerate(image_urls):
                try:
                    image_paths.append(await download_remote_file_to_sandbox(
                        _ctx, item, _make_client, headers=headers,
                        filename_prefix=f"{result.get('title') or platform}_{idx + 1}",
                    ))
                except Exception as media_exc:
                    core.logger.warning(f"{platform} 图片下载失败，跳过该媒体: {media_exc}")
            video_paths = []
            video_url = str(result.get("video_url") or "")
            if video_url:
                try:
                    video_paths.append(await download_remote_file_to_sandbox(
                        _ctx, video_url, _make_client, headers=headers,
                        filename_prefix=f"{result.get('title') or platform}_video",
                    ))
                except Exception as media_exc:
                    core.logger.warning(f"{platform} 视频下载失败，回退为文字/封面: {media_exc}")
            return {
                "platform": platform, "title": str(result.get("title") or ""),
                "author": str(result.get("author") or ""), "source_url": source_url,
                "cover_image_paths": image_paths[:1], "video_paths": video_paths,
                "image_paths": image_paths, "file_paths": [],
            }
        if platform == "zhihu":
            service = _get_zhihu_service()
            ct, cid = service.detect_zhihu_content(url)
            content = await service.fetch_zhihu_content(ct, cid)
            return {
                "platform": "zhihu", "title": str(content.get("title") or ""), "author": str(content.get("author_name") or ""),
                "source_url": str(content.get("source_url") or url), "cover_image_paths": [], "video_paths": [], "image_paths": [],
            }
        if platform == "wechat":
            service = _get_wechat_service()
            article = await service.resolve_article(url)
            return {
                "platform": "wechat", "title": str(article.get("title") or ""), "author": str(article.get("author") or ""),
                "source_url": str(article.get("source_url") or url), "cover_image_paths": [], "video_paths": [], "image_paths": [],
            }
        raise ValueError(f"暂不支持的平台: {platform}")

    bundle = await _build_bundle()
    intro_text = f"[平台] {bundle.get('platform')}\n[标题] {bundle.get('title')}\n[作者] {bundle.get('author')}\n[链接] {bundle.get('source_url')}"
    summary_text = f"[标题] {bundle.get('title')}\n\n[解析总结]\n{sanitize_clickable_urls(final_summary[:cfg.MAX_FORWARD_SUMMARY_CHARS])}"
    
    cover_image_paths = bundle.get("cover_image_paths") or []
    image_paths = [p for p in (bundle.get("image_paths") or []) if p not in cover_image_paths]
    video_paths = bundle.get("video_paths") or []
    file_paths = bundle.get("file_paths") or []

    if target_chat_key.startswith("onebot_v11-"):
        def _build_node(text: str = "", imgs: Optional[list[str]] = None, vids: Optional[list[str]] = None):
            segs = []
            if text:
                segs.append({"type": "text", "data": {"text": text.strip()}})
            for img in (imgs or []):
                norm = img.strip()
                if not (is_remote_image_ref(norm) or norm.startswith(("base64://", "file://"))):
                    host_p = Path(_ctx.fs.get_file(norm))
                    ob_p = build_onebot_server_path(host_p)
                    norm = f"file://{ob_p}" if ob_p else (f"file://{norm}" if norm.startswith("/") else f"file:///{norm}")
                segs.append({"type": "image", "data": {"file": norm}})
            for vid in (vids or []):
                norm = vid.strip()
                if not norm.startswith(("http://", "https://", "file://")):
                    host_p = Path(_ctx.fs.get_file(norm))
                    ob_p = build_onebot_server_path(host_p)
                    norm = f"file://{ob_p}" if ob_p else (f"file://{norm}" if norm.startswith("/") else f"file:///{norm}")
                segs.append({"type": "video", "data": {"file": norm}})
            return segs

        nodes = [_build_node(text=intro_text, imgs=cover_image_paths)]
        for v in video_paths:
            nodes.append(_build_node(vids=[v]))
        for i in image_paths:
            nodes.append(_build_node(imgs=[i]))
        for f in file_paths:
            host_p = Path(_ctx.fs.get_file(f))
            ob_p = build_onebot_server_path(host_p)
            norm = f"file://{ob_p}" if ob_p else f"file://{f}"
            nodes.append([{"type": "file", "data": {"file": norm}}])
        nodes.append(_build_node(text=summary_text))

        bot = get_bot()
        if not bot:
            raise RuntimeError("OneBot 机器人未初始化")
        uin = str(getattr(bot, "self_id", ""))
        name = plugin.name
        try:
            info = await bot.call_api("get_login_info")
            if isinstance(info, dict):
                uin, name = str(info.get("user_id") or uin), str(info.get("nickname") or name)
        except Exception:
            pass

        payload = [{"type": "node", "data": {"uin": uin, "name": name, "content": node}} for node in nodes]
        ct, cid = parse_onebot_chat_key(target_chat_key)
        if ct == "group":
            await bot.call_api("send_group_forward_msg", group_id=int(cid), messages=payload)
        else:
            await bot.call_api("send_private_forward_msg", user_id=int(cid), messages=payload)
        return "ok"

    await _ctx.ms.send_text(target_chat_key, intro_text, _ctx)
    for p in cover_image_paths: await _ctx.ms.send_image(target_chat_key, p, _ctx)
    for p in video_paths: await _ctx.ms.send_file(target_chat_key, p, _ctx)
    for p in image_paths: await _ctx.ms.send_image(target_chat_key, p, _ctx)
    for p in file_paths: await _ctx.ms.send_file(target_chat_key, p, _ctx)
    await _ctx.ms.send_text(target_chat_key, summary_text, _ctx)
    return "ok"


@plugin.mount_collect_methods()
async def collect_content_agent_methods(_ctx: AgentCtx) -> list[Any]:
    return [
        parse_supported_content_link,
        summarize_content_link,
        get_bilibili_latest_video,
        send_supported_content_forward,
    ]


@plugin.mount_cleanup_method()
async def clean_up() -> None:
    global _bilibili_summary_service, _zhihu_service, _douyin_service, _wechat_service, _xiaohongshu_service, _extended_content_service
    _bilibili_summary_service = None
    _zhihu_service = None
    _douyin_service = None
    _wechat_service = None
    _xiaohongshu_service = None
    _extended_content_service = None
    _auto_parse_message_cache.clear()
    _get_cookie_store.cache_clear()
