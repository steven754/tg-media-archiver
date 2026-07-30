# TG Media Archiver

[English](README.en.md) | 简体中文

可部署在任意Docker Compose主机上的 Telegram 频道媒体归档服务。服务通过用户账号的 Telegram MTProto API（Telethon）同步该账号有权限访问的频道媒体，不需要机器人或频道管理员权限。

## 能力

- 通过 Telegram MTProto API 同步频道历史、从当前消息开始或指定日期后的媒体。
- 只要已登录账号是频道成员即可同步，不要求该账号是频道管理员。
- Telegram媒体组使用 `grouped_id` 归档到同一 `album_<grouped_id>` 目录。
- 普通消息优先归档到清洗后的消息文本目录，空文本回退到 `message_<message_id>`。
- 可同步频道关联讨论组中的评论图片和视频，并关联回原频道主消息。
- 评论历史首次回溯，后续使用独立讨论组游标捕获旧主消息下的新评论。
- PostgreSQL持久化频道、消息、媒体状态与同步记录。
- Redis + ARQ执行手动任务、定时补偿和失败重试。
- 每个频道使用Redis分布式锁，避免重复同步。
- 下载进度实时展示：消息处理量、当前文件名、已下载字节数、文件总字节数和完成比例。
- 失败下载可在管理页面单独“立即重试”或“取消”；取消后保留失败记录，但不再进入自动重试队列。
- 管理页面支持账号连接、频道选择、开始、暂停、停止、失败重试和查看运行记录。

## 目录结构

```text
./data/
├── telegram_api.json          页面保存的 api_id/api_hash
├── sessions/                  Telegram登录会话
└── logs/

./media/
└── channel-folder/
    └── 2026-07-29/
        ├── album_7234567890/
        │   ├── 10001_01.jpg
        │   ├── 10002_01.jpg
        │   ├── 10003_01.mp4
        │   └── metadata.json
        └── 今日AI工具更新汇总-第1期/
            ├── 10004_01.mp4
            ├── metadata.json
            └── comments/
                ├── comment_这个视频很有用/
                │   ├── 21001_01.jpg
                │   └── metadata.json
                └── comment_album_8123456789/
                    ├── 21002_01.jpg
                    ├── 21003_01.mp4
                    └── metadata.json
```

`metadata.json`记录来源类型、来源聊天ID、消息ID、对应频道主消息ID、媒体类型、发布时间、消息文本和文件名。频道媒体按来源频道和消息ID去重；评论媒体按讨论组和评论消息ID去重，重启、增量同步和失败重试均不会重复下载已完成文件。

## 评论区同步

- 新增频道时默认启用“同步关联评论区中的图片和视频”。
- Telegram评论实际存放在频道绑定的讨论组中。服务会解析频道主消息与讨论话题的对应关系，只归档属于目标频道的评论，不会归档讨论组中的普通聊天。
- 首次同步“全部历史”或“指定日期后”时会回溯范围内主消息的已有评论。选择“从现在开始”时只记录当前评论游标，不回溯旧评论。
- 后续定时同步使用独立评论游标，因此旧频道主消息后来新增的评论也能被发现。
- 频道单条媒体优先使用清洗后的消息文本作为目录名；空文本回退到 `message_<消息ID>`。相册继续使用 `album_<grouped_id>`，避免同一相册被拆散。
- 评论媒体保存到 `清洗后的主消息文本/comments/comment_<清洗后的评论文本>`；空文本回退到 `comment_<评论ID>`。评论媒体组保存到同一主消息下的 `comments/comment_album_<grouped_id>`。
- 文本目录名会去除空格、换行、emoji和头像符号，仅保留中文、英文、数字、下划线和短横线，其它符号会归一为短横线。
- 登录账号必须能够正常打开评论区。不可访问的私有讨论组、已删除媒体和Telegram限制访问的内容无法归档。

## 部署

1. 到 [my.telegram.org/apps](https://my.telegram.org/apps) 创建应用，取得 `api_id` 和 `api_hash`。

2. 编辑 `compose.yaml` 中的实际值：

   - 如需Basic Auth，设置 `APP_AUTH_ENABLED=true` 及 `APP_USERNAME`、`APP_PASSWORD`
   - 如需Telegram代理，设置 `PROXY_ENABLED=true`、`PROXY_SCHEME`、`PROXY_HOST`、`PROXY_PORT`
   - 需要时调整页面端口 `18080`、PostgreSQL端口 `15432`、Redis端口 `16379`

3. 使用Docker Hub镜像启动：

   ```bash
   docker compose up -d
   ```

   如果要从当前源码重新构建镜像并启动，执行：

   ```bash
   docker compose -f compose-build.yaml up -d --build
   ```

4. 访问：

   ```text
   http://主机IP:18080
   ```

   页面默认直接进入。点击“连接 Telegram API”后填写 `api_id`、`api_hash` 和手机号完成 MTProto 登录。`api_id/api_hash` 会保存到挂载目录 `data/telegram_api.json`，会话保存在 `data/sessions` 目录；新增频道时点击“读取频道”，即可从该账号已加入的频道列表中选择，无需手动查找私有频道 ID。

5. 新增频道后，点击“立即同步”可补拉历史；定时同步会继续处理该账号可见的新消息。首次使用“全部历史”可能耗时较长，建议先用小频道验证目录和账号权限。

## 账号权限

- 服务以网页中登录的 Telegram 个人账号身份访问频道。该账号只需要已加入目标频道，不需要管理员权限。
- 私有频道必须是该账号已加入的频道；未加入且无访问权限的内容无法通过正规 API 下载。
- Telegram MTProto API 支持下载正常可访问的较大媒体。

## 下载失败与进度

- 单个文件下载超过 `MEDIA_DOWNLOAD_TIMEOUT_SECONDS`（默认600秒）会标记为失败，不会阻塞后续消息。
- 失败项会按指数退避自动重试，重试时间和累计次数显示在“失败下载”列表中。
- 需要马上补拉某个文件时，点击该行的“立即重试”；需要停止该文件的自动重试时，点击“取消”。取消只影响该文件，不影响频道后续同步。
- 每个频道默认同一时间下载2个文件，且同一时间只同步1个频道。可通过 `MAX_DOWNLOAD_CONCURRENCY` 调整单频道并发；用户账号会话共享一个 SQLite 会话文件，因此 `MAX_ACTIVE_CHANNELS` 固定为1。

## 代理与Telegram访问节奏

若Docker主机无法直连Telegram，可在 `compose.yaml` 或 `compose-build.yaml` 设置代理：

```yaml
PROXY_ENABLED: "true"
PROXY_SCHEME: "socks5" # socks4、socks5或http
PROXY_HOST: "proxy-host"
PROXY_PORT: "7890"
PROXY_USERNAME: ""
PROXY_PASSWORD: ""
```

服务镜像已内置 Telethon 所需的异步代理依赖。服务会在并发下载前增加随机间隔；收到Telegram的Flood Wait限制时，会按服务端要求的等待时间延后重试。不要通过提高并发或缩短间隔来规避限流。账号只能同步自己正常有权访问的频道，服务不会绕过受保护内容限制。

若 Docker Desktop 中的容器需要使用 Mac 本机代理，可将 `PROXY_HOST` 设置为 `host.docker.internal`；Linux Docker 通常填写代理服务器在局域网可访问的 IP 或域名。管理页面顶部会显示是否已启用 HTTP/SOCKS 代理。

## 手动控制与实时进度

- **开始**：启用频道并立即把同步任务放入队列。
- **暂停**：停止后续消息处理；正在下载的当前文件批次会在安全检查点完成，已保存的游标会保留。
- **停止**：终止本轮同步并保留游标和已下载媒体；下次开始会从上次安全保存的位置继续。
- **文件级进度**：同步中会显示当前媒体文件及字节进度。消息总数用于扫描参考，文件字节进度才是正在传输的实际进度。
- **评论进度**：频道进度中独立显示本轮已扫描评论、已下载评论媒体及评论失败数量。

应用或 Worker 重启后，未完成的同步会标记为“已中断”；已完成媒体不会重复下载，重新开始频道即可继续。

## 运维命令

```bash
docker compose ps
docker compose logs -f web
docker compose logs -f worker
docker compose restart worker
docker compose down
```

删除频道只会删除数据库配置和记录，不会删除已经下载到媒体目录的文件。

## 开发验证

无需连接Telegram和数据库的路径规则测试：

```bash
python3 -m unittest discover -s tests -v
```

本项目只保留两个Compose文件：

- `compose.yaml`：拉取 Docker Hub 镜像部署。
- `compose-build.yaml`：从当前源码构建镜像并启动完整服务。

推送GitHub前不要提交真实 `api_hash`、Telegram会话、代理密码、数据库导出或下载媒体。建议只在部署机器上填写页面配置和修改敏感值，或者提交前把敏感值恢复为占位符。

推送前建议执行：

```bash
git status --short
git check-ignore -v data/telegram_api.json data/sessions/archive.session media
```

确认 `data/telegram_api.json`、`data/sessions/`、`media/`、数据库目录和下载文件没有进入暂存区。

默认不启用网页登录，适合仅在可信局域网中使用。若端口会暴露到不可信网络，请设置 `APP_AUTH_ENABLED=true`，并使用强密码配置 `APP_USERNAME` 与 `APP_PASSWORD`，或者在反向代理处启用访问控制。

## 限制

- 仅同步账号正常有权访问的频道内容。
- 不尝试绕过 Telegram 的受保护内容限制。
- 图片和视频以外的文档、音频、贴纸不在当前版本的下载范围内。
