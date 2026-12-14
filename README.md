# x-drive

给 Telegram bot 发**磁力链接或直链**，它按**番号**建目录下载并通过 CloudDrive2 上传到云盘。

```
你: SSIS-123 magnet:?xt=urn:btih:...
bot: ⏳ 已收到 番号 SSIS-123…
     ✅ SSIS-123 · 2.35GB
     📁 /迅雷云盘/X-Drive/SSIS-123

CloudDrive2: /迅雷云盘/X-Drive/SSIS-123/SSIS-123.mp4
```

## 性能基线（实测，2026-10）

改性能前先看这些数字，避免在已经到顶的地方反复折腾。

### 下载端

| 项目 | 实测 | 说明 |
|---|---|---|
| 服务器出网带宽 | ~26 MB/s（单连接 HTTP） | ovh 100MB 测试文件实测 26227467 B/s |
| BT 实际下载 | ~32 MB/s（150 秒下完 4.87GB） | 已接近/超过单连接带宽，说明带宽是瓶颈 |
| 下载器 | 迅雷容器（自带 P2P + 超级通道加速） | 参数不可调，加速开关在面板里 |
| tracker 列表 | 128 条，每日自动更新 | `UPDATE_TRACKERS=true`，`/config/tracker.log` 可查 |
| 做种 | seed-ratio=1.0, seed-time=0 | 上传量达到下载量即停，不占长期硬盘 |

**结论：下载端已经吃满带宽，没有优化空间。** 觉得慢多半是种子本身 peer 少。

### 上传端

CloudDrive2 接收文件后仍需向云盘上传。程序等待 `GetUploadFileList` 的
`Status_Finished`，上传速度与队列状态以 CD2 和云盘实际结果为准。

### 本地计算

状态读写、番号识别、目录扫描都在毫秒级（见 `tests/bench.py`），不是瓶颈。

## 工作方式

1. 从消息里抽出磁力/直链（可混在文字里）。**一条消息多个链接会逐个处理**，
   并且每个链接配自己的番号：`SSIS-123 magnet:a ABP-456 magnet:b` →
   两个番号各归其后那个链接（见 `codes.pair`）
   - 磁力会先经 whatslink.info 查元信息：文件名、体积、文件数、封面截图
   - 拿到体积后先判配额，超了直接拒绝，不会白下一晚
2. 识别番号：优先取消息里写的 `SSIS-123`，其次从文件名推断
   - 支持 `ABC-123`、`FC2-PPV-1234567`、`HEYZO-1234`
   - 自动跳过 `1080p`、`x264`、`WEB-DL` 这类干扰项
   - 识别不到就放 `unclassified-<时间戳>` 目录
3. 目录：迅雷按任务名建 `<TMP_ROOT>/<键>`，本程序在同一目录放 `.x-drive-owner` 标记；
   没有标记的目录一律不接管、不清理。整理在工作区 `STATE_DIR/state/<键>` 里做，
   下载原件只读 —— 失败时原件与工作区都保留，成功上传后才删除。
4. 磁盘闸门：下载前算「剩余 − 已放行额度 − `DISK_RESERVE_GB`」（体积查不到时按同系列历史中位数估），
   放不下就排队等（不硬塞把盘写满，写满会让迅雷报错并留一堆残片）
4. 下载：磁力和直链统一投给**迅雷云盘离线**（云添加），落地后由 CloudDrive2 归档；
   进度来自任务表与云盘回执
5. 整理：BT 常见的多层目录摊平，视频优先；用 ffprobe 量时长挑主体，
   有正片（≥20 分钟）时丢掉 5 分钟以下的预告/样片，量不到时长就按体积、一个都不丢；
   只有图片的图包照常按图片归档，
   单文件重命名为 `<番号>.<ext>`，多文件加 `-1 -2` 前缀；
   种子夹带的 `.url/.txt` 广告与小样本一并清掉，不跟着上云盘
6. 上传：通过 CloudDrive2 上传到 `X-Drive/<番号>/`，超过 `DAILY_UPLOAD_GB` 直接拒收
7. 同一番号已存在时返回旧链接，不重复下载（`/retry` 可强制重下）
8. 失败自动重试（指数退避，按网络/死种/配额/配置分级），致命错误不重试
9. 任务状态写 SQLite（`JOBS_DB`）：同番号并发提交由唯一索引挡下；重启后自动对账，
   把未完成任务重新入队并复用原迅雷任务，而不是从头再下

## 机器人命令

| 命令 | 作用 |
|---|---|
| 发磁力/直链 | 下载 → 按番号归档 → 存云盘 |
| 发纯番号 | 自动搜磁力并下载（字幕/高清/体积优先） |
| `/find <番号>` | 只列候选磁力，不下载 |
| `/retry` | 重试最近一条失败任务；也可 `/retry <磁力>` |
| `/list` | 列出已归档番号与 云盘链接 |
| `/del <番号>` | 显示将删除的目录，加 `--yes` 执行（由云盘删除结果决定是否进入回收站） |
| `/help` | 命令说明 |

## 前置

- Docker（含 compose v2）
- 已部署的 CloudDrive2、有效账号，以及已挂载且可写的云盘
- BotFather 给的 bot token

## 部署

先在网页或 `.env` 配好 CloudDrive2 地址与账号。`data/`（状态、任务表、预览缓存、运行日志）
与 `work/`（整理工作区）都会建好。

```bash
git clone https://github.com/cloudcranes/x-drive /opt/x-drive
cd /opt/x-drive
cp .env.example .env && $EDITOR .env      # 填 token、ALLOWED_USER_IDS、CD2_URL、CD2_USER、CD2_PASSWORD
docker compose up -d --build
docker compose exec web python -m app.allinone --check
```

镜像由 GitHub Actions 构建推送到 `ghcr.io/cloudcranes/x-drive`，内含必需的 CloudDrive2 gRPC 依赖。

只有**一个容器**：`python -m app.allinone` 在主线程跑 bot 长轮询、在后台线程跑网页看板。
两半共享同一份 `/data`（任务表、状态、日志），所以合并后行为与原来拆两个容器时一致。
网页线程异常仍会让容器整份退出（避免半死状态）；Telegram 网络异常时 bot 循环会退避重试，
网页继续服务，容器不会被反复重启。只想起一半时仍可单独跑 `python -m app.main`（仅 bot）或 `python -m app.web`（仅网页）。

### 容器内验收（部署前必跑）

```bash
bash scripts/verify.sh        # 需在有 docker 权限的账号下运行
```

它会依次验证：配置可解析、镜像可构建、容器内自检（telegram / 工作区 / CloudDrive2）、
以及状态库可写可备份。任一项失败即非零退出。

`python -m app.allinone --check` 现在会额外报告「下载目录」与「工作区」的可写性 ——
这两项是容器部署最常见的两个坑（没挂载、权限不对）。

磁力/直链下载交给**迅雷云盘离线**：程序提交云添加任务，云盘侧完成后
再由 CloudDrive2 归档到 `X-Drive/<番号>`。本地不再运行下载容器，也没有 `/downloads` 挂载。
凭据走 `XLPAN_*`（官方直链/云添加），在网页「设置 → 存储 → 迅雷登录」里粘贴。

## 配置

见 `.env.example`，重点几项：

| 变量 | 说明 |
|---|---|
| `ALLOWED_USER_IDS` | 逗号分隔白名单，留空则拒绝所有人 |
| `MAX_FILE_MB` | 单个直链大小上限 |
| `DAILY_UPLOAD_GB` | 单日上传上限，0 = 不限 |
| `STATE_DIR` | 整理工作区（失败不动原件） |
| `JOBS_DB` | 任务表路径（默认 `data/jobs.db`，SQLite） |
| `PREVIEW_DB` | 磁力预览缓存（默认 `data/preview.json`） |
| `MAGNET_TIMEOUT` | 单个任务总超时（秒），默认 7200 |
| `CONCURRENCY` | bot 同时处理的任务数 |
| `MAX_ACTIVE_JOBS` | 全局并发闸门：订阅/手动/恢复合计同时执行的任务数，默认 1，一条落地结束后自动开始下一条 |
| `AUTO_CLEAN_SOURCE` | 归档后自动清理：递归删除任务收件目录（含广告和未知残留），默认开；关掉则只删已知丢弃文件，其余挂待清理 |
| `PENDING_DIR` | 未完成任务的落盘目录，重启后自动补跑 |
| `METRICS_PATH` | 成功/失败分类计数 |
| `LOG_PATH` | 运行日志文件（默认 `/data/x-drive.log`），网页「运行日志」读它 |
| `DISK_RESERVE_GB` | 磁盘闸门：永远预留不参与分配的空间，默认 5 |
| `DISK_CHECK_INTERVAL` | 排队任务复查空间的间隔（秒），默认 30 |
| `DISK_QUEUE_TIMEOUT` | 排队最久等多久（秒），0 = 一直等 |
| `STORAGE_ROOT` | CD2 云盘内的虚拟归档路径，默认 `X-Drive`（存储后端固定 `clouddrive2`，不再单独配置） |
| `CD2_URL` / `CD2_USER` / `CD2_PASSWORD` | CD2 gRPC 地址与账号；网页设置优先，密码不回显 |
| `RETRIES` / `RETRY_BASE_DELAY` | 失败重试次数与首次退避（指数增长，封顶 60s）；按失败性质分级：网络给满次数、死种只给一次且退避 ×6、配额留待办等明天、配置错立刻报 |
| `SUBS_INTERVAL` | 老变量，订阅轮询间隔（**秒**），默认 3600，最小 300。已被 `SUBS_INTERVAL_MIN` 取代，仅作回落用：网页里没设过 `SUBS_INTERVAL_MIN` 时才用它 |
| `SUBS_INTERVAL_MIN` | 订阅检查间隔（**分钟**），默认 60。网页「设置」优先，未设置才回落 `SUBS_INTERVAL`（秒）。注意与上面那个单位不同，两者不能同名 |
| `SUBS_MAX_PER_ROUND` | 一轮里所有订阅合计最多提交几个任务，默认 4；按订阅优先级分配，轮转着来防饿死 |
| `SUBS_BACKFILL_PAGES` | 「全系列」每轮回填扫几页，默认 10；翻不到底会记住 `backfill_page`，下轮接着扫（断点续扫），前缀订阅的搜索结果 24 小时内走缓存 |
| `SUBS_STUCK_PENDING` | 待办积压多少条算停滞，默认 5 |
| `CLEANUP_MAX_GB` | 归档回收：总容量上限，0 = 关闭（默认关） |
| `CLEANUP_KEEP_RECENT` | 归档回收：永远保留最近几个，默认 10 |
| `CLEANUP_OLDER_DAYS` | 归档回收：只考虑这么久的归档 |

## 首页媒体墙

归档列表上方是「最近上架」的封面流：点一张卡 = 把这个番号填进搜索框并搜资源，
后面仍然走「选一条磁力 → 确认 → 下载」，媒体墙本身不发任何下载请求。

- 三个内置来源，设置里下拉切换：
  - `javbus`（默认）：数据源里那个 JavBus 实例的 `/api/movies?page=N`，JSON、快；
  - `javdb`：`javdb.com` 首页「最新」，**HTML 解析**（它没有公开 JSON 接口），
    字段更全（带评分、磁链标记），每页 40 条，「还有下一页」看页面上的
    `rel="next"` 而不是数条数；
  - `custom`：见下；
- **不只限于这些**：设置 → 内容 → 媒体墙来源选 `custom`，填一个返回 JSON 的地址即可，
  `{page}` 会替换成页码。字段名按常见别名认：
  列表 `movies` / `items` / `data` / `results` / `list` / `records`，
  番号 `id` / `code` / `number`，封面 `img` / `cover` / `thumb` / `poster`，
  标题 `title` / `name`，日期 `date` / `release_date` / `updated`，
  分页 `hasNextPage` / `has_more` / `hasMore` / `next`（都没有就按「满页=还有」兜底）；
- 首屏只摆「几行」（设置里可调，一行约 6 张），剩下的点「更多」按批放；
  「换一批」会越过 120 秒缓存重新取；
- 封面走同源 `/proxy`，图床域名在白名单里（`javbus.com` / `jdbstatic.com` /
  `pics.dmm.co.jp` / `awsimgsrc.dmm.co.jp` / `whatslink.info`）。自定义源的封面若不在
  白名单内会显示「无封面」——这是刻意的：代理不做任意 URL 转发；
- 取到过的图会落盘缓存。这不是优化而是必需品：`www.javbus.com` 实测同图连打
  5 次会有 2 次握手超时，不缓存就是一半「无封面」；命中缓存后单张 8ms（实测），
  且不再请求外网。细节见下面「图片缓存」；
- 已归档的番号在封面上有绿标，不会重复点；
- 上游挂了不影响首页其它部分，媒体墙那一条会写明失败原因；
- 关掉入口：设置 → 内容 → 取消「显示媒体墙」（首页更快，也不再请求外部接口）。

实现分两层：`app/wall.py` 负责取数与字段归一，`app/webui.html` 的 `loadWall()`
负责渲染。要加一个内置来源，在 `app/wall.py` 的 `SOURCES` 与 `_FETCHERS`
里各加一项即可，前端下拉框照着这份注册表渲染。

## 云盘归档（磁力直接进云盘，不占本地磁盘）

除了「本地下载 → 整理 → 上传」，还有一条**完全不落本地**的链路：把磁力直接
扔进云盘的离线下载，落地后在云端整理成规范目录。设置 → 存储 → 启用云添加。

```
磁力 → 云盘离线下载 → 落地 → 云端整理（改名/移动/删原目录）→ 记账
```

前置条件（三样都硬性）：

1. 已配置并连接唯一存储后端 CloudDrive2；
2. CD2 里挂了**支持离线下载**的云盘（实测「迅雷云盘」可用）；
3. 配好「离线落地目录」（如 `迅雷云盘/我的资源`）与「归档根目录」（如 `迅雷云盘/X-Drive`）。

面板「设置 → 存储」顶部有「云添加状态 + 检测」，点一下就知道这三样齐不齐。

### 为什么完成判定只能靠「看目录」

这是接入时实测出来的，值得写清楚，否则会以为程序在瞎等：

- `AddOfflineFiles` **对假磁力也回 `success=True`** —— 返回值完全不可信；
- 这台 CD2（1.0.18）+ 迅雷云盘 **不支持** `ListAllOfflineFiles` /
  `GetOfflineQuotaInfo` / `ListOfflineFilesByPath`（`supportOfflineDownloadManagement=False`），
  `GetDownloadFileList` 恒为 0 —— **没有进度、没有任务列表、不能暂停/重试**。

所以落地判定是：**新条目出现 → 文件数与总字节连续 N 次采样不变**（默认 3 次、
间隔 10 秒）。实测真实磁力 15 秒后出现目录、5 个文件、4.4GB，之后大小不再变。
超时（默认 2 小时）就判失败，文案写明「接口接受了但迅雷侧没落地」。

### 整理规则

落地目录名通常是种子名（实测 `MIMK-290`）。整理时：

- **以体积挑正片，不以名字挑**：实测种子里正片叫 `489155.com@MIMK-290.mp4`
  （名字带推广域名但是唯一正片），而叫得像样的 `社 區 最 新 情 報.mp4` 只有 15MB；
  规则是「小于最大文件 25% 的丢掉」；
- 多文件按 `<番号>-N<后缀>` 编号，与本地链路命名一致；
- 单个文件用 `<番号><后缀>`；
- 搬运 = 目标目录建好 → 逐个远端 `move` → **原目录整个 `purge`**（广告跟着消失）。
  目标目录与落地目录同名时**只改名、绝不 purge**（否则会把刚搬好的文件删掉），
  搬家失败会尽力搬回去；
- 路径只允许「落地目录 + 已确认的落地目录名」，拒绝 `..` 与分隔符。

### 取舍（明确不做）

- 队列里只显示「云端落地中 · 已出现 N 个文件 / X GB」，**没有百分比**（云盘不给进度）；
- 不能暂停/重试云任务；「停止」只是不再等，云盘里由迅雷自己跑完；
- 刮削附件（NFO/封面）这一步暂不做，归档记录标成待补刮；
- 清理会真删云盘目录，与现在删归档一样。

## 图片缓存

封面、截图、媒体墙封面都走同一个同源代理 `/proxy`，**取到过就落盘**，之后同一张图
不再请求外网。起因是图床握手不稳（`www.javbus.com` 实测同一张图连打 5 次：
200/200/200/超时/超时），一次成功就该永久可用。

- 存放：默认 `<data>/covers`（随 `./data` 一起备份），可在设置 → 内容改「图片缓存目录」；
- 命名：`<16位URL哈希>-<原文件名>.<ext>`，例如 `6f3a9c8d1e2b4a70-cmio.jpg`。
  哈希保证不同 URL 不撞车，保留原名是为了出事时能直接 `ls` 看出来是哪张；
- 容量：设置 → 内容「图片缓存上限 (MB)」，默认 200，0 = 不限。超了按**最近使用时间**
  从旧到新删（读过就摸 mtime，所以常看的那几张会留下）；
- 面板：设置 → 内容 顶部一行显示「N 张 · 占用 / 上限 · 目录」+「清空缓存」。
  缓存是纯派生数据，删了只会让下次重新取图；
- 缓存坏了当没命中（空文件、目录不可读都只是重取），写不进也只记日志 ——
  缓存不该变成新的故障点；
- 老版本那种只存哈希的 `<ab>/<hash>.bin` 布局没法迁移（没存原始 URL），
  第一次用到缓存时自动清掉；
- 接口：`GET /api/images` 看用量，`POST /api/images/clear {confirm:true}` 清空。

代理白名单仍只放已知图床，**不做任意 URL 转发**；不在白名单内的图会显示「无封面」。

## CloudDrive2 存储

CloudDrive2 是唯一存储后端，通过 gRPC 连接（默认 `19798`，与 CD2 Web 同端口）。
镜像始终安装 `grpcio` 与 `protobuf`，无需额外存储工具或配置挂载。

1. 网页左下角「设置 → 存储」，填写 CD2 地址、注册邮箱和密码；
2. 配置 CD2 挂载云盘内的归档根目录，例如 `/迅雷云盘/X-Drive`；
3. 保存后点「测试连接」确认可读写。密码只写不回显，留空表示保留已有密码。

网页配置优先于环境变量，保存后下一次操作生效。上传、记账、校核、改名与回收
统一通过 CloudDrive2 执行；存储行为约定见 `app/storage/base.py`。

### 容器里填宿主机地址会自动改写

服务装在**同一台宿主机**上时，按习惯填 `http://192.168.1.170:19798` 在容器里是连不上的
（这台机器实测 docker 网络打不回宿主 LAN IP，只有 `host.docker.internal` 通）。

不用你自己换算，后端会处理，判据是**连通性而不是猜 IP**：

1. 先按你填的原样连；
2. 连不上、且 `host.docker.internal` 同端口连得上 → 自动改写成后者，并在
   「测试连接」的结果里注明（`（192.168.1.170:19798 在容器内连不上，已改用 …）`）；
3. 原地址本来就通 → **不动**（服务真在别的机器上时，改写反而会指错地方）；
4. 两个都不通 → 保留原地址，让错误暴露真实原因。

细节：

- 只在容器里生效（非容器环境 LAN IP 就是对的）；公网地址不探测、不改写；
- `127.0.0.1` / `localhost` 在容器里指向容器自己，宿主同端口可达时会改写；
- 覆盖 CloudDrive2 与 MetaTube 两个地址项；
- 探测结果按 host:port 缓存 5 分钟，改设置后重建客户端会重新探测；
- 容器内查不到宿主的 LAN 地址（`/proc` 只给得出自己的 IP 与默认网关），
  所以这里**做不到**「判断某个 IP 是不是宿主机」，只能按通不通来决定。

想避免这层改写，直接把地址写成 `http://host.docker.internal:19798` 即可。

### CloudDrive2

- 直连 gRPC，不经 WebDAV。凭据是 CD2 自己的账号。
- **上传是异步任务**：写到 CD2 只是进它的上传队列，程序会轮询
  `GetUploadFileList` 到 `Status_Finished` 才认为传完（面板上能看到字节进度与速度）。
  所以「本地上传完成」与「云端真的有了」是两件事，这里等的是后者。
- **文件名会被归一化**：CD2 把 `* ? : / \ < > | "` 换成全角，并削掉尾部空白与点号。
  程序按 `CreateFolder` 返回的**真实名**记账（否则校核/改名/删除会指向不存在的路径）。
  番号目录一般不受影响，但标题里带这些字符时目录名会变，面板显示的就是真实名。
- **没有「创建分享」接口**（`AddSharedLink` 是「把别人的分享加进来」），用
  `CD2_LINK_MODE` 决定卡片上的链接：
  - `none`（默认）：只显示路径；
  - `static`：目录里只有一个媒体文件时，给 CD2 的 `/static/...` 直链（**仅内网可播**）；
  - `template`：按 `SHARE_LINK_TEMPLATE` 拼，`{path}` 会被替换成 URL 编码后的路径。
- 删除：先试「永久删除」，云盘不支持就退回回收站，回执里会注明是哪一种。
- 依赖：`grpcio` / `protobuf`，运行镜像必装，不提供关闭 CD2 的构建开关。

### 历史归档

程序不自动搬迁历史归档。只有归属 CloudDrive2 的记录才可执行云端校验、改名、
附件同步与删除；其它来源的记录保留，避免把旧路径误当成当前云盘目录。

自检：`python -m app.allinone --check` 报告 CloudDrive2 连通性、可写与配额。

## 看板

`web` 服务把 `data/state.json` 渲染成番号卡片，每 30 秒增量刷新（不打断正在进行的操作）。

- 筛选：系列 / 演员 / 片商三个维度 + 月份，搜索框（`/` 聚焦），视频/图片过滤，四种排序
- 卡片带封面与元数据（标题、日期、时长、片商、类别、演员），来自 javdb / javbus 缓存
- 下载队列面板：实时进度、速度、停止、清空已完成；空间不够自动排队
- 搜索框即下载入口：「预览信息」先查体积/文件数/封面，确认再提交；提交按番号去重。
  回车按输入内容分三种：完整番号（`MIMK-289`）→ 搜这个番号的磁力；
  磁力/直链 → 出提交区；**其他非空关键词（`MIMK`、`SSIS`、标题里的词）→ 按关键词
  搜片**（`/api/find`，上游 `/api/movies/search`），结果是封面网格，点一张就切到
  那个番号的磁力列表
- 订阅面板：按演员或番号系列订阅，设置每轮条数与单片体积上限，也可给单条订阅单独设
  检查间隔（分钟）、允许提交的时段与优先级
- 归档改名：卡片上「改名」，云盘目录 `X-Drive/<旧>` → `<新>` 并同步归档记录（不重传文件）
- 智能整理（工具栏「规范名」）：先把认得出的未分类归档收编（查元数据后改名），
  再按规范批量修正（先出清单，撞车的整组跳过）；命名规范为纯番号（如 `TCHB-029`）
- 归档删除：显示将删除的内容，需二次确认，回执注明永久删除或进入回收站
- 设置面板：50 来项参数按功能分成 4 个横向子 tab（存储 / 内容 / 刮削 / 调度），
  订阅调度那几项（`SUBS_INTERVAL_MIN` 等）在「调度」页签里；
  标签吸顶、未保存的分区带黄点、改过没存的输入框自己标黄；保存键钉在面板底部，
  跨分区的改动一次保存
- 侧栏 6 个入口：归档 / 任务队列 / 订阅 / 设置 / 归档维护 / 运行日志
  - 「归档维护」在侧栏，一个面板两个子块：
    元数据与完整性（字段/补刮/附件/远端核对）、目录命名（收编与改名）——
    原来散在三个视图里，问的其实是同一件事：这条归档哪里不对、怎么改

![看板](docs/preview.jpg)

看板默认只监听 `127.0.0.1`。手机/局域网访问需在 `.env` 设 `WEB_BIND=0.0.0.0`，并同时设置 `WEB_AUTH=用户名:密码`（否则同网段任何人都能打开设置、删归档）。
登录用 `WEB_AUTH=用户名:密码`，成功后下发 `HttpOnly` 签名 cookie（7 天），右上角可退出。未登录访问页面返回登录页，访问 `/api/*` 返回 401 JSON；`Authorization: Basic` 仍支持，方便脚本调用。

## 元数据

归档后按番号抓标题、日期、时长、导演、片商、评分、类别、演员与封面，展示在看板卡片上。

- 优先用 javbus 的 JSON 接口（字段更全），挂了自动回退解析 javdb 页面
- 抓到的结果缓存到 `/data/meta.json`（`META_PATH`），一次抓取终身复用，命中缓存零网络请求
- 请求之间留 `META_MIN_INTERVAL`（默认 1.5s）间隔，避免把站点打疼
- **番号必须精确匹配**：搜 `SSIS-123` 时站点会顺带返回 `SSIS-023`、`SSIS-103`，
  宁可这个番号不显示信息，也不能把别的片子挂上去
- 元数据是锦上添花：任何失败都返回空，绝不影响下载上传
- 老归档可用 `GET /api/meta/backfill?limit=50` 批量补抓

## 刮削与元数据附件（MetaTube）

接的是**你自己部署的** MetaTube 后端，本程序不重部署、不改它的配置。

实测接口契约（v1.4.0-c625846）：

| 请求 | 结果 | 鉴权 |
|---|---|---|
| `GET /` | `{"app":"metatube","version":...}` | 不需要 |
| `GET /v1/providers` | 启用的刮削源（含 JavBus 等 29 个） | 不需要 |
| `GET /v1/movies/search?q=<番号>` | **完整影片对象**（标题/封面/日期/简介…） | 需要，`Authorization: Bearer <TOKEN>` ✅ 实测 200 |
| `GET /v1/movies/search?q=<番号>&provider=JavBus` | 同上 | 同上 ✅ 实测 200 |
| `GET /v1/movies/<id>/<provider>` | v1.4.0 实测 `404 provider not found` | 不可用 |

路由是**查询串形式**；路径式 `/v1/movies/search/<q>/<provider>` 实测 404。
搜索接口本身返回完整字段，所以不需要再打详情接口。

鉴权踩过的坑：服务端容器的 `TOKEN` 环境变量才是有效密钥。之前用的值与该变量
不符，12 种带法全都 401（`/` 与 `/v1/providers` 无需鉴权所以看起来「服务是好的」）。
排查时看 `docker inspect <容器> --format '{{range .Config.Env}}{{println .}}{{end}}'`。

上传前按番号刮一次，生成四件附件跟着视频一起进归档：

```text
CODE-001/
├── CODE001.mp4
├── movie.nfo          # 只写有值的字段，XML 已转义
├── metadata.json      # 完整字段 + 来源 + 格式版本 + 锁定字段
├── poster.jpg         # 成功取到封面时才生成
└── manifest.json      # 文件名、大小、媒体探测；不写自身哈希
```

- **先验证番号再匹配**：服务返回的番号规范化后必须等于请求的番号，
  标题像不算数；对不上就丢弃，宁可留空也不把别人的元数据写进归档
- 缺字段留空，不编造；部分返回**只合并不覆盖**（缓存同款规则）
- 刮削失败**不阻断视频上传**，任务里记 `scrape_pending`，在 `/api/scrape/status`
  的 `pending` 列表里可见
- 封面下载限 12MB，超限放弃，不为一张图吃内存
- 手工改过的字段会被**自动锁定**，之后重新刮削不覆盖它
- `POST /api/scrape/preview {code}`：差异预览，只列会变的字段，**不动文件不改记录**
- `POST /api/scrape/sync {code, fields, resync, confirm}`：补刮 / 手改 /
  只把附件推到云盘（通过 CD2 单文件上传，不重传视频）
- token 只在后端用：不进前端、日志、`metadata.json` 或备份包

配置见 `.env.example` 的「刮削」一节。**注意**：实测本机直连该后端 TCP 都不通，
必须配 `METATUBE_PROXY` 才能到。

## 通知

复用 Telegram（`TELEGRAM_BOT_TOKEN` + 新增 `TELEGRAM_CHAT_ID`）：

- 归档完成、最终失败、额度等待、长期无资源、每日汇总
- 按事件键**去重**（`NOTIFY_DEDUPE_WINDOW`，默认 1800s）：重试刷屏会把用户训练成忽略通知
- 发送失败只记日志，绝不影响任务结果
- `GET /api/digest` 手动触发当日汇总（同一天只真正发一次）

## 归档校验、重复检查与备份

- `GET /api/archive/verify?code=`（不给 code 就批量，`?limit=50`）：
  本地清单 vs CD2 远端目录列表，结论分「校验通过 / 缺文件 / 大小异常 / 无清单 / 检查失败」。
  **默认只报告**：不会自动补传，也不会删远端
- `GET /api/archive/dups`：三层重复检查 —— 同番号多条记录、不同番号同 infohash、
  同番号多版本。同样只报告
- `POST /api/backup`：用 sqlite `backup` API 做一致快照（不是拷文件，WAL 下会缺页），
  默认写 `/data/backup-<时间>.db`。凭据都在环境变量里，备份包天然不含 token
- `POST /api/restore/check {source}`：只读检查备份里有什么、哪些任务当时在跑
- `POST /api/restore/apply {source, confirm}`：恢复前**先自动备份当前库**，
  恢复后请先对账（任务列表 vs 云盘归档）再让调度继续

## 订阅自动化

盯住某个**演员**或**番号系列**，出新片自动提交下载。默认走 **JavBus API**
（`/api/movies?filterType=star|series`）：列表给番号与日期，详情给 gid/uc，磁力接口给体积与字幕/高清标记。

- 订阅存「来源 + ID」：JavBus 的 `filterValue` 只认站内 ID（演员如 `w5a`），不认名字；
  旧 JavDB 订阅保留 `source=javdb`，不会拿 JavDB 的 ID 去打 JavBus
- 每轮翻 2 页并做**重叠回查**：游标当天及之后的片子再确认一次，
  晚出磁力或详情页临时失败的作品不会被永久漏掉。
  积压超过两页时**游标不动**（`caught_up=false`），下一轮接着往回翻，
  直到真的翻到旧游标边界才前移 —— 以前翻两页就宣布追平，中间那段永久漏订。
- 订阅游标与发现待办都存进任务库（`/data/jobs.db` 的 `state` 表），
  **同一个事务提交**：待办没写进去，游标就不许前移。老 `subs.json` / `backlog.json`
  首次运行会自动导入一次。

看板右上「订阅」面板配置，也可「立即检查全部」手动触发。

调度是 **60 秒心跳 + 每条订阅自己的节奏**：后台每 60 秒醒一次，只跑**到期**的订阅；
一轮里所有订阅合计最多提交 `SUBS_MAX_PER_ROUND`（默认 4）个任务，按订阅优先级分配，
上一轮用满名额的下一轮降权，防止有条订阅被一直饿死。连续几轮没有新进展就自动把
有效间隔放大（最多 6 小时一次），有新片则回到基准间隔。

### 订阅级调度

每条订阅可以有自己的节奏，写在订阅自己的 `schedule` 里：

| 字段 | 说明 |
|---|---|
| `schedule.interval_min` | 本条的检查间隔（分钟），`0` = 用全局的 `SUBS_INTERVAL_MIN` |
| `schedule.window` | 只在这个时段内提交，`["01:00", "08:00"]`（也支持跨午夜，如 `["23:00", "06:00"]`）；留空 = 不限 |
| `schedule.priority` | 数字大的先跑，名额紧张时按它分配 |

全局几个开关（`SUBS_INTERVAL_MIN` / `SUBS_MAX_PER_ROUND` / `SUBS_BACKFILL_PAGES` /
`SUBS_STUCK_PENDING`）在网页「设置」里改，存进 `state.settings`，
也认同名环境变量，网页优先。

### 待办中心与愿望单

`GET /api/subs` 的 `backlog` 字段列出每条待办，并解释「为什么还没下」：

| 状态 | 含义 | 界面说明 |
|---|---|---|
| `pending` | 等资源或退避中 | 还有几分钟再查 / 下一轮就试 |
| `queued` | 已提交下载 | 关联任务当前阶段与错误 |
| `skipped` | 按策略或人工跳过 | 不再重试 |
| `done` | 已归档 | 闭环结束 |

待办带一个结构化的 `reason` 字段说明「为什么还没下」，判定不再靠 note 里的中文文案匹配：

| reason | 含义 | 判定 |
|---|---|---|
| `no_magnet` | 还没找到磁力 | 暂时性 |
| `candidate_exhausted` | 候选都试过了 | 暂时性 |
| `job_failed` | 上次任务失败 | 暂时性 |
| `filtered` | 未满足筛选条件 | 确定性 |
| `size_limit` | 体积超出上限 | 确定性 |
| `archived` | 已归档，命中即完成 | 终态 |
| `duplicate` | 重复条目 | 终态 |
| `manual` | 手动忽略 | 终态 |

- 暂时性原因（`no_magnet` / `candidate_exhausted` / `job_failed`）连续 **3** 次后自动跳过
- 确定性原因（`filtered` / `size_limit`）连续 **2** 次后自动跳过
- 改筛选条件后，被跳过的条目会自动「复活」重查（只复活确定性原因那批）
- 已归档番号命中直接记 `done`，不再记成「进行中」占着名额
- 老待办条目第一次读取时按旧 note 文案回推 `reason`，回推不会覆盖显式写过的 `reason`

- `POST /api/backlog/retry {code}`：清掉退避与已试候选，立刻重试
- `POST /api/backlog/ignore {code}`：主动放弃，标 `skipped`
- `POST /api/wish/add {codes, max_size_gb}`：**番号愿望单**，只按番号，
  与订阅共用待办、调度与去重，不需要先订阅演员
- 提交后**失败会回流**：任务失败/取消/记录消失时自动放回 `pending` 并退避重试，
  归档成功后转 `done` —— 以前标成 `queued` 就再没人管，那一部永久漏掉

候选规则是**先过滤再排序**：体积上限、已试过的 infohash 先剔掉，再从剩下的里
按「有字幕 → 高清 → 体积大」挑。首选超限就整部放弃是以前的 bug。
同一番号最多换 3 条候选（`backlog.MAX_TRIES`），按 infohash 记，避免反复撞同一条死种。

订阅面板会顺带列出「看得出你常看」的演员/系列（按已归档元数据统计），
有 javdb ID 的可一键订阅，解析不到时可手填 ID/链接（填过即缓存）；
ID 由 `meta.resolve_id` 用名字搜站内页解析，
结果落 `IDS_PATH`（默认 `/data/ids.json`）缓存 —— 解析不到就显示「缺 ID」，不猜。

三重安全线，缺一不可：

- **游标**：只抓订阅之后出的片，不回填几百部历史
- **去重**：已归档、正在下载的番号一律跳过
- **上限**：每轮最多几条 + 单片体积上限，防止一次轮询吃光磁盘和 云盘配额

## 归档回收

只做决策、不碰文件（`app/cleanup.py`），删除动作由 web 执行：

- 永远保留最近 `CLEANUP_KEEP_RECENT` 个（默认 10），避免误配一条清空
- 可按总容量上限（`CLEANUP_MAX_GB`）或天数（`CLEANUP_OLDER_DAYS`）淘汰最旧的
- 正在下载/上传中的番号绝不入选
- **默认关闭且默认 dry-run**：`/api/cleanup/run` 不带 `confirm=true` 只返回计划清单

## 运行指标

- `bot` 每次任务结束按结果分类（`ok` / `partial` / `no_media` / `upload_fail` / `error`）写 `/data/metrics.json`
- `GET /api/metrics`：总数、成功率、最近成功时间、最近失败原因、待补跑数
- `GET /api/health`：`state.json` 是否可解析 + 待办数 + 归档计数（容器 healthcheck 用）

## 排障

| 现象 | 处理 |
|---|---|
| 磁力一直没进度 | 先自动「暂停→继续」重连一次，仍不动才判死种并留待办（重试只会拿回同一条任务） |
| 只下来一个字幕/小文件 | 投递参数的 `sub_file_index` 被写成单个序号了，应为 `0-<n-1>` |
| 回执「没找到可以下载的链接」 | 消息里必须有 `magnet:` 或 `http(s)://` |
| 番号识别错 | 在消息里显式写一次正确番号，程序优先用消息里的 |
| 上传失败 | 网页「设置 → 存储 → 测试连接」；检查 CD2 账号、目录权限与上传队列 |
| 回执「未授权」 | 把 user id 加进 `ALLOWED_USER_IDS` 并 `docker compose up -d` |

## 按番号搜磁力

只按番号查，不做关键词乱搜；多源、先到先得，`SOURCES` 控制启用与顺序：

| 源 | 端点 | 特点 |
|---|---|---|
| javbus | `/api/magnets/{code}` | JSON，有字幕/高清标记；**无 FC2 条目** |
| sukebei.nyaa.si | `/?page=rss&q=CODE` | RSS，给 infoHash + **做种数**（磁力自拼 tracker） |
| bt4gprx.com | `/search?q=CODE&page=rss` | RSS，内联 magnet，最省事 |

- FC2 番号（`FC2-PPV-…`）javbus 必然 404，路由自动跳过，只问 sukebei / bt4g
- 排序：有字幕 → 高清 → 做种多 → 体积大；同一 infoHash 去重（不分大小写）
- 单源失败只记日志，继续下一个；全失败返回空，不抛

接入点：

- bot：只发番号（如 `SSIS-123`）→ 自动搜磁力，挑排序第一条下载，回执注明来源
- bot：`/find SSIS-123` → 只列前 5 条候选（体积/字幕/高清 + 链接），选一条转发即下载
- 看板：新建面板「搜磁力」→ 顶部先显示资源信息（封面 / 标题 / 日期 / 时长 / 片商 / 演员 / 类别），
  点卡片打开**番号详情页**（封面大图 + 全部字段 + 预览图墙 + javbus 原页链接），
  再选候选点「用这条」填进输入框，仍需手动点「开始下载」（不自动提交）
- FC2 这类 javbus 没有条目的番号会返回 0 条，属正常

## 已知限制

- 搜索范围：javbus 有磁力条目的番号，以及 sukebei / bt4g 收录的番号（FC2 走后两者）
- 资源信息来自 javbus 元数据；FC2 这类查不到的番号只显示标题与体积（元数据缺失时不编造）
- 磁力速度取决于公网做种；未做内网穿透时无法接受外部连接
- 不转码：保留原始文件，播放兼容性取决于源
- 云盘容量、单日上传与离线任务额度以 CD2 挂载的云盘限制为准
- 同一番号视为同一部作品，重复下载需 `/retry`
- 重启后**任务不再丢失**：状态在 `/data/jobs.db`，恢复时会重新过磁盘闸门；
  自己的迅雷任务靠任务 id / infohash 认回并续接，别人的同种子任务一律拒绝接管
- **MetaTube 已实测打通**（2026-10-23）：`SSIS-123`、`ABP-777` 均返回正确标题、
  日期、封面与 provider=JavBus；`FC2-PPV-1234567` 无结果属正常（JavBus 无 FC2 条目）
- 搜索接口不返回 `runtime` / `actors` / `genres` 时，这些字段留空（不编造）；
  NFO 里对应行就不出现
- 若后端在境外且本机直连超时，需配置 `METATUBE_PROXY` 走代理；本环境实测
  直连该主机的 HTTP 端口与 SSH 端口均 TCP 超时，经本地代理才通
- 容器内验收脚本已改为独立测试镜像，但本轮**未执行**（会构建镜像、需要 docker）

## 开发

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-cd2.txt pytest
.venv/bin/python -m pytest tests -q
```

| 模块 | 职责 |
|---|---|
| `app/allinone.py` | 单容器入口：主线程跑 bot 长轮询，后台线程跑网页看板；`--check` / `--health` 自检 |
| `app/main.py` | TG bot 编排：命令、去重、配额、任务租约、待办补跑 |
| `app/web.py` + `templates/index.html` | 零依赖看板与 `/api/*`；磁盘排队、恢复、退避、订阅、迅雷 token 刷新 5 条后台线程；旧版 `webui.html` 留在 `/legacy` |
| `app/store.py` | 任务持久化（标准库 sqlite3）：`jobs` / `state` / `job_events` 三张表 |
| `app/settings.py` | 可热更新的运行时参数：存 `state` 表，网页保存即生效 |
| `app/codes.py` | 番号识别、规范名（`canonical`）、番号与链接配对（`pair`）、目录名归一 |
| `app/core.py` | 状态读写（带 `flock` 的原子合并）、URL 抽取、大小格式化 |
| `app/cloudadd.py` | 云添加链路编排：磁力 → 云盘落地 → 云端整理 → 记账（唯一下载链路） |
| `app/cloudingest.py` | 投递磁力到云盘，以「文件数与总字节连续稳定」判定真的落地 |
| `app/cloudorganize.py` | 云端整理：按体积挑正片、远端改名与移动、原目录 purge |
| `app/xunleipan.py` + `app/xunleipan_sign.py` | 迅雷云盘官方 API 客户端：登录刷新、离线任务、外网直链；风控签名与设备证明 |
| `app/storage/base.py` | 存储后端约定：路径语义、上传完成语义、`FileEntry` / `Quota` |
| `app/storage/cd2_grpc.py` | CD2 gRPC 通道与最小方法桩，按 `/服务名/方法名` 直调 |
| `app/storage/clouddrive2.py` | 唯一存储后端实现：上传、记账、校核、改名、删除 |
| `app/sources.py` | 按番号搜磁力：javbus / sukebei / bt4g 多源注册表、去重排序 |
| `app/find.py` | 关键词搜索（`/api/find`）：javbus + javdb 搜索、字段归一、5 分钟缓存 |
| `app/javbus.py` | javbus JSON API 客户端：元数据与磁力列表 |
| `app/javdbwall.py` | javdb 页面 HTML 解析：列表 → 卡片字段（它没有公开 JSON 接口） |
| `app/meta.py` | 元数据抓取 + 磁盘缓存（javbus → javdb 回退）、名字 → ID 解析 |
| `app/metatube.py` | 自建 MetaTube 刮削后端客户端 |
| `app/metadata.py` | 生成随资源上传的附件：`movie.nfo` / `metadata.json` / `poster.jpg` / `manifest.json` |
| `app/coverstore.py` | 封面与预览图落 Cloudflare R2，页面只读 R2 直链 |
| `app/imgcache.py` | 图片本地缓存：同源 `/proxy` 取到即落盘，按最近使用淘汰 |
| `app/preview.py` | 磁力预览缓存：whatslink 结果按 infohash 存，带 TTL 与失败负缓存 |
| `app/whatslink.py` | 磁力元信息（文件名/体积/文件数/截图），失败带重试 |
| `app/subscribe.py` | 订阅解析与轮询：演员 / 系列，游标与重叠回查 |
| `app/backlog.py` | 订阅发现待办与番号愿望单：排队、退避、失败回流 |
| `app/added.py` | 已添加资源索引：搜磁力时标出云盘里已有的条目 |
| `app/cleanup.py` | 归档回收的纯决策逻辑（不碰文件，删除由 web 执行） |
| `app/faststart.py` | MP4 faststart：ffmpeg 把 moov 提到文件头，浏览器可流式起播 |
| `app/fastfetch.py` | 分块并发下载大文件（faststart 重排前拉原片） |
| `app/netalias.py` | 容器内宿主机地址自动改写（探测 `host.docker.internal`） |
| `app/logbuf.py` | bot 与 web 共写 `/data/x-drive.log`，网页按行读取 |
| `app/notify.py` | Telegram 通知：按事件键去重，不刷屏 |
| `app/retry.py` | 失败分级（网络 / 死种 / 配额 / 配置）+ 指数退避重试 |
| `app/metrics.py` | 运行指标：结果分类计数、最近成功 / 失败 |
| `app/workspace.py` | 任务键归一（`key_of`）与目录归属 / 安全清理工具（本地下载链路已删，仅余工具） |

共 1451 个测试，`python -m pytest tests -q` 约 6 分钟跑完。`tests/bench.py` 是本地计算基准。
