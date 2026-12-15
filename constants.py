import re

BILI_SHORT_DOMAINS = ("b23.tv", "bili2233.cn", "bili23.cn", "bili33.cn")
_BILI_SHORT_DOMAIN_PATTERN = "|".join(map(re.escape, BILI_SHORT_DOMAINS))
BILI_URL_RE = re.compile(
    r"https?://(?:(?:www\.|m\.)?bilibili\.com/(?:video|read/cv|opus|dynamic|favlist|live|audio|space)|"
    rf"{_BILI_SHORT_DOMAIN_PATTERN})/[^\s'\"<>]+",
    re.IGNORECASE,
)
BILI_BVID_RE = re.compile(r"(?<![0-9A-Za-z])(BV[0-9A-Za-z]{10})(?![0-9A-Za-z])", re.IGNORECASE)
BILI_AID_RE = re.compile(r"(?<![0-9A-Za-z])av(\d+)(?![0-9A-Za-z])", re.IGNORECASE)
BILI_AID_JSON_RE = re.compile(r'"aid"\s*:\s*(\d+)', re.IGNORECASE)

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

# AstrBot continuous_message 兼容的社区平台链接
XIAOHEIHE_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?xiaoheihe\.cn/app/(?:bbs/link/[0-9A-Za-z]+|topic/game/[A-Za-z0-9_-]+/[0-9A-Za-z]+)"
    r"|(?:https?://)?api\.xiaoheihe\.cn/(?:v3/bbs/app/api/web/share\?[^\s<>]*link_id=[0-9A-Za-z]+|game/share_game_detail\?[^\s<>]*appid=[0-9A-Za-z]+[^\s<>]*)",
    re.IGNORECASE,
)
TIEBA_URL_RE = re.compile(
    r"https?://(?:tieba\.baidu\.com|www\.tieba\.baidu\.com)/p/\d+(?:\?[^\s<>]*)?",
    re.IGNORECASE,
)
NGA_URL_RE = re.compile(
    r"https?://(?:ngabbs\.com|nga\.178\.com|bbs\.nga\.cn)/read\.php\?[^\s<>]*tid=\d+[^\s<>]*",
    re.IGNORECASE,
)

WECHAT_CHANNELS_URL_RE = re.compile(
    r"https?://[^\s<>]*(?:channels\.weixin\.qq\.com|weixin\.qq\.com/sph/|finder\.video\.qq\.com)[^\s<>]*",
    re.IGNORECASE,
)
ACFUN_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?acfun\.cn/(?:v|a)/(?:ac)?\d+[^\s<>]*|"
    r"(?:https?://)?m\.acfun\.cn/v/?(?:ac)?\d+[^\s<>]*",
    re.IGNORECASE,
)
YOUTUBE_URL_RE = re.compile(
    r"(?:https?://)?(?:(?:www\.|m\.|music\.)?youtube\.com/(?:watch\?[^\s<>]*v=|shorts/|live/)[A-Za-z0-9_-]+[^\s<>]*|"
    r"youtu\.be/[A-Za-z0-9_-]+[^\s<>]*)",
    re.IGNORECASE,
)
TIKTOK_URL_RE = re.compile(
    r"(?:https?://)?(?:(?:www\.)?tiktok\.com/@[^\s<>/]+/(?:video|photo)/\d+[^\s<>]*|"
    r"(?:vm|vt)\.tiktok\.com/[A-Za-z0-9_-]+/?[^\s<>]*)",
    re.IGNORECASE,
)
INSTAGRAM_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:instagram\.com|instagr\.am)/(?:p|reel|tv)/[A-Za-z0-9_-]+[^\s<>]*",
    re.IGNORECASE,
)
TWITTER_URL_RE = re.compile(
    r"(?:https?://)?(?:(?:www\.|mobile\.)?(?:twitter\.com|x\.com))/[^\s<>/]+/status/\d+[^\s<>]*",
    re.IGNORECASE,
)
IWARA_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?iwara\.tv/(?:video|image)/[A-Za-z0-9_-]+[^\s<>]*",
    re.IGNORECASE,
)
PIXIV_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?pixiv\.net/(?:[a-z]{2}/)?artworks/\d+[^\s<>]*|"
    r"(?:https?://)?(?:www\.)?pixiv\.net/member_illust\.php\?[^\s<>]*illust_id=\d+[^\s<>]*",
    re.IGNORECASE,
)
PIXIV_PID_RE = re.compile(r"(?<![A-Za-z])(?:pixivid|pid)\s*(\d+)(?![A-Za-z0-9])", re.IGNORECASE)
WEIBO_URL_RE = re.compile(
    r"https?://(?:(?:(?:www|m)\.)?(?:weibo\.com|weibo\.cn)|video\.weibo\.com|mapp\.api\.weibo\.cn)/[^\s<>\"\']+|"
    r"https?://card\.weibo\.com/article/[^\s<>\"\']+",
    re.IGNORECASE,
)

KUAISHOU_URL_RE = re.compile(
    r"(?:https?://)?(?:(?:www\.)?kuaishou\.com/[^\s<>]*|v\.kuaishou\.com/[A-Za-z0-9._?%&+=/#-]+|"
    r"(?:www\.)?kwai\.com/[^\s<>]*|(?:v\.m\.)?chenzhongtech\.com/fw/[^\s<>]*)",
    re.IGNORECASE,
)
