"""订阅发现待办：把「看到了哪些作品」与「下不下」分开。

为什么需要它：订阅每轮只该提交少量任务（不然一次能吃掉磁盘和 Drive 配额），
但**发现**是另一回事 —— 一页上看到 12 部就该记住 12 部。
以前两者混在游标里：只处理 1 部却把游标推到整批最新，中间的作品永久消失；
某部一直没有磁力，还会把队头堵死，后面的有磁力作品永远排不上。

这里按订阅存一张小表（JSON，复用 core 的加锁读写）：
    {作品番号: {"date", "title", "state", "tries", "next_at", "note", "reason"}}

state 取值：
    pending   已发现，还没拿到磁力（或还没提交），轮到它会再试
    queued    已提交下载（记着 job_id，失败时要靠它放回来）
    skipped   按策略跳过（超体积上限等），不再重试
    done      已归档，闭环结束

reason（机器可读的原因，2026-11 起替代「靠 note 文案猜」）：
    以前判定「这次为什么没下」全靠 note 里有没有某几个字（未满足筛选/超过上限…），
    判定分散在采集、展示、退避三处，文案一改就失配。现在统一记 reason，
    note 退化成给人看的说明，判定只看 reason。
"""
from __future__ import annotations

import logging
import re
import time

from . import core

log = logging.getLogger("x-drive.backlog")

PENDING, QUEUED, SKIPPED, DONE = "pending", "queued", "skipped", "done"

# —— 待办原因：机器可读，判定只看这些码，不再看文案 ——
REASON_NO_MAGNET = "no_magnet"              # 这次没搜到磁力（暂时性）
REASON_FILTERED = "filtered"                # 不满足筛选条件：高清/字幕/做种/关键词（确定性）
REASON_SIZE_LIMIT = "size_limit"            # 体积超上限或低于下限（确定性）
REASON_CANDIDATE_EXHAUSTED = "candidate_exhausted"  # 候选磁力都试过了（暂时性）
REASON_JOB_FAILED = "job_failed"            # 上次提交的任务没成功（暂时性）
REASON_ARCHIVED = "archived"                # 已归档（终态）
REASON_DUPLICATE = "duplicate"              # 已有同番号任务（终态）
REASON_MANUAL = "manual"                    # 用户手动忽略（终态）

# 暂时性原因：条件或资源以后可能变，继续退避重试
REASON_MISS = (REASON_NO_MAGNET, REASON_CANDIDATE_EXHAUSTED, REASON_JOB_FAILED)
# 确定性原因：条件不满足就是不满足，重查也白查 —— 但用户改了条件可以复活
REASON_FINAL = (REASON_FILTERED, REASON_SIZE_LIMIT)
# 终态：不用再管了
REASON_TERMINAL = (REASON_ARCHIVED, REASON_DUPLICATE, REASON_MANUAL)

REASON_LABELS = {
    REASON_NO_MAGNET: "没找到磁力",
    REASON_FILTERED: "不满足筛选",
    REASON_SIZE_LIMIT: "体积不合适",
    REASON_CANDIDATE_EXHAUSTED: "候选都试过了",
    REASON_JOB_FAILED: "提交失败",
    REASON_ARCHIVED: "已归档",
    REASON_DUPLICATE: "重复",
    REASON_MANUAL: "手动忽略",
}

# 没有磁力的作品不必每轮都查：5 分钟后、20 分钟后、1 小时、6 小时… 逐步退避
BACKOFF = (300, 1200, 3600, 21600, 86400)
# 连续几次查不到磁力就自动放弃：资源可能永远不出现，留在待办里只是白占名额
MAX_MISSES = 3
# 确定性不满足（体积/高清/字幕/关键词）连续两次就跳过：条件以后可能改，条目可复活
MAX_FINAL_MISSES = 2
# 每次多备几个候选：队头没磁力时不必等下一轮，也别一次抓太多
EXTRA_CANDIDATES = 3


def reason_of(note: str) -> str:
    """把一句中文说明翻译成机器可读的原因。

    判定只认这张表，别处不要再拿文案做 contains 判断。
    """
    text = note or ""
    if not text:
        return ""
    if "未满足筛选" in text:
        # 「未满足筛选：3 条超过上限 15GB」这类纯体积问题算体积，其它算筛选
        detail = text.split("未满足筛选", 1)[1]
        segs = [s for s in re.split(r"[；;，,]", detail) if s.strip()]
        if segs and all(("超过上限" in s or "低于下限" in s) for s in segs):
            return REASON_SIZE_LIMIT
        return REASON_FILTERED
    rules = (
        ("手动忽略", REASON_MANUAL),
        ("上次提交未成功", REASON_JOB_FAILED),
        ("候选都试过了", REASON_CANDIDATE_EXHAUSTED),
        ("还没有磁力", REASON_NO_MAGNET),
        ("没有磁力", REASON_NO_MAGNET),
        ("命中排除词", REASON_FILTERED),
        ("未包含指定关键词", REASON_FILTERED),
        ("未含字幕", REASON_FILTERED),
        ("非高清", REASON_FILTERED),
        ("清晰度", REASON_FILTERED),
        ("做种数不足", REASON_FILTERED),
        ("超过上限", REASON_SIZE_LIMIT),
        ("低于下限", REASON_SIZE_LIMIT),
    )
    for hint, reason in rules:
        if hint in text:
            return reason
    return ""


def is_retryable(reason: str) -> bool:
    """这个原因值不值得继续退避重试。"""
    return reason in REASON_MISS


def label_of(reason: str) -> str:
    return REASON_LABELS.get(reason or "", "")


def load(path: str) -> dict:
    data = core.load_state(path)
    return data if isinstance(data, dict) else {}


def save(path: str, data: dict) -> None:
    core.save_state(path, data)


def remember(data: dict, sub_key: str, items: list[dict], today: str) -> int:
    """把本轮发现的作品记进待办。返回新增数量。

    今天出的片照样记下来，只是先标 pending 不急着下 —— 它们当天还可能补磁力。
    """
    bucket = data.setdefault(sub_key, {})
    added = 0
    for it in items:
        code = (it.get("code") or "").upper()
        if not code or code in bucket:
            continue
        bucket[code] = {
            "date": it.get("date") or "",
            "title": (it.get("title") or "")[:200],
            "state": PENDING,
            "tries": 0,
            "next_at": 0 if (it.get("date") or "") < today else time.time() + BACKOFF[0],
            "note": "",
            "reason": "",                 # 机器可读原因：判定只看它
            "since": time.time(),          # 进待办的时间：算「等了多久没资源」
        }
        added += 1
    return added


def due(data: dict, sub_key: str, limit: int, now: float | None = None,
        extra: int | None = None) -> list[str]:
    """轮到处理的作品：按日期从旧到新，跳过退避未到点的。

    返回的是**候选**（比 limit 多给几个）：队头某部查出来没磁力时不会白占一个名额，
    调用方顺着往后取即可 —— 这就是队头阻塞的修法。

    extra 是候选池余量（默认 EXTRA_CANDIDATES，可在设置里调大）。
    """
    now = time.time() if now is None else now
    bucket = data.get(sub_key) or {}
    ready = [(v.get("date") or "", code) for code, v in bucket.items()
             if v.get("state") == PENDING and float(v.get("next_at") or 0) <= now]
    ready.sort()
    pool = EXTRA_CANDIDATES if extra is None else max(0, int(extra))
    return [code for _, code in ready[:max(1, int(limit)) + pool]]


def is_miss(note: str) -> bool:
    """旧接口：note 说的是不是「这次没找到磁力」。保留给老调用方。"""
    return reason_of(note) in (REASON_NO_MAGNET, REASON_CANDIDATE_EXHAUSTED)


def mark(data: dict, sub_key: str, code: str, state: str, note: str = "",
         job_id: str | None = None, reason: str = "",
         reason_detail: str = "") -> None:
    """更新一条待办。

    reason 是机器可读原因：不给就从 note 推断一次（老数据兼容）。
    退避与自动跳过只看 reason，不再看文案。
    """
    item = (data.get(sub_key) or {}).get(code.upper())
    if not item:
        return
    item["state"] = state
    item["note"] = note[:200]
    if job_id is not None:
        item["job_id"] = job_id
    # P1-17：旧 reason 不该压过新的 note。以前是
    # `reason or item.get("reason") or reason_of(note)` —— 条目一旦有了 reason，
    # 后续 mark(PENDING, "任务表里已有同番号任务") 这种新原因就被忽略，退避阶梯与
    # REASON_MISS/REASON_FINAL 的自动跳过仍按旧 reason 走。改为：显式 reason 优先；
    # 否则从**本条新 note** 推；推不出才沿用旧 reason。
    r = reason or reason_of(note) or item.get("reason")
    if r:
        item["reason"] = r
    if reason_detail:
        item["reason_detail"] = str(reason_detail)[:200]
    if state == PENDING:
        tries = int(item.get("tries") or 0) + 1
        item["tries"] = tries
        item["next_at"] = time.time() + BACKOFF[min(tries, len(BACKOFF) - 1)]
        # 暂时性原因：连续多次都没着落 = 这部大概不会出现：自动忽略，不再占名额
        if r in REASON_MISS and tries >= MAX_MISSES:
            item["state"] = SKIPPED
            item["note"] = f"{note[:160]}（连续{tries}次{label_of(r) or '没找到磁力'}，已自动忽略）"
        # 确定性原因：不满足就是不满意，连续两轮就跳过；
        # 用户改了筛选条件可以 revive() 放回来（不像「没磁力」那种彻底没戏）
        elif r in REASON_FINAL and tries >= MAX_FINAL_MISSES:
            item["state"] = SKIPPED
            item["note"] = f"{note[:160]}（连续{tries}次{label_of(r) or '不满足条件'}，已自动忽略）"


def revive(data: dict, sub_key: str, codes: list[str] | None = None) -> list[str]:
    """筛选条件改了以后，把被「条件不满足」跳过的条目放回待办重查。

    只复活 REASON_FINAL（体积/高清/字幕/做种/关键词）——
    「没找到磁力」那种条件再改也变不出来，不该复活。
    """
    bucket = data.get(sub_key) or {}
    want = {c.upper() for c in codes} if codes else None
    out = []
    for code, item in bucket.items():
        if item.get("state") != SKIPPED:
            continue
        if want is not None and code not in want:
            continue
        r = item.get("reason") or reason_of(item.get("note") or "")
        if r not in REASON_FINAL:
            continue
        item["state"] = PENDING
        item["tries"] = 0
        item["next_at"] = 0
        item["note"] = "筛选条件已更新，重新检查"
        item.pop("reason", None)
        item.pop("reason_detail", None)
        out.append(code)
    return sorted(out)


def reason_counts(data: dict, sub_key: str = "") -> dict:
    """按原因统计待办条数：给面板看「到底卡在哪儿」。"""
    out: dict[str, int] = {}
    buckets = [data.get(sub_key) or {}] if sub_key else list((data or {}).values())
    for bucket in buckets:
        for item in bucket.values():
            r = item.get("reason") or reason_of(item.get("note") or "")
            if not r:
                continue
            out[r] = out.get(r, 0) + 1
    return out


# 同一个番号最多换几条候选：换太多次是在浪费带宽和时间，且往往说明资源本身有问题
MAX_TRIES = 3


def note_tried(data: dict, sub_key: str, code: str, magnet: str) -> bool:
    """记下「这条磁力试过且失败了」。返回 False 表示已经试到头，别再换源了。

    只记 infohash 而不是整条链接：同一资源在不同站点的链接串不同，
    同 infohash 却是同一份数据，按 hash 去重才挡得住反复撞同一条死种。
    """
    item = (data.get(sub_key) or {}).get(code.upper())
    if not item:
        return False
    from . import xunleipan

    btih = xunleipan.info_hash_of(magnet or "") or (magnet or "")[:60]
    tried = list(item.get("tried") or [])
    if btih and btih not in tried:
        tried.append(btih)
    item["tried"] = tried
    return len(tried) < MAX_TRIES


def tried_of(data: dict, sub_key: str, code: str) -> list[str]:
    return list(((data.get(sub_key) or {}).get(code.upper()) or {}).get("tried") or [])


def counts(data: dict, sub_key: str) -> dict:
    bucket = data.get(sub_key) or {}
    out = {PENDING: 0, QUEUED: 0, SKIPPED: 0, DONE: 0}
    for item in bucket.values():
        state = item.get("state") or PENDING
        out[state] = out.get(state, 0) + 1
    return out


def prune(data: dict, days: float = 90.0, keep: int = 500) -> int:
    """老记录清理：只清已结束的，pending 永不删（删了就等于漏订）。

    P1-16：QUEUED 是「正在飞」的条目（已提交任务、记着 job_id，任务失败时靠它
    放回待办），绝不能当 closed 删 —— 而且 QUEUED 的 next_at 从 mark 起就不再
    刷新，会沿用很久以前的时间戳，正好落进 cutoff 被误删，导致该番号永久漏订。
    真正可清的只有 SKIPPED（已放弃）和 DONE（已完成）。
    """
    cutoff = time.time() - max(1.0, days) * 86400
    removed = 0
    for sub_key, bucket in list(data.items()):
        closed = [(v.get("date") or "", code) for code, v in bucket.items()
                  if v.get("state") in (SKIPPED, DONE)]
        closed.sort()
        if len(closed) > keep:
            for _, code in closed[:len(closed) - keep]:
                bucket.pop(code, None)
                removed += 1
        for code, item in list(bucket.items()):
            if item.get("state") in (SKIPPED, DONE) and float(item.get("next_at") or 0) < cutoff:
                bucket.pop(code, None)
                removed += 1
    return removed
