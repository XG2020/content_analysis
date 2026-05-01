import re

BILI_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:bilibili\.com/video/[^\s'\"<>]+|b23\.tv/[^\s'\"<>]+)",
    re.IGNORECASE,
)
BILI_BVID_RE = re.compile(r"(?<![0-9A-Za-z])(BV[0-9A-Za-z]{10})(?![0-9A-Za-z])", re.IGNORECASE)
BILI_AID_RE = re.compile(r'"aid"\s*:\s*(\d+)', re.IGNORECASE)

ZHIHU_ANSWER_RE = re.compile(
    r"https?://(?:www\.)?zhihu\.com/question/\d+/answer/(\d+)", re.IGNORECASE
)
ZHIHU_ARTICLE_RE = re.compile(
    r"https?://zhuanlan\.zhihu\.com/p/(\d+)", re.IGNORECASE
)
ZHIHU_QUESTION_RE = re.compile(
    r"https?://(?:www\.)?zhihu\.com/question/(\d+)(?:/(?:\?|$|\S))?",
    re.IGNORECASE,
)
ZHIHU_URL_RE = re.compile(r"https?://[^\s<>\"]*(?:zhihu\.com|zhuanlan\.zhihu\.com)[^\s<>\"]*")

DOUYIN_SHORT_RE = re.compile(
    r"(?:https?://)?(?:v|jx)\.douyin\.com/[a-zA-Z0-9_\-]+/?",
    re.IGNORECASE,
)
DOUYIN_LONG_RE = re.compile(
    r"(?:https?://)?(?:(?:www\.)?douyin\.com/(?:video|note)/\d+|"
    r"(?:www\.)?douyin\.com/jingxuan/?\?[^\s'\"<>]*(?:modal_id|aweme_id|item_id|video_id|note_id|id)=\d+[^\s'\"<>]*|"
    r"(?:www\.)?iesdouyin\.com/share/(?:slides|video|note)/\d+|"
    r"m\.douyin\.com/share/(?:slides|video|note)/\d+|"
    r"jingxuan\.douyin\.com/m/(?:slides|video|note)/\d+)",
    re.IGNORECASE,
)

XHS_SHORT_RE = re.compile(
    r"(?:https?://)?(?:www\.)?xhslink\.com/[A-Za-z0-9._?%&+=/#@-]+",
    re.IGNORECASE,
)
XHS_LONG_RE = re.compile(
    r"(?:https?://)?(?:www\.)?xiaohongshu\.com/(?:explore|discovery/item)/"
    r"[0-9a-zA-Z]+[A-Za-z0-9._%?&+=/#@-]*",
    re.IGNORECASE,
)
XHS_NOTE_ID_RE = re.compile(
    r"/(?:explore|discovery/item)/(?P<id>[0-9a-zA-Z]+)",
    re.IGNORECASE,
)

WECHAT_ARTICLE_RE = re.compile(
    r"https?://mp\.weixin\.qq\.com/s/[^\s'\"<>]+",
    re.IGNORECASE,
)

WBI_MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40, 61,
    26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36,
    20, 34, 44, 52,
]
