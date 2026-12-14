"""javbus API 客户端（https://javbus.master.us.kg，ovnrain/javbus-api 的部署实例）。

比解析 javdb 页面可靠得多：直接返回 JSON，磁力带 numberSize（精确字节）、
isHD、hasSubtitle、shareDate，不用靠标签文字去猜。

磁力是两段式：详情接口给出 gid 和 uc，磁力接口必须带上这两个参数，
缺一个就返回 400（实测确认）。所以不能只凭番号猜磁力地址。

所有方法失败时返回 None 或空列表，不抛异常 —— 它是可选数据源，
挂了应该由调用方回退到 javdb，而不是让下载流程崩掉。
"""
from __future__ import annotations

import logging
import os
import re
import time

import httpx

from urllib.parse import quote, urlencode

from . import settings as settings_mod

log = logging.getLogger("x-drive.javbus")

BASE = os.getenv("JAVBUS_BASE", "https://javbus.master.us.kg").rstrip("/")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
TIMEOUT = float(os.getenv("JAVBUS_TIMEOUT", "25") or 25)

_CODE_IN_TITLE = re.compile(r"^([A-Za-z]+-\d+[A-Za-z]*)", re.I)


# 运行时配置：网页「设置 → 数据源」改过的优先，否则用模块常量（env / 默认）。
def base() -> str:
    return str(settings_mod.hot("JAVBUS_BASE", BASE) or "").rstrip("/")


def timeout() -> float:
    return float(settings_mod.hot("JAVBUS_TIMEOUT", TIMEOUT, float) or TIMEOUT)


def _client(client: httpx.AsyncClient | None) -> tuple[httpx.AsyncClient, bool]:
    if client is not None:
        return client, False
    return httpx.AsyncClient(follow_redirects=True, timeout=timeout(),
                             headers={"User-Agent": UA}), True


async def _get(client: httpx.AsyncClient | None, path: str) -> object | None:
    own_client, owned = _client(client)
    try:
        r = await own_client.get(base() + path, headers={"User-Agent": UA})
        if r.status_code != 200:
            log.warning("javbus %s 返回 %s", path, r.status_code)
            return None
        return r.json()
    except Exception as exc:
        log.warning("javbus 请求 %s 失败：%s", path, exc)
        return None
    finally:
        if owned:
            await own_client.aclose()


def _int(value, default: int = 0) -> int:
    """接口字段转 int：`"1,234"`、`None`、`""` 都不该把整条元数据搞崩。"""
    try:
        return int(str(value).replace(",", "").strip() or default)
    except (TypeError, ValueError):
        return default


def _dims(value) -> str:
    """`{width,height}` → `800×538`；认不出留空。"""
    if isinstance(value, dict):
        w, h = value.get("width"), value.get("height")
        if w and h:
            return f"{w}×{h}"
    return ""

def normalize_movie(raw: dict) -> dict:
    """把详情接口的 JSON 摊成我们内部用的字段，缺的留空不编造。"""
    def name_of(v) -> str:
        if isinstance(v, dict):
            return (v.get("name") or "").strip()
        return str(v or "").strip()

    return {
        "code": (raw.get("id") or "").strip().upper(),
        "title": (raw.get("title") or "").strip(),
        "date": (raw.get("date") or "").strip(),
        "duration": f"{raw.get('videoLength')} 分钟" if raw.get("videoLength") else "",
        "director": name_of(raw.get("director")),
        "maker": name_of(raw.get("producer")),
        "publisher": name_of(raw.get("publisher")),
        "series": name_of(raw.get("series")),
        "categories": [name_of(g) for g in (raw.get("genres") or []) if name_of(g)],
        "actors": [name_of(s) for s in (raw.get("stars") or []) if name_of(s)],
        # 演员 ID：订阅必须用它（JavBus 的 filterValue 只认 ID，不认名字）
        "actor_ids": [str((s or {}).get("id") or "").strip()
                      for s in (raw.get("stars") or []) if (s or {}).get("id")],
        "series_id": str((raw.get("series") or {}).get("id") or "").strip()
                     if isinstance(raw.get("series"), dict) else "",
        "cover": (raw.get("img") or "").strip(),
        # 樣品圖像：详情页的「预览图墙」就靠它
        "previews": [str((s or {}).get("src") or (s or {}).get("thumbnail") or "").strip()
                     for s in (raw.get("samples") or []) if (s or {}).get("src") or (s or {}).get("thumbnail")][:8],
        "cover_size": _dims(raw.get("imageSize")),
        "rating": "",
        # 源站**没有**评分与简介字段（实测 2026-10-25：/api/movies/MIMK-186
        # 的原始 JSON 里既没有 score 也没有 summary）—— 早先这里写的是
        # `"review": raw.get("score")`，看着像有评分，其实恒为空；而且
        # 「review」这个键名会被误当成简介（字段名归一里 review→summary）。
        # 结论：javbus 给不了评分与简介，这两项只能靠 metatube（实测那边
        # 也常常是空的）—— 所以界面上「评分」「简介」两行多半不显示，
        # 那是源站能力边界，不是程序漏了。
        "review": "",
        "want": _int(raw.get("want")),                       # 想看人数
        "liked": _int(raw.get("like")),                      # 收藏人数
        "source": "javbus",
        "gid": str(raw.get("gid") or ""),
        "uc": str(raw.get("uc") or ""),
    }


async def movie(code: str, client: httpx.AsyncClient | None = None) -> dict | None:
    """按番号取详情。番号不存在时接口返回 404，这里返回 None。"""
    code = (code or "").strip()
    if not code:
        return None
    data = await _get(client, f"/api/movies/{quote(code, safe='')}")
    if not isinstance(data, dict) or not data.get("id"):
        return None
    info = normalize_movie(data)
    info["url"] = f"{base()}/api/movies/{quote(code, safe='')}"
    info["fetched_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    return info


def normalize_magnet(raw: dict) -> dict | None:
    link = (raw.get("link") or "").strip()
    if not link.lower().startswith("magnet:"):
        return None
    return {
        "magnet": link,
        "size_bytes": _int(raw.get("numberSize")),
        "size_text": (raw.get("size") or "").strip(),
        "is_hd": bool(raw.get("isHD")),
        "has_subtitle": bool(raw.get("hasSubtitle")),
        "share_date": (raw.get("shareDate") or "").strip(),
        "title": (raw.get("title") or "").strip(),
    }


async def magnets(code: str, gid: str, uc: str,
                  client: httpx.AsyncClient | None = None) -> list[dict]:
    """磁力列表。必须先拿到详情里的 gid/uc，缺一不可。"""
    if not code or gid == "" or uc == "":
        return []
    data = await _get(client, f"/api/magnets/{quote(code, safe='')}?{urlencode({'gid': gid, 'uc': uc})}")
    if not isinstance(data, list):
        return []
    out = []
    for raw in data:
        item = normalize_magnet(raw if isinstance(raw, dict) else {})
        if item:
            out.append(item)
    return out


async def magnets_for(code: str, client: httpx.AsyncClient | None = None) -> list[dict]:
    """一步拿到某个番号的所有磁力：先查详情取 gid/uc，再查磁力。"""
    info = await movie(code, client=client)
    if not info:
        return []
    return await magnets(info["code"], info.get("gid", ""), info.get("uc", ""), client=client)


def pick_magnet(items: list[dict], prefer_subtitle: bool = True,
                prefer_hd: bool = True) -> dict | None:
    """挑一条磁力。

    这类片带字幕是刚需，所以字幕优先；同样条件下挑高清，再挑体积最大的
    —— 通常就是画质最好的那版。全部靠结构化字段判断，不靠猜标题。
    """
    if not items:
        return None

    def score(m: dict) -> tuple:
        sub = 0 if (prefer_subtitle and m.get("has_subtitle")) else 1
        hd = 0 if (prefer_hd and m.get("is_hd")) else 1
        return (sub, hd, -int(m.get("size_bytes") or 0))

    return sorted(items, key=score)[0]


async def search_magnets(code: str, client: httpx.AsyncClient | None = None,
                         limit: int = 8) -> list[dict]:
    """按番号搜磁力，按「有字幕 → 高清 → 体积大」排好序返回。

    这是本程序唯一的「资源搜索」入口：只按番号查，不做关键词乱搜。
    """
    items = await magnets_for(code, client=client)
    if not items:
        return []
    ordered = sorted(items, key=lambda m: (
        0 if m.get("has_subtitle") else 1,
        0 if m.get("is_hd") else 1,
        -int(m.get("size_bytes") or 0),
    ))
    return ordered[:max(1, limit)]

def parse_movies(payload: object) -> list[dict]:
    """列表接口（演员/系列/搜索）里的影片条目。"""
    if not isinstance(payload, dict):
        return []
    out = []
    for raw in payload.get("movies") or []:
        if not isinstance(raw, dict):
            continue
        code = (raw.get("id") or "").strip().upper()
        if not code:
            continue
        out.append({
            "code": code,
            "date": (raw.get("date") or "").strip(),
            "title": (raw.get("title") or "").strip(),
            "cover": (raw.get("img") or "").strip(),
        # 樣品圖像：详情页的「预览图墙」就靠它
        "previews": [str((s or {}).get("src") or (s or {}).get("thumbnail") or "").strip()
                     for s in (raw.get("samples") or []) if (s or {}).get("src") or (s or {}).get("thumbnail")][:8],
        "cover_size": _dims(raw.get("imageSize")),
            "tags": list(raw.get("tags") or []),
        })
    return out


async def list_movies(filter_type: str, filter_value: str, page: int = 1,
                      client: httpx.AsyncClient | None = None) -> list[dict]:
    """演员（star）或系列（series）的作品列表，只取有磁力的。"""
    if not filter_type or not filter_value:
        return []
    path = "/api/movies?" + urlencode({
        "filterType": filter_type, "filterValue": filter_value,
        "magnet": "all", "page": int(page)})
    return parse_movies(await _get(client, path))


async def search(keyword: str, page: int = 1,
                 client: httpx.AsyncClient | None = None) -> list[dict]:
    if not keyword:
        return []
    params = {"keyword": keyword}
    if int(page) > 1:
        params["page"] = int(page)
    path = "/api/movies/search?" + urlencode(params)
    return parse_movies(await _get(client, path))


async def available(client: httpx.AsyncClient | None = None) -> bool:
    """这个数据源当前能不能用。订阅/元数据决定要不要回退时先问一下。"""
    data = await _get(client, "/api/movies?page=1")
    return isinstance(data, dict) and isinstance(data.get("movies"), list)
