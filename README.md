# content_analysis

## 提供能力

- `parse_supported_content_link`
  - 自动识别并解析 `B站 / 知乎 / 抖音 / 小红书 / 微信文章` 链接
  - B站返回视频元信息，并优先抓取公开字幕；无字幕时可自动下载音频并转写
  - 知乎返回正文 Markdown，适合继续总结或问答
  - 抖音返回视频/图文的标题、作者、媒体链接等信息
  - 小红书返回笔记正文、图片或视频链接
  - 微信文章返回标题、作者、发布时间、摘要和正文文本

- `summarize_content_link`
  - 自动解析并总结链接内容
  - B站链接会优先基于字幕/转写结果生成结构化的视频总结
  - 其他平台会额外调用 LLM 生成一份精简的总结文本，适合快速了解内容
  - 微信文章可直接用于长文摘要、关键信息提炼和问答前置整理

- `get_bilibili_latest_video`
  - 输入 `UID / 空间链接 / UP 主昵称`
  - 返回该 UP 主最新视频的结构化信息

- `send_supported_content_forward`
  - 所有适配器均可调用
  - 先解析链接并下载视频/图集到本地沙盒
  - `onebot_v11` 会话走 QQ 合并转发发送“解析总结 + 视频文件/图片文件”
  - 其他适配器走 NekroAgent 标准发送流程，按顺序发送总结文本、图片和文件
  - 适用于抖音、小红书、B站等需要把媒体实体真正发到会话里的场景
  - 微信文章和知乎这类无本地媒体的平台，会发送链接信息与解析总结，不附带媒体文件

- 自动解析相关平台链接
  - 可通过配置开关启用
  - 开启后，用户消息中检测到 `B站 / 知乎 / 抖音 / 小红书 / 微信文章` 链接时，会自动回复一条内容总结
  - 默认关闭，避免在群聊中产生额外打扰

## 代码结构

- `plugin.py`
  - 负责平台识别、方法挂载、自动解析、媒体转发和各 service 的统一接线
- `bilibili_summary.py`
  - 负责 B站字幕提取、音频转写和结构化总结
- `zhihu_service.py`
  - 负责知乎正文提取和 Markdown 转换
- `douyin_service.py`
  - 负责抖音链接解析、图文/视频信息提取
- `xiaohongshu_service.py`
  - 负责小红书笔记解析、图片和视频信息提取
- `wechat_service.py`
  - 负责微信文章正文抓取、标题/作者/发布时间提取和结构化报告输出

## 配置项

- `BILIBILI_COOKIE`
  - 用于访问需登录的 B站内容，并提升接口请求、字幕抓取和视频下载成功率
- `ZHIHU_COOKIE`
  - 用于抓取知乎回答/文章正文
- `REQUEST_TIMEOUT`
  - 外部请求超时时间
- `ENABLE_DEFAULT_PROXY`
  - 是否让本插件跟随系统默认代理访问外部平台
- `MAX_CONTENT_CHARS`
  - 返回内容最大长度
- `MAX_TRANSCRIPT_SEGMENTS`
  - B站字幕最大保留段数
- `ENABLE_BILIBILI_TRANSCRIPT`
  - 是否抓取 B站字幕
- `BILIBILI_SUBTITLE_LANGS`
  - B站字幕语言优先级
- `ENABLE_BILIBILI_ASR_FALLBACK`
  - 公开字幕不可用时，是否自动下载音频并调用必剪接口转写
- `BILIBILI_AUDIO_QUALITY`
  - 音频转写时使用的下载质量，可选 `fast / medium / slow`
- `BILIBILI_ASR_MAX_WAIT_SECONDS`
  - 轮询必剪转写结果的最长等待时间
- `MAX_FORWARD_MEDIA_ITEMS`
  - 单次合并转发最多附带的媒体数量
- `MAX_FORWARD_SUMMARY_CHARS`
  - 合并转发首节点中总结文本的最大长度
- `SUMMARY_MODEL`
  - 用于生成总结的模型组名称
- `SUMMARY_PROMPT`
  - 生成内容总结时使用的系统提示词
- `ENABLE_AUTO_PARSE_LINKS`
  - 开启时对所有会话自动回复解析总结
  - 关闭时切换为白名单模式，仅对白名单会话自动解析
- `AUTO_PARSE_CHAT_WHITELIST`
  - 自动解析白名单会话
  - 在 `ENABLE_AUTO_PARSE_LINKS = False` 时生效
  - 填写后仅在这些会话中自动解析，格式如 `group_123456` 或 `private_78910`

## B站 Cookie 获取方法

可直接从已登录 B站账号的浏览器中复制完整 Cookie 字符串，填入 `BILIBILI_COOKIE`。

常见步骤如下：

1. 在浏览器中登录 `https://www.bilibili.com`
2. 按 `F12` 打开开发者工具
3. 切到“网络（Network）”面板并刷新页面
4. 随便点开一个发往 `bilibili.com` 或 `api.bilibili.com` 的请求
5. 在请求头中找到 `Cookie`
6. 复制整段 Cookie 字符串，填入插件配置中的 `BILIBILI_COOKIE`

建议至少包含这些关键字段：

- `SESSDATA`
- `bili_jct`
- `DedeUserID`

注意事项：

- 推荐直接复制完整 `Cookie` 请求头内容，不要只复制单个字段
- Cookie 过期后需要重新登录并重新复制
- 这是敏感信息，不要发给他人，也不要提交到仓库

## 知乎 Cookie 获取方法

可直接从已登录知乎账号的浏览器中复制完整 Cookie 字符串，填入 `ZHIHU_COOKIE`。

常见步骤如下：

1. 在浏览器中登录 `https://www.zhihu.com`
2. 打开任意一个回答、文章或问题详情页
3. 按 `F12` 打开开发者工具
4. 切到“网络（Network）”面板并刷新页面
5. 点开一个发往 `zhihu.com` 或 `api.zhihu.com` 的请求
6. 在请求头中找到 `Cookie`
7. 复制整段 Cookie 字符串，填入插件配置中的 `ZHIHU_COOKIE`

注意事项：

- 推荐直接复制完整 `Cookie` 请求头内容，避免遗漏鉴权字段
- 如果出现 401 或 403，通常说明 Cookie 已失效，需要重新登录后再复制
