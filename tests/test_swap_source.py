"""死种换源：云添加时迅雷解析失败，就换候选池里的下一条，而不是反复撞同一条。

2026-10-25 取消本地下载后，云添加是唯一的下载链路，但死种换源的能力要保住：
迅雷云盘对 0 个做种的种子会回「解析失败」，这时换一条候选重投才有意义。

按 **infohash** 判同源 —— 同一种子换不同 tracker 参数不该被当成「新候选」
反复撞。全部离线：提交/落地一律打桩。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import backlog, cloudadd, cloudingest, main, sources, store, web


def _magnet(btih: str) -> str:
    return f"magnet:?xt=urn:btih:{btih}"


# ─────────────────────────────────────────── next_candidate_magnet

def test_next_candidate_skips_tried_infohash(monkeypatch):
    """换源要按 infohash 跳已试过的，而不是按磁力字符串。"""
    tried = {"a" * 40}
    async def fake_search(code, client=None, limit=30):
        return [
            {"magnet": _magnet("a" * 40), "has_subtitle": True, "is_hd": True,
             "seeders": 10, "size_bytes": 1},          # 已试过
            {"magnet": _magnet("b" * 40), "has_subtitle": False, "is_hd": False,
             "seeders": 1, "size_bytes": 1},           # 新候选
        ]
    monkeypatch.setattr(sources, "search", fake_search)

    got = asyncio.run(main.next_candidate_magnet("SSIS-123", tried))

    assert got == _magnet("b" * 40)


def test_next_candidate_returns_empty_when_all_tried(monkeypatch):
    tried = {"a" * 40}
    async def fake_search(code, client=None, limit=30):
        return [{"magnet": _magnet("a" * 40), "has_subtitle": True, "is_hd": True,
                 "seeders": 1, "size_bytes": 1}]
    monkeypatch.setattr(sources, "search", fake_search)

    assert asyncio.run(main.next_candidate_magnet("SSIS-123", tried)) == ""


def test_next_candidate_empty_for_no_code(monkeypatch):
    assert asyncio.run(main.next_candidate_magnet("", set())) == ""


# ─────────────────────────────────────────── 云添加的死种换源

class _Landing:
    def __init__(self, folder="SEED-1", total=1024):
        self.folder = folder
        self.total = total
        self.files = [{"name": "v.mp4", "size": total}]


def _mk_cfg(tmp_path):
    return main.Config(
        token="x", allowed={1}, max_mb=10,
        concurrency=1, state_path=str(tmp_path / "s.json"), tmp_root=str(tmp_path / "dl"),
        pending_dir=str(tmp_path / "p"),
        metrics_path=str(tmp_path / "m.json"), state_dir=str(tmp_path / "work"),
        jobs_db=str(tmp_path / "jobs.db"),
    )


def _install(monkeypatch, tmp_path, wait_side_effect):
    """把云添加的每一步换成假的：提交、等待、整理、记账。"""
    cfg = _mk_cfg(tmp_path)
    monkeypatch.setattr(main, "_STORE", None)
    monkeypatch.setattr(main.storage, "get", lambda: SimpleNamespace(kind="clouddrive2"))
    monkeypatch.setattr(cloudadd, "ready", lambda get: (True, "ok"))
    monkeypatch.setattr(cloudadd, "destinations", lambda get: ("inbox", "dest"))
    monkeypatch.setattr(cloudadd, "task_inbox", lambda inbox, key: f"{inbox}/{key}")

    submitted: list[str] = []

    def fake_submit(backend, source, my_inbox):
        submitted.append(source)
        return {"before": {}, "inbox": my_inbox}

    monkeypatch.setattr(cloudadd, "submit", fake_submit)

    async def fake_wait(backend, my_inbox, before, source, **kw):
        eff = wait_side_effect() if callable(wait_side_effect) else wait_side_effect
        if isinstance(eff, Exception):
            raise eff
        return [_Landing()]

    monkeypatch.setattr(cloudadd, "wait_landing", fake_wait)
    monkeypatch.setattr(cloudadd, "organize_landed", lambda *a, **k: (
        [{"folder": "DEMO-1", "path": "clouddrive2:dest/DEMO-1", "backend": "clouddrive2",
          "root": "dest", "rel": "dest/DEMO-1", "files": ["DEMO-1.mp4"],
          "files_detail": [{"name": "DEMO-1.mp4", "size": 1024}], "size": 1024,
          "inbox": "inbox/task"}], [], []))
    monkeypatch.setattr(cloudadd, "clean_sources", lambda *a, **k: [])
    monkeypatch.setattr(cloudadd, "build_record", lambda rec, scraped=None, **kw: {
        "code": rec["folder"], "path": rec["path"], "files": rec["files"],
        "size": rec["size"], "source": kw.get("source", ""),
        "infohash": kw.get("infohash", "")})
    return cfg, submitted


def _async_progress():
    async def p(text):
        pass
    return p


def test_dead_seed_swaps_source_then_succeeds(tmp_path, monkeypatch):
    """第一次死种，换源后第二次成功，且两次磁力不同。"""
    dead = RuntimeError("迅雷侧拒绝了这次下载：解析失败，请重试或更换链接")
    calls = {"n": 0}

    def side_effect():
        calls["n"] += 1
        return dead if calls["n"] == 1 else None   # 第一次死种，之后成功

    cfg, submitted = _install(monkeypatch, tmp_path, side_effect)

    async def fake_search(code, client=None, limit=30):
        return [
            {"magnet": _magnet("a" * 40), "has_subtitle": True, "is_hd": True,
             "seeders": 1, "size_bytes": 1},
            {"magnet": _magnet("b" * 40), "has_subtitle": False, "is_hd": False,
             "seeders": 0, "size_bytes": 1},
        ]
    monkeypatch.setattr(sources, "search", fake_search)

    reply = asyncio.run(main.run_task(
        cfg, None, {}, "SSIS-123 " + _magnet("a" * 40), _async_progress()))

    assert "✅" in reply, reply
    assert len(submitted) == 2, f"应该先投死种再换源：{submitted}"
    assert submitted[0] == _magnet("a" * 40)
    assert submitted[1] == _magnet("b" * 40), "换源后应投新候选，不是重试同一条"


def test_dead_seed_gives_up_when_no_other_candidate(tmp_path, monkeypatch):
    """候选池里只有那一条死种时，换不到就按死种收尾，不死循环。"""
    dead = RuntimeError("迅雷侧拒绝了这次下载：解析失败，请重试或更换链接")
    cfg, submitted = _install(monkeypatch, tmp_path, dead)

    async def fake_search(code, client=None, limit=30):
        return [{"magnet": _magnet("a" * 40), "has_subtitle": True, "is_hd": True,
                 "seeders": 1, "size_bytes": 1}]
    monkeypatch.setattr(sources, "search", fake_search)

    reply = asyncio.run(main.run_task(
        cfg, None, {}, "SSIS-123 " + _magnet("a" * 40), _async_progress()))

    assert "✅" not in reply
    # 只投了一次（死种），换源发现没有别的候选就放弃，不会反复投
    assert len(submitted) == 1


def test_bot_organize_all_failed_reports_reason_not_index_error(tmp_path, monkeypatch):
    """全部落地条目整理失败时，应报真实整理错误，不能崩成 list index out of range。"""
    cfg, _submitted = _install(monkeypatch, tmp_path, None)
    monkeypatch.setattr(cloudadd, "organize_landed", lambda *a, **k: (
        [], [], [{"source": "DEMO-1", "error": "目标已存在：DEMO-1.srt"}]))

    reply = asyncio.run(main.run_task(
        cfg, None, {}, "SSIS-123 " + _magnet("a" * 40), _async_progress()))

    assert "list index out of range" not in reply
    assert "云盘整理失败" in reply and "目标已存在" in reply
    row = next(r for r in store.Store(cfg.jobs_db).recent(10)
               if r["code"] == "SSIS-123")
    assert row["stage"] == "failed"
    assert "目标已存在" in (row["error"] or "")


def test_bot_violation_swaps_source_too(tmp_path, monkeypatch):
    """违规资源与死种走同一套换源路径。"""
    rejected = RuntimeError("迅雷侧拒绝了这次下载：违规资源，无法添加")
    calls = {"n": 0}

    def side_effect():
        calls["n"] += 1
        return rejected if calls["n"] == 1 else None

    cfg, submitted = _install(monkeypatch, tmp_path, side_effect)

    async def fake_search(code, client=None, limit=30):
        return [
            {"magnet": _magnet("a" * 40), "has_subtitle": False, "is_hd": False,
             "seeders": 1, "size_bytes": 1},
            {"magnet": _magnet("b" * 40), "has_subtitle": False, "is_hd": False,
             "seeders": 1, "size_bytes": 1},
        ]
    monkeypatch.setattr(sources, "search", fake_search)

    reply = asyncio.run(main.run_task(
        cfg, None, {}, "SSIS-123 " + _magnet("a" * 40), _async_progress()))

    assert "✅" in reply, reply
    assert submitted == [_magnet("a" * 40), _magnet("b" * 40)]


# ─────────────────────────────────────────── 网页侧云添加的违规换源

class _WebLanding:
    def __init__(self, folder="DEMO-1", total=1024):
        self.folder = folder
        self.total = total
        self.files = [{"name": "DEMO-1.mp4", "size": total}]


def _install_web(monkeypatch, tmp_path, wait_effect):
    from types import SimpleNamespace

    st = store.Store(str(tmp_path / "jobs.db"))
    monkeypatch.setattr(web, "STORE", st)
    monkeypatch.setattr(web, "STATE", str(tmp_path / "state.json"))
    monkeypatch.setattr(web, "JOBS", {})
    monkeypatch.setattr(web, "LEASES", {})
    monkeypatch.setattr(web, "_lease_live", {})
    monkeypatch.setattr(web, "CANCEL", {})
    monkeypatch.setattr(web, "lease_alive", lambda job_id: True)
    monkeypatch.setattr(web, "cloud_ready", lambda: (True, "ok"))
    monkeypatch.setattr(web, "get_setting", lambda key: {
        "CLOUD_INBOX": "inbox", "CLOUD_DEST": "dest"}.get(key))
    backend = SimpleNamespace(kind="clouddrive2")
    monkeypatch.setattr(web.storage, "get", lambda: backend)
    monkeypatch.setattr(web.cloudadd, "destinations", lambda get: ("inbox", "dest"))
    monkeypatch.setattr(web.cloudadd, "task_inbox", lambda inbox, key: f"{inbox}/{key}")

    submitted: list[str] = []
    waited: list[str] = []

    def fake_submit(backend, source, my_inbox):
        submitted.append(source)
        return {"before": {}, "inbox": my_inbox}

    monkeypatch.setattr(web.cloudadd, "submit", fake_submit)

    async def fake_wait(backend, my_inbox, before, source, **kw):
        waited.append(source)
        eff = wait_effect(source, len(waited)) if callable(wait_effect) else wait_effect
        if isinstance(eff, Exception):
            raise eff
        return [_WebLanding()]

    monkeypatch.setattr(web.cloudadd, "wait_landing", fake_wait)
    monkeypatch.setattr(web.cloudadd, "organize_landed", lambda *a, **k: ([{
        "folder": "DEMO-1", "path": "clouddrive2:dest/DEMO-1",
        "backend": "clouddrive2", "root": "dest", "rel": "dest/DEMO-1",
        "files": ["DEMO-1.mp4"], "files_detail": [{"name": "DEMO-1.mp4", "size": 1024}],
        "size": 1024, "inbox": "inbox/task"}], [], []))
    st.start("jw", "DEMO-1", _magnet("a" * 40))
    return st, submitted, waited


def test_web_violation_swaps_source_then_lands(tmp_path, monkeypatch):
    """网页任务被迅雷判违规资源拒绝时，自动换候选并记录新来源。"""
    def effect(source, n):
        if n == 1:
            return cloudingest.LandingTimeout(
                "迅雷侧拒绝了这次下载：违规资源，无法添加")
        return None

    st, submitted, waited = _install_web(monkeypatch, tmp_path, effect)

    async def fake_search(code, client=None, limit=30):
        return [
            {"magnet": _magnet("a" * 40), "has_subtitle": False, "is_hd": False,
             "seeders": 1, "size_bytes": 1},
            {"magnet": _magnet("b" * 40), "has_subtitle": False, "is_hd": False,
             "seeders": 1, "size_bytes": 1},
        ]
    monkeypatch.setattr(sources, "search", fake_search)

    out = web._cloud_run("jw", _magnet("a" * 40), "DEMO-1", "DEMO1")

    assert out["source"] == _magnet("b" * 40)
    assert submitted == [_magnet("a" * 40), _magnet("b" * 40)]
    assert waited == [_magnet("a" * 40), _magnet("b" * 40)]
    extra = st.get("jw")["extra"]
    assert extra["infohash"] == "b" * 40
    assert extra["tried"] == ["a" * 40, "b" * 40]
    assert any("换源" in e["detail"] for e in st.events("jw"))


def test_web_violation_stops_at_try_limit(tmp_path, monkeypatch):
    """连续被拒时最多尝试 MAX_TRIES 条不同磁力，不无限换源。"""
    def effect(source, n):
        return cloudingest.LandingTimeout(
            "迅雷侧拒绝了这次下载：违规资源，无法添加")

    st, submitted, waited = _install_web(monkeypatch, tmp_path, effect)

    async def fake_search(code, client=None, limit=30):
        return [
            {"magnet": _magnet(ch * 40), "has_subtitle": False, "is_hd": False,
             "seeders": 1, "size_bytes": 1}
            for ch in ("a", "b", "c", "d")
        ]
    monkeypatch.setattr(sources, "search", fake_search)

    with pytest.raises(RuntimeError) as caught:
        web._cloud_run("jw", _magnet("a" * 40), "DEMO-1", "DEMO1")

    assert "违规资源" in str(caught.value)
    assert len(submitted) == backlog.MAX_TRIES == 3
    assert len(waited) == 3


def test_reconcile_backlog_merges_job_tried_candidates(tmp_path, monkeypatch):
    """任务失败回滚待办时，把自动换源试过的候选一并记入 tried。"""
    st = store.Store(str(tmp_path / "jobs.db"))
    st.start("jw", "DEMO-1", _magnet("a" * 40), owner="web")
    st.update_cas("jw", "", stage="failed", error="迅雷侧拒绝：违规资源，无法添加",
                  extra={"tried": ["a" * 40, "b" * 40, "c" * 40]})
    todo = {"wishlist": {"DEMO-1": {
        "state": backlog.QUEUED, "tries": 0, "job_id": "jw", "date": "", "title": "",
        "tried": ["a" * 40]}}}
    monkeypatch.setattr(web, "_store", lambda: st)
    monkeypatch.setattr(web, "archived_codes", lambda: set())

    changed = web.reconcile_backlog(todo)

    item = todo["wishlist"]["DEMO-1"]
    assert item["state"] == backlog.PENDING
    assert item["tried"] == ["a" * 40, "b" * 40, "c" * 40]
    assert changed and changed[0]["code"] == "DEMO-1"


def test_web_finish_reports_organize_failure_reason():
    """整理全失败时网页端任务错误要报真实原因，不能只说「没有产出可归档的目录」。"""
    out = {"records": [], "source": _magnet("a" * 40),
           "failed": [{"source": "MIMK014C",
                       "error": "建目标目录失败：名字中含有敏感词"}]}
    with pytest.raises(RuntimeError) as caught:
        web._finish_cloud("jw", _magnet("a" * 40), out)
    assert "云盘整理失败" in str(caught.value)
    assert "名字中含有敏感词" in str(caught.value)
