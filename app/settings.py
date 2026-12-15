"""可热更新的运行时参数：存任务库 state 表的 `settings` 键，网页可改、立即生效。

为什么要有这个文件：以前这些参数（配额、重试、并发、刮削开关……）都写在
模块顶层 `os.getenv(...)` 里，进程启动读一次就定死。想改得 SSH 上机改 .env
再重启。现在统一收进这里：

  · 读取优先级：state 表里的 settings > 环境变量 > 默认值；
  · 带 TTL 缓存：同一进程内短时间不重复打库；网页保存后 web 进程立刻失效缓存，
    bot 进程靠 TTL 到期自然读到新值（默认 5 秒，对「下次用到即生效」足够）；
  · 两个进程共享同一份：web 与 bot 挂同一个 ./data，state 表是同一个库文件。

哪些算「启动参数」不进这里（改了必须重启，见 README 的 .env 说明）：
  TELEGRAM_BOT_TOKEN / WEB_PORT /
  TMP_ROOT / STATE_DIR / 各类挂载路径。它们仍走 os.getenv。

刮削源（MetaTube / JavBus）的地址、代理、超时以前也是启动参数，改一次就得
改 .env 再重启；现在收进这里，网页「设置 → 数据源」直接改、下一次调用即生效。
METATUBE_TOKEN 标成 secret：网页只能写、不回显，快照里只给「已设置 / 未设置」。

CloudDrive2 的地址与账号也在这里：
改地址只影响「下一次调用」。密码类同样标 secret。它们没有做成启动参数，
就是为了不用为了换一个网盘去改 .env 再重启容器。
"""
from __future__ import annotations

import os
import threading
import time

# 每一项：key=state 表里的键（也是环境变量名），后面跟 type/默认值/分组/说明。
# 类型用字符串标记，读写时据此转换，避免每个值手写一段 if。
SETTINGS_SPEC: dict[str, dict] = {
    # ── 调度
    #    订阅一轮可能提交十几条、手动提交与恢复也能同时插进来。下载/整理/上传
    #    都是重活，不设上限会在云端瞬间堆出一串任务，既容易被限流，也让每条
    #    任务的等待时间失控。超出的任务留在队列里，前一条收尾后立刻补位。
    "MAX_ACTIVE_JOBS": {"type": "int", "default": 1, "group": "调度",
                        "label": "同时执行任务数",
                        "note": "全局并发上限：所有来源（订阅/手动/恢复）合计，"
                                "默认 1，一条落地结束后自动开始下一条"},
    # ── 调度：订阅
    #    以前订阅只有环境变量 SUBS_INTERVAL（秒），改一次要改 .env 重启。
    #    现在收进设置，单位改成分钟，改完下一次轮询就生效；
    #    订阅自己也可以在「设置」里覆盖间隔/时段/优先级（0 = 跟全局）。
    #    键名带 _MIN：老的 SUBS_INTERVAL 环境变量单位是秒，两个不能同名，
    #    否则老 .env 里的 3600 会被当成 3600 分钟。
    "SUBS_INTERVAL_MIN": {"type": "float", "default": 60.0, "group": "调度",
                          "label": "订阅检查间隔 (分钟)",
                          "note": "所有订阅默认多久查一次；单个订阅可在订阅设置里覆盖。"
                                  "连续几轮没进展会自动放慢（最多 6 小时一次），有新片则回到这个值"},
    "SUBS_MAX_PER_ROUND": {"type": "int", "default": 4, "group": "调度",
                           "label": "每轮最多提交任务数",
                           "note": "一轮里所有订阅合计能提交多少个任务；"
                                   "按订阅优先级分配，轮转着来，谁都别饿死"},
    "SUBS_BACKFILL_PAGES": {"type": "int", "default": 10, "group": "调度",
                            "label": "每轮回填翻页数",
                            "note": "「完整系列」每轮翻多少页往回补；翻到底就停。"
                                    "翻得少不阻塞别的订阅，翻完会自动记住进度"},
    "SUBS_STUCK_PENDING": {"type": "int", "default": 5, "group": "调度",
                           "label": "卡住提醒阈值",
                           "note": "待办积压超过这个数且连续几轮没进展就提醒一次"},
    # ── 刮削
    "SCRAPE": {"type": "bool", "default": True, "group": "刮削",
               "label": "刮削元数据", "note": "关掉就只传视频不生成 NFO/封面"},
    "SCRAPE_NFO": {"type": "bool", "default": True, "group": "刮削",
                   "label": "生成 NFO", "note": "Kodi/Emby 认的 movie.nfo"},
    "SCRAPE_POSTER": {"type": "bool", "default": True, "group": "刮削",
                      "label": "取封面", "note": "poster.jpg"},
    # ── 归档回收
    "CLEANUP_MAX_GB": {"type": "float", "default": 0.0, "group": "内容",
                       "label": "回收容量上限 (GB)", "note": "0 = 关闭"},
    "CLEANUP_KEEP_RECENT": {"type": "int", "default": 10, "group": "内容",
                            "label": "回收保留最近几个", "note": "永远保留最近 N 个"},
    "CLEANUP_OLDER_DAYS": {"type": "float", "default": 0.0, "group": "内容",
                           "label": "回收只考虑多久前的", "note": "0 = 关闭"},
    # ── 数据源：MetaTube（刮削后端）。地址/代理/超时改完下一次请求就生效。
    "METATUBE_URL": {"type": "str", "default": "", "group": "内容",
                     "label": "MetaTube 地址",
                     "note": "例如 http://192.210.135.118:8090；留空 = 未配置刮削"},
    "METATUBE_TOKEN": {"type": "str", "default": "", "group": "内容", "secret": True,
                       "label": "MetaTube Token",
                       "note": "服务端容器里的 TOKEN；只写不回显，留空表示不改"},
    "METATUBE_PROXY": {"type": "str", "default": "", "group": "内容",
                       "label": "MetaTube 代理",
                       "note": "直连超时才填，例如 http://192.168.1.2:7893"},
    "METATUBE_TIMEOUT": {"type": "float", "default": 25.0, "group": "内容",
                         "label": "MetaTube 超时 (秒)", "note": "单次请求超时"},
    "METATUBE_AUTH_HEADER": {"type": "str", "default": "Authorization", "group": "内容",
                             "label": "鉴权头名",
                             "note": "默认 Authorization；服务端换了带法才改"},
    "METATUBE_AUTH_SCHEME": {"type": "str", "default": "Bearer", "group": "内容",
                             "label": "鉴权前缀",
                             "note": "默认 Bearer；留空 = 只发裸 token"},
    # ── 数据源：JavBus（磁力/详情 JSON API，可选源，挂了自动回退 javdb）
    "JAVBUS_BASE": {"type": "str", "default": "https://javbus.master.us.kg", "group": "内容",
                    "label": "JavBus API 地址",
                    "note": "自建 ovnrain/javbus-api 实例的根地址"},
    "JAVBUS_TIMEOUT": {"type": "float", "default": 25.0, "group": "内容",
                       "label": "JavBus 超时 (秒)", "note": "单次请求超时"},
    "META_USE_JAVBUS": {"type": "bool", "default": True, "group": "内容",
                        "label": "优先用 JavBus",
                        "note": "关掉就只走 javdb 页面解析"},
    # ── 图片本地缓存：封面 / 截图取到过就落盘，之后不再请求外网
    #    图床握手不稳（同一张图连打 5 次会有 2 次超时），不缓存就是一半「无封面」。
    "IMG_CACHE_MB": {"type": "float", "default": 200.0, "group": "内容",
                     "label": "图片缓存上限 (MB)",
                     "note": "0 = 不限；超了从最久没用的开始删。缓存目录见下面一行"},
    "IMG_CACHE_DIR": {"type": "str", "default": "", "group": "内容",
                      "label": "图片缓存目录",
                      "note": "留空 = <data>/covers（随 ./data 一起备份）"},
    # ── 云盘归档：磁力直接扔进云盘的离线下载，落地后远端整理，不占本地磁盘
    #    实测（CD2 1.0.18 + 迅雷云盘）：AddOfflineFiles 对假磁力也回 success，
    #    且没有离线任务列表/进度接口，所以「完成」只能靠看云盘目录稳不稳。
    "CLOUD_INGEST": {"type": "bool", "default": False, "group": "存储",
                     "label": "启用云添加",
                     "note": "开：磁力直接进云盘离线下载，落地后远端整理（不占本地盘）。"
                             "关：不接受新任务（本地下载已取消，没有第二条路）"},
    "CLOUD_INBOX": {"type": "str", "default": "", "group": "存储",
                    "label": "离线落地目录",
                    "note": "云盘里的目录，例如 迅雷云盘/我的资源；留空则不允许启用云添加"},
    "AUTO_CLEAN_SOURCE": {"type": "bool", "default": True, "group": "存储",
                          "label": "归档后自动清理源目录",
                          "note": "归档记录落盘后递归删除任务收件目录（含广告、"
                                  "未知残留）；关掉则只删已知丢弃文件，其余挂待清理"},
    "CLOUD_DEST": {"type": "str", "default": "", "group": "存储",
                   "label": "归档根目录（云添加目标）",
                   "note": "整理后的位置，例如 迅雷云盘/X-Drive。"
                           "留空 = 用下面的「归档根目录（兜底）」。"
                           "「归档根目录（兜底）」留空时跟随这一项 —— "
                           "两者本来指的是同一个地方"},
    "CLOUD_LAND_TIMEOUT": {"type": "float", "default": 7200.0, "group": "存储",
                           "label": "等落地上限 (秒)",
                           "note": "超过还没落地就判失败（迅雷侧可能没接收）"},
    "CLOUD_LAND_STABLE": {"type": "int", "default": 3, "group": "存储",
                          "label": "连续几次不变算落地",
                          "note": "云盘没有进度接口，只能看大小稳不稳；默认 3 次"},
    "CLOUD_POLL": {"type": "float", "default": 10.0, "group": "存储",
                   "label": "落地轮询间隔 (秒)", "note": "太密会打疼云盘 API"},
    # ── 迅雷官方直链（api-pan.xunlei.com）：CD2 的 static/GetDownloadUrlPath 只给
    #    内网直链；要外网可播、播放器/IDM 直接能用的链接，走官方 Web API（greasyfork
    #    脚本「迅雷云盘」同款）。凭据从浏览器 localStorage 的 credentials_{clientid} 抄。
    #    直链有有效期，过期要重新取（不做缓存）。
    "XLPAN_CLIENT_ID": {"type": "str", "default": "", "group": "存储", "hidden": True,
                        "secret": True,
                        "label": "迅雷 clientid",
                        "note": "浏览器 localStorage 里 credentials_ 后面那串"},
    "XLPAN_TOKEN": {"type": "str", "default": "", "group": "存储", "secret": True,
                    "hidden": True,
                    "label": "迅雷 access_token",
                    "note": "localStorage credentials_{clientid} 里的 access_token；"
                            "也可填 `Bearer xxx` 完整串"},
    "XLPAN_REFRESH_TOKEN": {"type": "str", "default": "", "group": "存储", "secret": True,
                            "hidden": True,
                            "label": "迅雷 refresh_token",
                            "note": "同一项里的 refresh_token：access_token 到期自动续，"
                                    "配了它就不用再手工抄 access_token"},
    "XLPAN_DEVICE_ID": {"type": "str", "default": "", "group": "存储", "hidden": True,
                        "label": "迅雷 x-device-id", "note": "可选；localStorage 的 deviceid 项"},
    "XLPAN_CAPTCHA_TOKEN": {"type": "str", "default": "", "group": "存储", "secret": True,
                            "hidden": True,
                            "label": "迅雷 x-captcha-token",
                            "note": "写操作的风控凭据：程序自动签发（/v1/shield/captcha/init），"
                                    "一般不用手填"},
    # ── 迅雷凭据的主动续期节奏
    #    access_token 只活 12 小时。续期以前是「用到官方 API 才续」—— 而直链走
    #    CD2、云添加落地判定走 CD2 目录指纹，官方 API 可能一整天没人碰。等到
    #    真要用时早就过期了，而 refresh_token 那时可能已被浏览器轮换掉（旧值作废），
    #    第一次续期就 invalid_grant。改成**过期前主动续**。
    "XLPAN_REFRESH_LEAD": {"type": "float", "default": 3600.0, "group": "存储",
                          "label": "迅雷凭据提前续期 (秒)",
                          "note": "access_token 过期前多久动手续。默认 3600（1 小时）；"
                                  "调大更保险，调小怕续期请求慢"},
    "XLPAN_REFRESH_INTERVAL": {"type": "float", "default": 1800.0, "group": "存储",
                              "label": "迅雷凭据续期检查间隔 (秒)",
                              "note": "多久看一次「快过期了」。默认 1800（30 分钟）"},
    # ── 分块并发下载
    #    「修复可播性」要下载整片（5GB）。单连接拉太慢（实测 CD2 路径
    #    1.4~2.4 MB/s → 40~60 分钟；迅雷外网直链 4.4 MB/s）。服务端支持
    #    Range，拆几段同时拉能快 6 倍。8 并发实测开始吃 503（CDN 限流），
    #    默认取 4。
    "FASTFETCH_CONCURRENCY": {"type": "int", "default": 4, "group": "存储",
                             "label": "分块下载并发数",
                             "note": "下载整片时同时拉几段。默认 4；调大更快但可能"
                                     "触发迅雷 CDN 限流（503）"},
    "STORAGE_ROOT": {"type": "str", "default": "", "group": "存储",
                     "label": "归档根目录（兜底）",
                     "note": "**一般不用填**：留空 = 跟随上面的「归档根目录」（云添加目标）。"
                             "只有当老归档记在别处、而兜底路径要指向那个位置时才填。"
                             "CloudDrive2 里是虚拟路径。"
                             "上方「测试连接」会真去连一次，走云端的后端可能要几十秒"},
    # CloudDrive2（gRPC，19798）
    "CD2_URL": {"type": "str", "default": "", "group": "存储", "only": "clouddrive2",
                "label": "CloudDrive2 地址",
                "note": "例如 http://192.168.1.170:19798（gRPC 与 Web 同端口）"},
    "CD2_USER": {"type": "str", "default": "", "group": "存储", "only": "clouddrive2",
                 "label": "CloudDrive2 账号", "note": "注册用的邮箱"},
    "CD2_PASSWORD": {"type": "str", "default": "", "group": "存储", "only": "clouddrive2", "secret": True,
                     "label": "CloudDrive2 密码", "note": "只写不回显，留空表示不改"},
    "CD2_TLS": {"type": "bool", "default": False, "group": "存储", "only": "clouddrive2",
                "label": "CloudDrive2 用 TLS", "note": "服务端开了 HTTPS(19799) 才勾"},
    "CD2_CA_FILE": {"type": "str", "default": "", "group": "存储", "only": "clouddrive2",
                    "label": "CloudDrive2 CA 文件", "note": "自签证书时填容器内路径"},
    "CD2_CHUNK_MB": {"type": "float", "default": 4.0, "group": "存储", "only": "clouddrive2",
                     "label": "CloudDrive2 写入分片 (MB)", "note": "gRPC 单条消息的字节数"},
    "CD2_CALL_TIMEOUT": {"type": "float", "default": 60.0, "group": "存储", "only": "clouddrive2",
                         "label": "CloudDrive2 调用超时 (秒)", "note": "普通 RPC"},
    "CD2_TASK_TIMEOUT": {"type": "float", "default": 7200.0, "group": "存储", "only": "clouddrive2",
                         "label": "CloudDrive2 上传任务超时 (秒)",
                         "note": "等 CD2 把文件真正传上云的上限"},
    "CD2_LINK_MODE": {"type": "str", "default": "none", "group": "存储", "only": "clouddrive2",
                      "label": "CloudDrive2 链接形态",
                      "choices": ["none", "static", "download-url", "template"],
                      "note": "CD2 没有「创建分享」接口：none=显示路径，static=单文件直链，"
                              "download-url=CD2 官方下载路径（带 cloudname），template=按模板拼"},
    "SHARE_LINK_TEMPLATE": {"type": "str", "default": "", "group": "存储", "only": "clouddrive2",
                            "label": "链接模板",
                            "note": "配合 static 之外的自建浏览页，{path} 会被替换成 URL 编码后的路径"},
}

# ── 展示分层：不改 group（页面仍按 4 个 tab 分），只决定每项在 tab 里怎么摆。
#    key      = 首屏关键参数，让用户一眼就能设；
#    advanced = 折叠进「更多设置」，默认值够用、少数人需要改时才展开；
#    auto     = 系统按默认/环境自动决定，再折进「系统参数（一般不用改）」。
#    snapshot() 里 **spec 会把 tier 一起透传给前端，前端零数据改造即可分层。
TIER_KEY = {
    "MAX_ACTIVE_JOBS", "SUBS_INTERVAL_MIN", "SCRAPE",
    "CLOUD_INGEST", "CLOUD_INBOX", "CLOUD_DEST",
    "CD2_URL", "CD2_USER", "CD2_PASSWORD",
}
TIER_ADVANCED = {
    "SUBS_MAX_PER_ROUND", "SUBS_BACKFILL_PAGES", "SUBS_STUCK_PENDING",
    "SCRAPE_NFO", "SCRAPE_POSTER", "CLEANUP_MAX_GB", "CLEANUP_KEEP_RECENT",
    "METATUBE_URL", "METATUBE_TOKEN", "JAVBUS_BASE", "META_USE_JAVBUS",
    "AUTO_CLEAN_SOURCE", "FASTFETCH_CONCURRENCY",
    "CD2_TLS", "CD2_CA_FILE", "CD2_LINK_MODE",
}
DEFAULT_TIER = "auto"
for _tier_key, _tier_spec in SETTINGS_SPEC.items():
    if _tier_key in TIER_KEY:
        _tier_spec["tier"] = "key"
    elif _tier_key in TIER_ADVANCED:
        _tier_spec["tier"] = "advanced"
    else:
        _tier_spec.setdefault("tier", DEFAULT_TIER)
# 拼错 key 名会让某一项悄悄落到 auto —— 起服务前就炸掉，别等用户找不到入口。
_unknown_tier = (TIER_KEY | TIER_ADVANCED) - set(SETTINGS_SPEC)
if _unknown_tier:
    raise RuntimeError(f"tier 分层里有未知设置键：{sorted(_unknown_tier)}")

# 设置键在 state 表里的名字
SETTINGS_KEY = "settings"
# 缓存多久（秒）：web 进程网页保存后主动失效；bot 进程靠这个 TTL 到期读到新值。
# 5 秒对「下次用到即生效」足够，也不至于让热路径频繁打库。
TTL = 5.0

# 类型转换：读出来（从 JSON/字符串）→ Python 值；写进去（Python 值）→ 存 JSON。
_CAST = {
    "int": lambda v: int(v),
    "float": lambda v: float(v),
    "str": lambda v: str(v),
    "bool": lambda v: str(v).strip().lower() not in ("0", "false", "no", "off", ""),
}


def _coerce(kind: str, value):
    """把任意来源的值（环境变量字符串 / JSON 里的值）转成声明类型。

    P2-5：int 字段收到小数（如前端 v-model.number 把 1.5 送进来）时不静默
    截断成 1，而是抛 ValueError，由上层转成「保存失败：X 需要整数」的可见
    错误。以前 int(1.5)=1 会让用户以为存进去了，其实被悄悄改了值。
    """
    if kind == "bool":
        return _CAST["bool"](value)
    if kind == "int":
        # 是 float 或带小数点的字符串就拒绝，避免静默丢精度
        if isinstance(value, float):
            if not value.is_integer():
                raise ValueError(f"整数项收到小数 {value!r}，需填整数")
            return int(value)
        if isinstance(value, str):
            s = value.strip()
            if s and ("." in s or "e" in s.lower()):
                f = float(s)
                if not f.is_integer():
                    raise ValueError(f"整数项收到小数 {value!r}，需填整数")
                return int(f)
        return int(value)
    return _CAST[kind](value)


class Settings:
    """一组可热更新参数。每个进程一个实例，共享同一份 state 表。

    缓存策略：`get` 优先用缓存，缓存超 TTL 才回查 state 表；`set` 写库后立即
    清本进程缓存（web 保存后自己马上读到新值）。bot 进程不调用 set，只靠 TTL。
    """

    def __init__(self, store):
        self._store = store          # store.Store 实例，有 state_get/state_put
        self._lock = threading.Lock()
        self._cache: dict[str, tuple] = {}   # key -> (value, fetched_at)
        # settings 整包缓存：explicit()/snapshot()/get() 共用，避免热路径每次
        # 都同步查一遍 SQLite；set 写库后立即置空。
        self._state_cache: tuple[dict, float] | None = None

    # ---- 读 state 表里的 settings 包（带 TTL）
    def _state(self) -> dict:
        now = time.time()
        with self._lock:
            hit = self._state_cache
            if hit and now - hit[1] < TTL:
                return hit[0]
        try:
            data = self._store.state_get(SETTINGS_KEY)
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        with self._lock:
            self._state_cache = (data, time.time())
        return data

    def _invalidate(self, keys=()) -> None:
        with self._lock:
            for key in keys:
                self._cache.pop(key, None)
            self._state_cache = None

    # ---- 读单个值（带缓存）
    def get(self, key: str):
        spec = SETTINGS_SPEC.get(key)
        if spec is None:
            raise KeyError(f"未知设置项 {key}")
        now = time.time()
        with self._lock:
            hit = self._cache.get(key)
            if hit and now - hit[1] < TTL:
                return hit[0]
        value = self._read(key, spec)
        with self._lock:
            self._cache[key] = (value, time.time())
        return value

    # ---- 「有没有被显式配过」：设置表 > 环境变量；都没有返回 (False, None)。
    #      刮削源这类参数用它决定要不要回落到模块里的老常量（测试里 monkeypatch 的
    #      就是那些常量，不能被一份空的 settings 覆盖掉）。
    def explicit(self, key: str) -> tuple[bool, object]:
        spec = SETTINGS_SPEC.get(key)
        if spec is None:
            return False, None
        data = self._state()
        if key in data:
            try:
                return True, _coerce(spec["type"], data[key])
            except (TypeError, ValueError):
                return False, None
        env = os_getenv(key)
        if env is not None and env != "":
            try:
                return True, _coerce(spec["type"], env)
            except (TypeError, ValueError):
                return False, None
        return False, None

    # ---- 读「当前生效」的原始来源（网页展示用：区分来自设置/环境变量/默认）
    def _read(self, key: str, spec: dict):
        # 1. state 表里的 settings
        data = self._state()
        if key in data:
            return _coerce(spec["type"], data[key])
        # 2. 环境变量
        env = os_getenv(key)
        if env is not None and env != "":
            return _coerce(spec["type"], env)
        # 3. 默认值
        return spec["default"]

    # ---- 全部设置项的「当前值 + 来源」快照（网页设置面板用）
    def snapshot(self) -> dict:
        data = self._state()
        out = {}
        for key, spec in SETTINGS_SPEC.items():
            if key in data:
                value = _coerce(spec["type"], data[key])
                source = "settings"
            else:
                env = os_getenv(key)
                if env is not None and env != "":
                    value = _coerce(spec["type"], env)
                    source = "env"
                else:
                    value = spec["default"]
                    source = "default"
            if spec.get("secret"):
                # 密钥只写不回显：接口里给空值 + 是否已设置，别把 token 发给浏览器
                out[key] = {"value": "", "configured": bool(value),
                            "source": source, **spec}
            else:
                out[key] = {"value": value, "source": source, **spec}
        return out

    # ---- 写（网页保存）。校验类型，写库，清本进程缓存。
    def set(self, key: str, value) -> bool:
        spec = SETTINGS_SPEC.get(key)
        if spec is None:
            return False
        # 密钥项：网页拿到的永远是空值（见 snapshot），提交上来也是空串。
        # 空串代表「不改」，绝不能把已配置的 token/密码覆盖成空 —— 否则
        # 前端全量提交一次 draft 就会把所有密钥清空（且不可恢复）。
        if spec.get("secret") and (value is None or str(value).strip() == ""):
            return True
        try:
            coerced = _coerce(spec["type"], value)
        except (TypeError, ValueError):
            return False
        try:
            def _apply(data: dict) -> dict:
                data[key] = coerced
                return data
            # state_mutate 在一个 BEGIN IMMEDIATE 事务里读-改-写：
            # 既避免与 bot 进程并发写回 token 时互相覆盖，也保证读到的
            # 是库里的真实当前值（哪怕整体 JSON 曾损坏也不会被整包清空）。
            self._store.state_mutate(SETTINGS_KEY, _apply)
        except Exception:
            return False
        self._invalidate((key,))
        return True

    # ---- 批量写（网页一次保存多个）
    def set_many(self, updates: dict, *, atomic: bool = False) -> dict:
        """批量设置。默认逐项写（兼容旧调用）；atomic=True 时先整体校验，
        任何一项不合法都不落库，避免设置页批量保存出现「一半生效一半失败」。"""
        if not atomic:
            ok, failed = {}, {}
            for key, value in updates.items():
                if self.set(key, value):
                    ok[key] = True
                else:
                    failed[key] = "类型不匹配或写库失败"
            return {"ok": failed == {}, "saved": sorted(ok), "failed": failed}

        prepared: dict = {}
        failed: dict = {}
        for key, value in updates.items():
            spec = SETTINGS_SPEC.get(key)
            if spec is None:
                failed[key] = "未知设置项"
                continue
            if spec.get("secret") and (value is None or str(value).strip() == ""):
                continue
            try:
                prepared[key] = _coerce(spec["type"], value)
            except (TypeError, ValueError):
                failed[key] = "类型不匹配"
        if failed:
            return {"ok": False, "saved": [], "failed": failed}
        if not prepared:
            return {"ok": True, "saved": [], "failed": {}}

        def _apply(data: dict) -> dict:
            data.update(prepared)
            return data

        try:
            self._store.state_mutate(SETTINGS_KEY, _apply)
        except Exception:
            return {"ok": False, "saved": [], "failed": {k: "写库失败" for k in prepared}}
        self._invalidate(prepared)
        return {"ok": True, "saved": sorted(prepared), "failed": {}}


# 环境变量读取：独立成函数便于测试替换。
def os_getenv(key: str):
    return os.getenv(key)


# ───────────────────────── 进程内绑定：给「模块常量」型配置做热更新的桥
#
# metatube / javbus / meta 里那些 BASE、TOKEN、TIMEOUT 是模块导入时一次性读的
# 环境变量。要让网页改完立即生效，又不能把它们改成必传参数（会牵动全部调用方），
# 这里在 web / bot 启动时把 Settings 实例绑到模块级，取配置时先问它。
# 没绑定（单测、离线脚本）就照旧用模块常量。
_bound: Settings | None = None


def bind(instance: Settings | None) -> None:
    """把当前进程用的 Settings 绑给热更新桥。传 None 解绑。"""
    global _bound
    _bound = instance


def bound() -> "Settings | None":
    """当前进程绑定的 Settings（没有就 None）。"""
    return _bound


def bound_get(key: str) -> tuple[bool, object]:
    """(是否显式配置, 值)。没绑定实例时一律当作「没配过」。"""
    inst = _bound
    if inst is None:
        return False, None
    try:
        return inst.explicit(key)
    except Exception:
        return False, None


def hot(key: str, fallback, cast=None):
    """热更新取值：显式配置优先，否则用调用方给的回落值。"""
    ok, value = bound_get(key)
    if not ok:
        return fallback
    if cast is None:
        return value
    try:
        return cast(value)
    except (TypeError, ValueError):
        return fallback
