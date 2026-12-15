"""可热更新参数（settings）：读取优先级、类型转换、缓存、写库、快照来源标注。

对应「设置界面」的核心机制：运行时参数从模块常量迁到 state 表的
settings 键，get_setting / Settings.get 统一访问，网页保存后立即生效。
全部离线：store 用 tmp_path，环境变量用 monkeypatch，不碰真实 /data。
"""
from __future__ import annotations

import pytest

from app import settings as settings_mod
from app import store


def _store(tmp_path):
    return store.Store(str(tmp_path / "jobs.db"))


def _s(tmp_path):
    return settings_mod.Settings(_store(tmp_path))


# ─────────────────────────────────────────── 读取优先级

def test_default_when_nothing_set(tmp_path, monkeypatch):
    monkeypatch.delenv("CLOUD_LAND_TIMEOUT", raising=False)
    s = _s(tmp_path)
    assert s.get("CLOUD_LAND_TIMEOUT") == 7200       # 默认 2 小时
    assert s.get("SCRAPE") is True                 # 默认 True


def test_env_overrides_default(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_LAND_TIMEOUT", "3")
    s = _s(tmp_path)
    assert s.get("CLOUD_LAND_TIMEOUT") == 3


def test_state_overrides_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_LAND_TIMEOUT", "3")
    _store(tmp_path).state_put({"settings": {"CLOUD_LAND_TIMEOUT": 9}})
    s = _s(tmp_path)
    assert s.get("CLOUD_LAND_TIMEOUT") == 9           # state 表 > env


# ─────────────────────────────────────────── 类型转换

def test_bool_coercion(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRAPE", "0")
    assert _s(tmp_path).get("SCRAPE") is False
    monkeypatch.setenv("SCRAPE", "false")
    assert _s(tmp_path).get("SCRAPE") is False
    monkeypatch.setenv("SCRAPE", "1")
    assert _s(tmp_path).get("SCRAPE") is True


def test_int_float_coercion(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_POLL", "2.5")
    monkeypatch.setenv("CLOUD_LAND_STABLE", "7")
    s = _s(tmp_path)
    assert s.get("CLOUD_POLL") == 2.5 and isinstance(s.get("CLOUD_POLL"), float)
    assert s.get("CLOUD_LAND_STABLE") == 7 and isinstance(s.get("CLOUD_LAND_STABLE"), int)


# ─────────────────────────────────────────── 写

def test_set_writes_and_invalidates_cache(tmp_path):
    s = _s(tmp_path)
    assert s.get("CLOUD_POLL") == 10.0                # 默认 10 秒，进缓存
    assert s.set("CLOUD_POLL", 5) is True
    assert s.get("CLOUD_POLL") == 5                   # 缓存失效，读到新值
    # 落库：另一个 Settings 实例（模拟 bot 进程）也读到
    assert _s(tmp_path).get("CLOUD_POLL") == 5


def test_set_rejects_bad_type(tmp_path):
    s = _s(tmp_path)
    assert s.set("CLOUD_POLL", "not-a-number") is False   # 转换失败
    assert s.get("CLOUD_POLL") == 10.0


def test_set_rejects_unknown_key(tmp_path):
    s = _s(tmp_path)
    assert s.set("NO_SUCH_KEY", 1) is False


def test_set_many_reports_failures(tmp_path):
    s = _s(tmp_path)
    out = s.set_many({"CLOUD_POLL": 5, "SCRAPE": False, "BAD_KEY": 1, "CLOUD_LAND_TIMEOUT": "x"})
    assert out["ok"] is False                       # 有失败项
    assert set(out["saved"]) == {"CLOUD_POLL", "SCRAPE"}
    assert set(out["failed"]) == {"BAD_KEY", "CLOUD_LAND_TIMEOUT"}


def test_set_many_atomic_does_not_write_on_any_failure(tmp_path):
    s = _s(tmp_path)
    before = s.get("CLOUD_POLL")
    out = s.set_many({"CLOUD_POLL": 5, "BAD_KEY": 1}, atomic=True)
    assert out["ok"] is False
    assert out["saved"] == []
    assert s.get("CLOUD_POLL") == before


# ─────────────────────────────────────────── 快照与来源标注

def test_snapshot_marks_source(tmp_path, monkeypatch):
    monkeypatch.delenv("CLOUD_LAND_TIMEOUT", raising=False)
    monkeypatch.setenv("CLOUD_POLL", "7")
    _store(tmp_path).state_put({"settings": {"SCRAPE": False}})
    s = _s(tmp_path)
    snap = s.snapshot()
    assert snap["CLOUD_LAND_TIMEOUT"]["source"] == "default"
    assert snap["CLOUD_POLL"]["source"] == "env"
    assert snap["SCRAPE"]["source"] == "settings"
    assert snap["SCRAPE"]["value"] is False


def test_snapshot_covers_every_spec(tmp_path):
    """设置面板列表 = SETTINGS_SPEC 全量（别写死条数，加配置项不用再改测试）。"""
    s = _s(tmp_path)
    snap = s.snapshot()
    assert len(snap) == len(settings_mod.SETTINGS_SPEC)
    for key, spec in settings_mod.SETTINGS_SPEC.items():
        assert key in snap, f"缺 {key}"
        assert snap[key]["group"] == spec["group"]
        assert snap[key]["label"]


def test_secret_settings_are_not_echoed(tmp_path, monkeypatch):
    """METATUBE_TOKEN 这类密钥只回「已设置」，快照里绝不能带明文。"""
    monkeypatch.setenv("METATUBE_TOKEN", "SECRET-MT")
    s = _s(tmp_path)
    snap = s.snapshot()
    assert snap["METATUBE_TOKEN"]["secret"] is True
    assert snap["METATUBE_TOKEN"]["value"] == ""
    assert snap["METATUBE_TOKEN"]["configured"] is True
    assert "SECRET-MT" not in repr(snap)


def test_secret_set_from_web_wins_over_env(tmp_path, monkeypatch):
    """网页写入的 token 优先级高于环境变量（state > env）。"""
    monkeypatch.setenv("METATUBE_TOKEN", "FROM-ENV")
    s = _s(tmp_path)
    assert s.set("METATUBE_TOKEN", "FROM-WEB") is True
    assert s.explicit("METATUBE_TOKEN") == (True, "FROM-WEB")
    assert s.snapshot()["METATUBE_TOKEN"]["configured"] is True


def test_explicit_reports_unset_keys(tmp_path, monkeypatch):
    """没配过的键要能分辨出来，模块常量才有机会兜底。"""
    monkeypatch.delenv("METATUBE_URL", raising=False)
    s = _s(tmp_path)
    assert s.explicit("METATUBE_URL") == (False, None)
    monkeypatch.setenv("METATUBE_URL", "http://mt:8090")
    assert s.explicit("METATUBE_URL") == (True, "http://mt:8090")


# ─────────────────────────────────────────── TTL 缓存

def test_cache_serves_within_ttl(tmp_path, monkeypatch):
    """TTL 内不重复打库：改环境变量后（未过期缓存）旧值仍短暂可见。

    这是刻意的：bot 进程靠 TTL 到期读到新值，所以这里验证「不主动失效」，
    而不是验证「立刻生效」。web 进程 set 时会主动失效（test_set 已覆盖）。
    """
    monkeypatch.setenv("CLOUD_POLL", "2")
    s = _s(tmp_path)
    assert s.get("CLOUD_POLL") == 2                   # 首次读，进缓存
    monkeypatch.setenv("CLOUD_POLL", "99")            # 改 env（模拟别的进程改了）
    # TTL 内仍读到旧值（缓存未过期）
    assert s.get("CLOUD_POLL") == 2
    monkeypatch.setenv("CLOUD_POLL", "99")
    # 直接把缓存项标成过期，验证过期后会重新读
    with s._lock:
        s._cache["CLOUD_POLL"] = (s._cache["CLOUD_POLL"][0], 0)   # fetched_at 归零 = 过期
    assert s.get("CLOUD_POLL") == 99


def test_ttl_expiry_rereads(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_POLL", "2")
    s = _s(tmp_path)
    assert s.get("CLOUD_POLL") == 2
    monkeypatch.setenv("CLOUD_POLL", "99")
    # 直接把缓存项标成过期，验证过期后会重新读
    with s._lock:
        s._cache["CLOUD_POLL"] = (s._cache["CLOUD_POLL"][0], 0)   # fetched_at 归零 = 过期
    assert s.get("CLOUD_POLL") == 99


# ─────────────────────────────────────────── web.py 接线

def test_web_get_setting_wiring(tmp_path, monkeypatch):
    from app import web
    monkeypatch.setattr(web, "STORE", _store(tmp_path))
    web._settings = None
    monkeypatch.delenv("CLOUD_POLL", raising=False)
    assert web.get_setting("CLOUD_POLL") == 10.0


def test_web_set_settings_wiring(tmp_path, monkeypatch):
    from app import web
    monkeypatch.setattr(web, "STORE", _store(tmp_path))
    web._settings = None
    out = web.set_settings({"CLOUD_POLL": 5})
    assert out["ok"] is True
    assert web.get_setting("CLOUD_POLL") == 5


# ─────────────────────────────────────────── 存储后端（新增分组）

def test_storage_group_present(tmp_path, monkeypatch):
    for key in ("CD2_URL", "CD2_PASSWORD", "CD2_LINK_MODE"):
        assert key in settings_mod.SETTINGS_SPEC, f"{key} 没进设置表"
        assert settings_mod.SETTINGS_SPEC[key]["group"] == "存储"
    snap = _s(tmp_path).snapshot()
    assert snap["CD2_LINK_MODE"]["choices"] == ["none", "static", "download-url", "template"]
    # 单后端页：STORAGE_BACKEND 已作为死配置删除，不该再出现在设置表里
    assert "STORAGE_BACKEND" not in settings_mod.SETTINGS_SPEC
    assert "SUBS_EXTRA_CANDIDATES" not in settings_mod.SETTINGS_SPEC


def test_storage_secrets_are_never_echoed(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENLIST_PASSWORD", "s3cret")
    monkeypatch.setenv("CD2_PASSWORD", "hunter2")
    snap = _s(tmp_path).snapshot()
    assert not any(key.startswith("OPENLIST_") for key in snap)
    for key in ("CD2_PASSWORD",):
        assert snap[key]["value"] == "", "密码不能出现在快照里"
        assert snap[key]["configured"] is True
    assert "s3cret" not in str(snap) and "hunter2" not in str(snap)


def test_settings_roundtrip(tmp_path, monkeypatch):
    inst = _s(tmp_path)
    assert inst.set("CD2_LINK_MODE", "static") is True
    assert inst.get("CD2_LINK_MODE") == "static"
    assert inst.explicit("CD2_LINK_MODE") == (True, "static")
    # 非法类型不该被写进去
    assert inst.set("CD2_CHUNK_MB", "太宽") is False


def test_storage_specs_declare_owning_backend():
    """每项存储参数标了它属于哪个后端：界面据此裁剪，别让两套参数混在一起。"""
    spec = settings_mod.SETTINGS_SPEC
    assert "only" not in spec["STORAGE_ROOT"]
    assert not any(key.startswith("OPENLIST_") for key in spec)
    for key in ("CD2_URL", "CD2_PASSWORD", "CD2_LINK_MODE", "SHARE_LINK_TEMPLATE"):
        assert spec[key]["only"] == "clouddrive2"
    # 快照要透传，前端才拿得到
    snap = _s(__import__("pathlib").Path("/tmp/xd-scope-test")).snapshot()
    assert snap["CD2_URL"]["only"] == "clouddrive2"


def test_every_setting_has_tier():
    """每个设置项都带 tier（key/advanced/auto）：前端据此分首屏/折叠，缺了就退化成 auto。"""
    tiers = {spec.get("tier") for spec in settings_mod.SETTINGS_SPEC.values()}
    assert tiers <= {"key", "advanced", "auto"}, f"非法 tier：{tiers}"
    assert tiers == {"key", "advanced", "auto"}, "三档都要有实际项"
    snap = _s(__import__("pathlib").Path("/tmp/xd-tier-test")).snapshot()
    assert all("tier" in it for it in snap.values()), "快照要把 tier 透传给前端"
    assert snap["CD2_URL"]["tier"] == "key"
    assert snap["CD2_TLS"]["tier"] == "advanced"
    assert snap["CLOUD_POLL"]["tier"] == "auto"


def test_web_set_settings_exception_includes_error(tmp_path, monkeypatch):
    """保存设置抛异常时要把原因带回去，不能只留 failed:* 让前端显示通用失败。"""
    from app import web
    monkeypatch.setattr(web, "STORE", _store(tmp_path))
    monkeypatch.setattr(web, "_settings", None)

    def boom(self, *a, **k):
        raise RuntimeError("db locked")

    monkeypatch.setattr(settings_mod.Settings, "set_many", boom)
    out = web.set_settings({"CLOUD_POLL": 5})
    assert out["ok"] is False
    assert "db locked" in out["error"]
    assert out["failed"]


# ─────────────────────────────────────────── P2：缓存不能被绕过

def test_main_config_reuses_settings_cache(tmp_path, monkeypatch):
    """bot 侧 Config 不能每次访问都新建 Settings 实例，否则 TTL 缓存形同虚设。"""
    from app import main
    monkeypatch.setattr(main, "_STORE", None)
    monkeypatch.setattr(main, "_BOT_SETTINGS", None)
    monkeypatch.delenv("CLOUD_POLL", raising=False)
    cfg = main.Config(
        token="x", allowed={1}, max_mb=10, concurrency=1,
        state_path=str(tmp_path / "state.json"), tmp_root=str(tmp_path / "dl"),
        pending_dir=str(tmp_path / "pending"), metrics_path=str(tmp_path / "metrics.json"),
        state_dir=str(tmp_path / "work"), jobs_db=str(tmp_path / "jobs.db"),
    )
    try:
        first = cfg._settings()
        assert cfg._settings() is first, "同一任务库应复用同一个 Settings 实例"
        assert settings_mod.bound() is first, "热更新桥应绑到该单例"
        main.task_store(cfg).state_put({"settings": {"CLOUD_POLL": 5}})
        assert cfg.get("CLOUD_POLL") == 5
        # 另一连接改库（模拟别的进程），TTL 内仍走缓存
        _store(tmp_path).state_put({"settings": {"CLOUD_POLL": 9}})
        assert cfg.get("CLOUD_POLL") == 5
    finally:
        settings_mod.bind(None)
        monkeypatch.setattr(main, "_STORE", None)
        monkeypatch.setattr(main, "_BOT_SETTINGS", None)


def test_explicit_uses_cached_state_within_ttl(tmp_path, monkeypatch):
    """explicit() 也走 state 缓存：不在热路径上每次同步查 SQLite；set 后立即失效。"""
    st = _store(tmp_path)
    calls = []
    real_get = st.state_get

    def counting(key):
        calls.append(key)
        return real_get(key)

    st.state_get = counting
    monkeypatch.delenv("METATUBE_URL", raising=False)
    s = settings_mod.Settings(st)
    assert s.explicit("METATUBE_URL") == (False, None)
    assert s.explicit("METATUBE_URL") == (False, None)
    assert s.get("METATUBE_URL") == ""
    assert len(calls) == 1, "explicit/读取应共用 state 缓存，不重复打库"
    assert s.set("METATUBE_URL", "http://mt:8090") is True
    assert s.explicit("METATUBE_URL") == (True, "http://mt:8090")
    assert len(calls) == 2, "set 后必须失效缓存，立刻读到新值"
