"""分块并发下载 —— 把一个大文件拆成几段同时拉。

**为什么需要**：单连接拉 5GB 的片子太慢。实测（2026-10-25，迅雷云盘）：
  · CD2 内网 `/static` 路径：单连接 1.4~2.4 MB/s → 5.25GB 要 40~60 分钟
  · 迅雷外网直链：      单连接 4.4 MB/s → 13 分钟
    4 并发：           14.5 MB/s → 6 分钟
    8 并发：           16.8 MB/s，但开始出现 503（CDN 限流）

服务端支持 Range（206 + Content-Range），所以拆段并行拉是合法的。
8 并发实测会吃到 503，默认取 4 —— 稳妥且已经拿到 6 倍提升。

失败退避：某段失败就重试，重试次数用尽就整段放弃（**不**把残缺的文件
当成品传回去 —— 那会毁掉归档）。
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

log = logging.getLogger("x-drive.fastfetch")

DEFAULT_CONCURRENCY = 4
DEFAULT_CHUNK = 16 * 1024 * 1024
DEFAULT_RETRIES = 3
# 每段的超时（秒）—— 单段 16MB，10MB/s 也要 1.6 秒，给足余量
DEFAULT_TIMEOUT = 120.0


class FetchError(RuntimeError):
    """下载失败（某段重试用尽，或服务端不支持 Range）。"""


class FetchCancelled(FetchError):
    """调用方主动取消 / 同批失败提前中止 —— 不再重试。"""


_CONTENT_RANGE_RE = re.compile(r"^\s*bytes\s+(\d+)-(\d+)/(\d+)\s*$", re.I)


def _parse_content_range(value: str) -> tuple[int, int, int] | None:
    """解析 `bytes start-end/total`；格式不对、区间颠倒或越界都返回 None。"""
    m = _CONTENT_RANGE_RE.match(value or "")
    if not m:
        return None
    start, end, total = (int(x) for x in m.groups())
    if total <= 0 or end < start or end >= total:
        return None
    return start, end, total


def _supports_range(url: str, timeout: float) -> tuple[bool, int]:
    """问服务端：支不支持 Range？文件多大？

    返回 (支持?, 总大小)。拿不到总大小就返回 0。
    """
    req = urllib.request.Request(url, headers={"Range": "bytes=0-1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 206:
                return False, 0
            parsed = _parse_content_range(resp.headers.get("Content-Range"))
            if not parsed:
                return False, 0
            start, end, total = parsed
            # 探测请求的是 0-1 两个字节：起点必须是 0，终点也应与请求一致
            if start != 0 or end != min(1, total - 1):
                return False, 0
            return True, total
    except Exception as exc:                    # noqa: BLE001 探不到就当不支持
        # 416 = 范围不合法；501 = 不支持 Range；503 = 限流（探测阶段就限流，
        # 说明并发调太高了 —— 退回去单连接更稳）
        log.info("探测 Range 支持失败（按不支持处理）：%s", str(exc)[:120])
        return False, 0


def _download_range(url: str, start: int, length: int, dest: Path,
                    timeout: float, retries: int,
                    stop: threading.Event | None = None,
                    cancel_check=None, total: int | None = None) -> int:
    """把 [start, start+length) 拉到 dest 的对应偏移。返回写入字节数。

    `cancel_check` 每读一个 1MB 块调一次（返回 True 立即中止），`stop` 用于
    同批其它分段失败后让本段尽快退出 —— 否则「停止」要等整段 16MB 拉完才生效。
    服务端返回的 Content-Range 必须与请求区间和探测总大小一致，且必须读满
    整段；提前 EOF 直接判失败，否则 truncate 过的目标文件看起来大小正常，
    实际却是零洞。
    """
    last = ""
    want_end = start + length - 1
    expected = f"bytes {start}-{want_end}/{total}" if total else f"bytes {start}-{want_end}"
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                url, headers={"Range": f"bytes={start}-{want_end}"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 206:
                    raise FetchError(f"服务端不支持分段下载（HTTP {resp.status}）")
                cr = resp.headers.get("Content-Range")
                parsed = _parse_content_range(cr or "")
                if not parsed:
                    raise FetchError(f"分段 {start} 响应缺少合法 Content-Range：{cr!r}")
                got_start, got_end, got_total = parsed
                if got_start != start or got_end != want_end or (
                        total is not None and got_total != total):
                    raise FetchError(
                        f"分段 {start} 的 Content-Range 不符：{cr!r}，期望 {expected}")
                cl = resp.headers.get("Content-Length")
                if cl is not None:
                    try:
                        if int(cl) != length:
                            raise FetchError(
                                f"分段 {start} 的 Content-Length={cl}，期望 {length}")
                    except ValueError as exc:
                        raise FetchError(
                            f"分段 {start} 的 Content-Length 非法：{cl!r}") from exc
                pos = start
                got = 0
                while got < length:
                    if cancel_check is not None and cancel_check():
                        raise FetchCancelled("用户已停止下载")
                    if stop is not None and stop.is_set():
                        raise FetchCancelled("同批其它分段失败，提前中止")
                    blob = resp.read(min(1024 * 1024, length - got))
                    if not blob:
                        raise FetchError(
                            f"分段 {start} 提前结束：只收到 {got}/{length} 字节")
                    with open(dest, "r+b") as fh:
                        fh.seek(pos)
                        fh.write(blob)
                    pos += len(blob)
                    got += len(blob)
                return got
        except FetchCancelled:
            raise
        except Exception as exc:                # noqa: BLE001 失败重试
            last = f"{type(exc).__name__}: {str(exc)[:120]}"
            if attempt < retries:
                # 退避：503 限流时多等一会儿
                time.sleep(min(2 ** attempt, 8))
                continue
    raise FetchError(f"分段 {start} 起的 {length} 字节下载失败（重试 {retries} 次）：{last}")


def fetch(url: str, dest: Path, *, concurrency: int = DEFAULT_CONCURRENCY,
          chunk: int = DEFAULT_CHUNK, timeout: float = DEFAULT_TIMEOUT,
          retries: int = DEFAULT_RETRIES,
          progress=None, cancel_check=None) -> int:
    """把 url 拉到 dest（分块并发）。返回总字节数。

    progress(done_bytes, total_bytes) 会被周期性调用。
    cancel_check() 返回 True 时在每个 1MB 块边界中止（比等整段 16MB 快得多）。
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)

    ranged, total = _supports_range(url, timeout)
    if not ranged or not total:
        # 服务端不支持 Range → 退回单连接整片拉
        log.info("服务端不支持 Range，改用单连接下载")
        return _fetch_whole(url, dest, timeout, progress, cancel_check=cancel_check)

    log.info("分块下载 %d 字节，%d 并发，每段 %d 字节",
             total, concurrency, chunk)
    # 先把文件撑到目标大小（各线程按偏移写）
    with open(dest, "wb") as fh:
        fh.truncate(total)

    ranges = []
    offset = 0
    while offset < total:
        length = min(chunk, total - offset)
        ranges.append((offset, length))
        offset += length

    done = [0]
    done_lock = threading.Lock()
    errors: list[str] = []
    err_lock = threading.Lock()
    stop = threading.Event()

    def worker(start: int, length: int) -> None:
        if stop.is_set():
            return
        try:
            got = _download_range(url, start, length, dest, timeout, retries,
                                  stop=stop, cancel_check=cancel_check, total=total)
            with done_lock:
                done[0] += got
                if progress:
                    progress(done[0], total)
        except Exception as exc:                # noqa: BLE001
            with err_lock:
                errors.append(str(exc)[:200])
            stop.set()

    threads = []
    for start, length in ranges:
        t = threading.Thread(target=worker, args=(start, length), daemon=True)
        threads.append(t)
    # 同时最多 concurrency 个在跑
    for i in range(0, len(threads), concurrency):
        batch = threads[i:i + concurrency]
        for t in batch:
            t.start()
        for t in batch:
            # 分块检查后每段最多再读 1MB 就会退出；带超时的 join 只防万一
            t.join(timeout=max(timeout, 1.0))
        if errors or stop.is_set():
            break

    if errors:
        raise FetchError("；".join(errors[:3]))
    if done[0] != total:
        stop.set()
        raise FetchError(f"下载不完整：只收到 {done[0]} / {total} 字节")
    size = dest.stat().st_size
    if size != total:
        raise FetchError(f"下载不完整：{size} / {total} 字节")
    return size


def _fetch_whole(url: str, dest: Path, timeout: float, progress=None,
                 cancel_check=None) -> int:
    """单连接整片拉（服务端不支持 Range 时的退路）。"""
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        got = 0
        with open(dest, "wb") as fh:
            while True:
                if cancel_check is not None and cancel_check():
                    raise FetchCancelled("用户已停止下载")
                blob = resp.read(4 * 1024 * 1024)
                if not blob:
                    break
                fh.write(blob)
                got += len(blob)
                if progress and total:
                    progress(got, total)
    if total and got != total:
        raise FetchError(f"下载不完整：{got} / {total} 字节")
    return got
