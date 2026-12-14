"""番号元数据：从 javdb 抓标题、日期、时长、导演、片商、评分、类别、演员、封面。

为什么要缓存到磁盘：一个番号的信息基本不变，抓一次就够。重复抓既慢又容易
被站点限流。缓存命中时零网络请求。

设计原则：
  · 抓不到就是 None，绝不抛异常给调用方 —— 元数据是锦上添花，不能影响下载上传
  · 番号必须精确匹配，宁可不显示，也不能把别的片子的信息挂到这个番号上
  · 请求之间留最小间隔，避免把站点打疼
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
import time

import httpx

from . import codes, core, javbus, metatube

log = logging.getLogger("x-drive.meta")

BASE = "https://javdb.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
TIMEOUT = 20.0
# 两次外部请求之间的最小间隔（秒），只在本进程内生效
MIN_INTERVAL = float(os.getenv("META_MIN_INTERVAL", "1.5") or 0)
CACHE_PATH = os.getenv("META_PATH", "/data/meta.json")
# 优先用 javbus（JSON 接口，字段更全）；关掉或它挂了会回退到 javdb。
# 网页「设置 → 数据源」可以热改（settings.hot），改完下一次刮削就按新值走。
USE_JAVBUS = os.getenv("META_USE_JAVBUS", "1") not in ("0", "false", "False")


def _use_javbus() -> bool:
    from . import settings as settings_mod
    return bool(settings_mod.hot("META_USE_JAVBUS", USE_JAVBUS, bool))

_lock = threading.Lock()
_last_call = 0.0

# 详情页每个属性都长这样：<strong>片商:</strong>\n &nbsp;<span class="value">...</span>
_FIELD_RE = re.compile(
    r"<strong>(番號|日期|時長|導演|片商|評分|類別|演員):</strong>\s*(.*?)</div>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_COVER_RE = re.compile(r'<img[^>]*src="(https://[^"]*?/covers/[^"]+)"')
# 详情页「樣張」里的大图：和封面同源，用来做预览图墙
_PREVIEW_RE = re.compile(r'class="preview-images"[^>]*>.*?</div>', re.S)
# javdb 详情页：樣張是 <a class="tile-item" href="https://…/samples/…">
_DB_PREVIEW_RE = re.compile(r'href="(https://[^"]*?/samples/[^"]+)"')
_PREVIEW_IMG_RE = re.compile(r'href="(https://[^"]*?/samples/[^"]+)"|src="(https://[^"]*?/samples/[^"]+)"')
_CODE_IN_SEARCH = re.compile(
    r'href="(/v/[A-Za-z0-9]+)" class="box"[^>]*>(.*?)</a>', re.S)


def _text(raw: str) -> str:
    return _TAG_RE.sub("", raw).replace("&nbsp;", " ").strip()


def _values(raw: str) -> list[str]:
    """一个属性里的所有取值；有链接就取链接文字，否则取纯文本。"""
    links = [m.strip() for m in re.findall(r"<a[^>]*>([^<]+)</a>", raw)]
    if links:
        return [x for x in links if x]
    stripped = _text(raw)
    return [stripped] if stripped else []


def parse_detail(html: str, code: str) -> dict:
    """解析详情页。字段缺失就留空，不编造。"""
    fields = {m.group(1): m.group(2) for m in _FIELD_RE.finditer(html)}

    def one(name: str) -> str:
        vals = _values(fields.get(name, ""))
        return vals[0] if vals else ""

    def many(name: str) -> list[str]:
        return _values(fields.get(name, ""))

    title = ""
    m = re.search(r'<h2 class="title is-4">(.*?)</h2>', html, re.S)
    if m:
        # 标题里含 <strong>番号</strong>，先摘掉再用剩余的当标题
        body = re.sub(r"<strong>[^<]*</strong>", " ", m.group(1))
        title = re.sub(r"\s+", " ", _text(body)).strip()

    cover = ""
    m = _COVER_RE.search(html)
    if m:
        cover = m.group(1)

    # 预览图（樣張）：详情页里单独一块，抓不到就空列表
    previews: list[str] = []
    block = _PREVIEW_RE.search(html)
    if block:
        for hit in _PREVIEW_IMG_RE.finditer(block.group(0)):
            url = hit.group(1) or hit.group(2)
            if url and url not in previews:
                previews.append(url)
    if not previews:
        # javdb 版式：不管有没有 preview-images 块，都按 samples 链接兜底抓一次
        for url in _DB_PREVIEW_RE.findall(html):
            if url not in previews:
                previews.append(url)

    rating = one("評分")
    stars = ""
    if rating:
        m = re.search(r"(\d+(?:\.\d+)?)\s*分", rating)
        if m:
            stars = m.group(1)

    return {
        "code": code,
        "title": title,
        "date": one("日期"),
        "duration": one("時長"),
        "director": one("導演"),
        "maker": one("片商"),
        "rating": stars,
        "categories": many("類別"),
        "actors": many("演員"),
        "cover": cover,
        "previews": previews[:8],
        "url": f"{BASE}/search?q={code}",
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def parse_search(html: str, code: str) -> str | None:
    """从搜索结果里找精确匹配的那个番号，返回详情页路径。

    只认 <strong> 里和番号完全一致的那一条。搜 SSIS-123 时站点会顺带返回
    SSIS-023、SSIS-103 之类的相近结果，随便取第一条就会挂错信息。
    """
    want = (code or "").upper()
    for m in _CODE_IN_SEARCH.finditer(html):
        path, block = m.group(1), m.group(2)
        for hit in re.findall(r"<strong>([^<]+)</strong>", block):
            if hit.strip().upper() == want:
                return path
    # 兜底：有些版式把 strong 放在 a 标签外面
    for m in re.finditer(r"<strong>([^<]+)</strong>", html):
        if m.group(1).strip().upper() == want:
            head = html[: m.start()]
            paths = re.findall(r'href="(/v/[A-Za-z0-9]+)"', head)
            if paths:
                return paths[-1]
    return None


# ---------------------------------------------------------------- ID 解析
# 订阅要的是 javdb 的 actor/series ID，而元数据里只有名字。
# 这里按名字去站内搜索页取 ID，结果落盘缓存 —— 名字不变，ID 也不会变。

IDS_PATH = os.getenv("IDS_PATH", "/data/ids.json")
_COOKIES = {"over18": "1", "locale": "zh", "theme": "auto"}
_ID_RE = {
    "actor": re.compile(r'href="/actors/([^"?/#]+)'),
    "series": re.compile(r'href="/series/([^"?/#]+)'),
}
_NAV_IDS = {"censored", "uncensored", "western"}

def _id_key(kind: str, name: str) -> str:
    return f"{kind}:{(name or '').strip().lower()}"

def extract_id(html: str, name: str, kind: str = "actor") -> str | None:
    """从搜索页里找这个名字对应的 ID。

    要求名字和链接文字同时出现，且取最近的链接 —— 站内导航也有 /actors/xxx，
    光看第一个链接必然拿错（`/actors/censored` 之类）。
    """
    name = (name or "").strip()
    if not name:
        return None
    seg = "actors" if kind == "actor" else "series"
    anchor = re.compile(rf'href="/{seg}/([^"?/#]+)"[^>]*>(.*?)</a>', re.S)
    # 优先：名字就在这个链接自己的文字里（最稳）
    for m in anchor.finditer(html):
        if m.group(1) in _NAV_IDS:
            continue
        if name in _text(m.group(2)):
            return m.group(1)
    # 退一步：名字紧跟链接之后（站内卡片常把名字放在 <a> 外的 <strong> 里）
    for m in anchor.finditer(html):
        if m.group(1) in _NAV_IDS:
            continue
        tail = html[m.end():m.end() + 120]
        if name in _text(tail):
            return m.group(1)
    return None

def cached_id(name: str, kind: str = "actor") -> str | None:
    try:
        data = core.load_state(IDS_PATH)
    except Exception:
        return None
    value = data.get(_id_key(kind, name))
    return value if isinstance(value, str) and value else None

def _save_id(name: str, kind: str, value: str) -> None:
    try:
        core.update_state(IDS_PATH, {_id_key(kind, name): value})
    except OSError as exc:
        log.warning("ID 缓存写入失败：%s", exc)

async def resolve_id(name: str, kind: str = "actor", client: httpx.AsyncClient | None = None,
                     timeout: float = TIMEOUT) -> str | None:
    """名字 → javdb ID。查不到返回 None，不抛异常（订阅是锦上添花）。"""
    name = (name or "").strip()
    if not name:
        return None
    hit = cached_id(name, kind)
    if hit:
        return hit
    own = client is None
    cli = client or httpx.AsyncClient(follow_redirects=True, timeout=timeout, headers={"User-Agent": UA},
                                      cookies=_COOKIES)
    try:
        await _throttle()
        r = await cli.get(f"{BASE}/search", params={"q": name, "f": kind})
        if r.status_code != 200:
            log.warning("javdb 搜索 %s 返回 %s", name, r.status_code)
            return None
        value = extract_id(r.text, name, kind)
        if value:
            _save_id(name, kind, value)
        return value
    except Exception as exc:
        log.warning("解析 %s 的 ID 失败：%s", kind, name, exc)
        return None
    finally:
        if own:
            await cli.aclose()

def load_cache(path: str | None = None) -> dict:
    return core.load_state(path or CACHE_PATH)


def save_cache(data: dict, path: str | None = None) -> None:
    core.save_state(path or CACHE_PATH, data)


def cached(code: str, path: str | None = None) -> dict | None:
    """只查缓存，不联网。看板渲染走这条路径。"""
    if not code:
        return None
    data = load_cache(path)
    for key in _lookup_keys(code):
        item = data.get(key)
        if isinstance(item, dict) and item:
            return item
    return None


def _lookup_keys(code: str) -> list[str]:
    """查元数据时该试哪些名字（按优先级）。

    归档目录名**不一定等于番号** —— 云添加用磁力原名做目录名（实测
    `mimk-186ch`，因为番号粘连了后缀认不出来），直接拿它去查 JavBus 会
    404，元数据就整条丢了。所以先试归一后的规范番号，再退回原名。

    顺序要紧：规范番号优先 —— 磁力原名可能对应好几部片（`MIMK-186ch` 是
    「MIMK-186 的中文版」），认出来的那个才是这部。

    FC2 还要多试一个别名：JavDB 的番号是 `FC2-3087371`，而 JavBus /
    MetaTube 用 `FC2-PPV-3087371`。只拿一种写法去精确匹配，另一站就永远
    查不到，海报和演员全丢。
    """
    raw = (code or "").strip()
    keys: list[str] = []
    canonical = codes.canonical(raw)
    if canonical:
        keys.append(canonical)
    upper = raw.upper()
    if upper not in keys:
        keys.append(upper)
    for key in list(keys):
        alias = ""
        m = re.match(r"^FC2-PPV-(\d+)$", key.upper())
        if m:
            alias = f"FC2-{m.group(1)}"
        else:
            m = re.match(r"^FC2-(\d+)$", key.upper())
            if m:
                alias = f"FC2-PPV-{m.group(1)}"
        if alias and alias not in keys:
            keys.append(alias)
    return keys


async def _throttle() -> None:
    """把两次外部请求隔开 MIN_INTERVAL 秒。

    以前是「持锁 time.sleep」：一个刮削线程睡着时，其它线程全堵在锁上；
    而它又在 bot 的 asyncio 事件循环里被 await 调用，批量归档时每部片子
    直接把 Telegram 更新卡 1.5 秒。现在锁内只预占时间片，等待交给
    asyncio.sleep，不阻塞事件循环。
    """
    global _last_call
    if MIN_INTERVAL <= 0:
        return
    with _lock:
        now = time.monotonic()
        wait = MIN_INTERVAL - (now - _last_call)
        _last_call = now + max(wait, 0.0)
    if wait > 0:
        await asyncio.sleep(wait)


def _save(info: dict, code: str, path: str | None = None) -> None:
    """写缓存。失败只记日志 —— 缓存写不进去不该让本次查询失败。

    已有缓存里多出来的字段（比如后来才加的预览图）要保住：
    源码升级后不必清缓存重抓，旧记录也照样能补上新字段。
    """
    try:
        with _lock:
            data = load_cache(path)
            old = data.get(code) if isinstance(data.get(code), dict) else {}
            data[code] = {**old, **info}
            save_cache(data, path)
    except OSError as exc:
        log.warning("元数据缓存写入失败：%s", exc)


async def lookup(code: str, path: str | None = None, client: httpx.AsyncClient | None = None,
                 timeout: float = TIMEOUT, refresh: bool = False) -> dict | None:
    """按番号取元数据：先看缓存，没有再联网抓，抓到就写缓存。

    任何失败都返回 None，不抛异常 —— 调用方不该因为查不到信息而中断下载。

    查的名字按 _lookup_keys 依次试：归档目录名可能是磁力原名（`mimk-186ch`），
    直接拿去查会 404 —— 那样整条归档的元数据就没了。

    refresh=True 时**跳过缓存**直接联网重抓 —— 手动刮削要用：
    缓存里的旧记录可能缺字段（缓存是当年抓的），不重抓就永远补不上。
    """
    keys = _lookup_keys(code)
    if not keys:
        return None
    if not refresh:
        hit = cached(code, path)
        if hit:
            return hit

    own = client is None
    cli = client or httpx.AsyncClient(follow_redirects=True, timeout=timeout,
                                      headers={"User-Agent": UA})
    try:
        # 优先 javbus：直接返回 JSON，字段更全（导演/片商/发行商/系列/精确时长），
        # 不用解析 HTML。它挂了再回退到 javdb。
        if _use_javbus():
            for key in keys:
                try:
                    info = await javbus.movie(key, client=cli)
                except Exception as exc:
                    log.warning("javbus 查 %s 出错：%s", key, exc)
                    info = None
                if info and info.get("title"):
                    if not info.get("rating"):
                        info["rating"] = ""
                    _save(info, key, path)
                    return info
                # 这个名字查不到就换下一个（磁力原名 → 规范番号）
                if len(keys) > 1:
                    log.info("javbus 没有 %s，改查 %s", key, "、".join(keys))

        await _throttle()
        path_part = ""
        used_key = keys[0]
        try:
            for key in keys:
                r = await cli.get(f"{BASE}/search", params={"q": key}, headers={"User-Agent": UA})
                if r.status_code != 200:
                    log.warning("javdb 搜索 %s 返回 %s", key, r.status_code)
                    continue
                found = parse_search(r.text, key)
                if not found:
                    log.info("javdb 没有 %s 的精确匹配", key)
                    continue
                path_part, used_key = found, key
                break
            if path_part:
                await _throttle()
                r2 = await cli.get(BASE + path_part, headers={"User-Agent": UA})
                if r2.status_code != 200:
                    log.warning("javdb 详情 %s 返回 %s", path_part, r2.status_code)
                else:
                    info = parse_detail(r2.text, used_key)
                    if not info.get("title"):
                        log.info("%s 详情页没有解析出标题，不写缓存", used_key)
                    else:
                        info["url"] = BASE + path_part
                        # 用 FC2 别名命中时，记录仍归到请求的规范番号上，
                        # 免得 meta.code 与归档番号对不上。
                        if used_key != keys[0] and codes.equivalent(used_key, keys[0]):
                            info["code"] = keys[0]
                            used_key = keys[0]
                        _save(info, used_key, path)
                        return info
        except Exception as exc:
            log.warning("javdb 查询 %s 失败：%s", code, exc)

        # ③ MetaTube 兜底：JavBus / JavDB 都不收录的番号（典型 FC2）在这里
        # 能拿到标题、封面、日期、演员；结果落同一个 meta 缓存，搜磁力、
        # 归档和补抓都走这一条。
        if metatube.configured():
            try:
                fresh = await metatube.scrape(keys[0])
            except Exception as exc:
                log.warning("metatube 查询 %s 失败：%s", code, exc)
                fresh = None
            if fresh and metatube.matches(keys[0], fresh):
                fresh = {**fresh, "code": keys[0], "source": "metatube"}
                _save(fresh, keys[0], path)
                return fresh
        return None
    except Exception as exc:
        log.warning("javdb 查询 %s 失败：%s", code, exc)
        return None
    finally:
        if own:
            await cli.aclose()
