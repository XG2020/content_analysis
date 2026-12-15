# content_analysis

## 提供能力

- `parse_supported_content_link`
  - 自动识别并解析：B站、知乎、抖音、小红书、微信文章、小黑盒、百度贴吧、NGA、微信视频号、AcFun、YouTube、TikTok、Instagram、Twitter/X、Iwara、Pixiv、快手、微博
  - B站支持视频、动态、专栏、Opus、直播、收藏夹等链接；视频返回元信息并优先抓取公开字幕，特殊页面返回公开正文和图片
  - B站视频短链支持 `bili2233.cn`、`bili23.cn`、`bili33.cn`，并保留对 `b23.tv` 的兼容
  - 知乎返回正文 Markdown，适合继续总结或问答
  - 抖音、小红书返回标题、作者、正文及公开可用的图片/视频媒体信息
  - 微信文章返回标题、作者、发布时间、摘要和正文文本
  - 小黑盒支持帖子、游戏详情及 API 分享链接；百度贴吧、NGA 支持帖子标题、作者、正文和页面图片提取
  - 微博参考 AstrBot 解析器补充 statuses/show、文章详情和视频 fid 接口；Pixiv 支持 artworks 链接及 `pid123` / `pixivid123` 文本；快手、AcFun、微信视频号及国际平台会优先读取页面公开初始状态、OpenGraph、Twitter Card、JSON-LD、canonical 等元数据；YouTube 额外尝试公开 oEmbed
  - 登录、地区限制、反爬或动态渲染导致页面不可读时，会保留规范化源链接并降级返回可用元数据，不把 HTML 错误页当作 JSON 抛出

- `summarize_content_link`
  - 自动解析并总结已启用平台的链接
  - B站链接会优先基于字幕/转写结果生成结构化的视频总结
  - 其他平台会调用 LLM 生成精简总结，适合快速了解内容

- `get_bilibili_latest_video`
  - 输入 `UID / 空间链接 / UP 主昵称`
  - 返回该 UP 主最新视频的结构化信息

- `send_supported_content_forward`
  - 所有适配器均可调用
  - 先解析链接并下载页面公开暴露的图片或明确的直链视频到本地沙盒
  - `onebot_v11` 会走 QQ 合并转发，其他适配器走 NekroAgent 标准发送流程
  - 媒体下载失败时会跳过失败媒体并保留文字总结，避免单个媒体阻断整条消息

- 自动解析相关平台链接
  - 可通过总开关、白名单和每个平台独立开关控制
  - 默认关闭，避免在群聊中产生额外打扰

## 平台开关

以下开关默认均为 `True`，可在插件配置中按平台单独关闭。关闭后自动识别会跳过该平台；显式调用工具会返回“该平台解析已关闭”。

- `ENABLE_BILIBILI`：B站
- `ENABLE_ZHIHU`：知乎
- `ENABLE_DOUYIN`：抖音
- `ENABLE_XIAOHONGSHU`：小红书
- `ENABLE_WECHAT_ARTICLE`：微信文章
- `ENABLE_XIAOHEIHE`：小黑盒
- `ENABLE_TIEBA`：百度贴吧
- `ENABLE_NGA`：NGA
- `ENABLE_WECHAT_CHANNELS`：微信视频号
- `ENABLE_ACFUN`：AcFun
- `ENABLE_YOUTUBE`：YouTube
- `ENABLE_TIKTOK`：TikTok
- `ENABLE_INSTAGRAM`：Instagram
- `ENABLE_TWITTER`：Twitter / X
- `ENABLE_IWARA`：Iwara
- `ENABLE_PIXIV`：Pixiv
- `ENABLE_KUAISHOU`：快手
- `ENABLE_WEIBO`：微博

## 配置项

- 各平台可选的 Cookie 配置见 [Cookie 持久化](#cookie-持久化)
- `REQUEST_TIMEOUT`：外部请求超时时间
- `ENABLE_DEFAULT_PROXY`：是否让本插件跟随系统默认代理访问外部平台
- `MAX_CONTENT_CHARS`：返回内容最大长度
- `MAX_TRANSCRIPT_SEGMENTS`：B站字幕最大保留段数
- `ENABLE_BILIBILI_TRANSCRIPT`：是否抓取 B站字幕
- `BILIBILI_SUBTITLE_LANGS`：B站字幕语言优先级
- `ENABLE_BILIBILI_ASR_FALLBACK`：公开字幕不可用时，是否自动下载音频并调用必剪接口转写
- `BILIBILI_AUDIO_QUALITY`：音频转写时使用的下载质量，可选 `fast / medium / slow`
- `BILIBILI_ASR_MAX_WAIT_SECONDS`：轮询必剪转写结果的最长等待时间
- `MAX_FORWARD_MEDIA_ITEMS`：单次合并转发最多附带的媒体数量
- `MAX_FORWARD_SUMMARY_CHARS`：合并转发首节点中总结文本的最大长度
- `SUMMARY_MODEL`：用于生成总结的模型组名称
- `SUMMARY_PROMPT`：生成内容总结时使用的系统提示词
- `ENABLE_AUTO_PARSE_LINKS`：开启时对所有会话自动回复解析总结，关闭时切换为白名单模式
- `ENABLE_AUTO_PARSE_MEDIA_FORWARD`：自动解析时是否附带发送媒体
- `AUTO_PARSE_CHAT_WHITELIST`：白名单会话，格式如 `group_123456` 或 `private_78910`

## Cookie 持久化

插件默认保存支持平台通过 HTTPS 返回的 Cookie。重启后会继续使用仍有效的记录，包括没有指定过期时间的会话 Cookie。公开内容可以留空配置。需要登录时，在插件配置中填写对应平台的 Cookie 请求头内容，格式为 `名称1=值1; 名称2=值2`。同一插件实例的所有会话共用这套账号，请确认允许访问的会话范围。

| 平台 | 配置项 | 平台 | 配置项 |
| --- | --- | --- | --- |
| B站 | `BILIBILI_COOKIE` | 知乎 | `ZHIHU_COOKIE` |
| 抖音 | `DOUYIN_COOKIE` | 小红书 | `XIAOHONGSHU_COOKIE` |
| 微信文章 | `WECHAT_ARTICLE_COOKIE` | 微信视频号 | `WECHAT_CHANNELS_COOKIE` |
| 小黑盒 | `XIAOHEIHE_COOKIE` | 百度贴吧 | `TIEBA_COOKIE` |
| NGA | `NGA_COOKIE` | AcFun | `ACFUN_COOKIE` |
| YouTube | `YOUTUBE_COOKIE` | TikTok | `TIKTOK_COOKIE` |
| Instagram | `INSTAGRAM_COOKIE` | Twitter / X | `TWITTER_COOKIE` |
| Iwara | `IWARA_COOKIE` | Pixiv | `PIXIV_COOKIE` |
| 快手 | `KUAISHOU_COOKIE` | 微博 | `WEIBO_COOKIE` |

- **更新与失效**　网站下发的更新按平台、域名、路径和有效期保存，不改写手动配置。修改或清空某个平台的配置后，下次请求会丢弃该平台的旧缓存。平台撤销登录后，需要重新登录并更新配置。
- **存储位置**　运行时缓存以明文保存到 [NekroAgent 插件数据目录](https://doc.nekro.ai/docs/04_plugin_dev/02_plugin_basics/2.4_storage) 下的 `runtime_cookies.json`。容器部署请持久化数据目录并限制文件访问权限。请勿分享或提交缓存和配置文件。
- **升级与清理**　首次运行会尝试迁移源码目录下的同名旧文件，已有手动配置的平台优先使用配置。要清除全部运行时记录，请先停用插件，删除数据目录和源码目录下的 `runtime_cookies.json`，再启用插件。要同时退出账号，还需清空对应的配置项。
- **B站短链与下载**　展开短链时不读写主站登录 Cookie。视频和音频下载器从内存读取 B站 Cookie，不再将其写入媒体共享目录。旧版本生成的 `bilibili_cookies.txt` 可在确认不再使用后移除。

## 代码结构

- `plugin.py`：负责平台识别、独立开关、方法挂载、自动解析、媒体转发和 service 统一接线
- `cookie_store.py`：负责平台 Cookie 的作用域、更新、失效和持久化
- `bilibili_summary.py`：B站字幕提取、音频转写和结构化总结
- `zhihu_service.py`：知乎正文提取和 Markdown 转换
- `douyin_service.py`：抖音链接解析、图文/视频信息提取
- `xiaohongshu_service.py`：小红书笔记解析、图片和视频信息提取
- `wechat_service.py`：微信文章正文、标题、作者、发布时间提取
- `extended_service.py`：小黑盒、贴吧、NGA，以及微信视频号、AcFun、YouTube、TikTok、Instagram、Twitter/X、Iwara、Pixiv、快手等页面的通用公开元数据解析和媒体复用

## 说明

通用页面解析不承诺绕过登录、地区限制、验证码或平台风控。专用接口仅使用公开页面已经使用的接口，失败时自动回退到页面元数据，不会把 HTML 错误页当 JSON 解析。只有页面公开暴露且明确判定为可直接下载的媒体 URL 才会尝试发送；页面只提供封面或元数据时，将发送封面（如可下载）和文字总结。网易云音乐不在本插件支持范围内。

## B站 Cookie 获取方法

可直接从已登录 B站账号的浏览器中复制完整 Cookie 字符串，填入 `BILIBILI_COOKIE`。Cookie 属于敏感信息，不要发给他人，也不要提交到仓库。

## 知乎 Cookie 获取方法

可直接从已登录知乎账号的浏览器中复制完整 Cookie 字符串，填入 `ZHIHU_COOKIE`。如果出现 401 或 403，通常说明 Cookie 已失效，需要重新登录后再复制。
