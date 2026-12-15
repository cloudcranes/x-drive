"""运行日志读取：网页只拿尾部，异常栈要完整，过滤不能把上下文切断。"""
import logging

from app import logbuf


def _write(tmp_path, text):
    path = tmp_path / "x-drive.log"
    path.write_text(text, encoding="utf-8")
    return path


def test_tail_keeps_traceback_with_its_record(tmp_path, monkeypatch):
    path = _write(tmp_path, (
        "2026-10-31 04:00:00,000 INFO x-drive.web 启动\n"
        "2026-10-31 04:00:01,000 ERROR x-drive.job 云添加失败\n"
        "Traceback (most recent call last):\n"
        '  File "x.py", line 1, in <module>\n'
        "RuntimeError: boom\n"
        "2026-10-31 04:00:02,000 INFO x-drive.web 收尾\n"
    ))
    monkeypatch.setattr(logbuf, "LOG_PATH", str(path))
    out = logbuf.tail(limit=10)
    assert out["ok"] is True and out["size"] == path.stat().st_size
    assert [i["level"] for i in out["items"]] == ["INFO", "ERROR", "INFO"]
    assert "RuntimeError: boom" in out["items"][1]["text"]
    assert out["items"][1]["name"] == "x-drive.job"


def test_tail_filters_level_and_query(tmp_path, monkeypatch):
    path = _write(tmp_path, (
        "2026-10-31 04:00:00,000 INFO x-drive.web 下载开始\n"
        "2026-10-31 04:00:01,000 WARNING x-drive.web 磁盘紧张\n"
        "2026-10-31 04:00:02,000 ERROR x-drive.job 下载失败\n"
    ))
    monkeypatch.setattr(logbuf, "LOG_PATH", str(path))
    errors = logbuf.tail(limit=10, level="ERROR")["items"]
    assert [i["text"] for i in errors] == ["下载失败"]
    hits = logbuf.tail(limit=10, q="下载")["items"]
    assert len(hits) == 2


def test_tail_missing_file_is_empty_not_error(tmp_path, monkeypatch):
    monkeypatch.setattr(logbuf, "LOG_PATH", str(tmp_path / "nope.log"))
    out = logbuf.tail()
    assert out == {"ok": True, "items": [], "size": 0, "path": str(tmp_path / "nope.log")}


def test_install_adds_one_file_handler(tmp_path, monkeypatch):
    monkeypatch.setattr(logbuf, "_installed", False)
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        first = logbuf.install(str(tmp_path / "a.log"))
        second = logbuf.install(str(tmp_path / "b.log"))
        assert first == second
        added = [h for h in root.handlers if isinstance(h, logging.FileHandler)
                 and h not in before]
        assert len(added) == 1
        assert added[0].baseFilename.endswith("a.log")
    finally:
        for handler in [h for h in root.handlers if h not in before]:
            root.removeHandler(handler)
            handler.close()
        logbuf._installed = False


def test_install_creates_parent_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(logbuf, "_installed", False)
    root = logging.getLogger()
    before = list(root.handlers)
    target = tmp_path / "deep" / "dir" / "x.log"
    try:
        logbuf.install(str(target))
        assert target.parent.is_dir()
    finally:
        for handler in [h for h in root.handlers if h not in before]:
            root.removeHandler(handler)
            handler.close()
        logbuf._installed = False


def test_tail_prefers_installed_path_over_log_path(tmp_path, monkeypatch):
    """install(path) 之后 tail 要读安装路径，而不是 env 的 LOG_PATH。"""
    installed = _write(tmp_path, "2026-10-31 04:00:00,000 INFO x-drive.web 安装路径\n")
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    other = _write(other_dir, "2026-10-31 04:00:00,000 INFO x-drive.web 别处\n")
    monkeypatch.setattr(logbuf, "_installed", False)
    monkeypatch.setattr(logbuf, "_path", "")
    monkeypatch.setattr(logbuf, "LOG_PATH", str(other))
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        logbuf.install(str(installed))
        out = logbuf.tail(limit=10)
        assert out["path"] == str(installed)
        assert out["items"][-1]["text"] == "安装路径"
    finally:
        for handler in [h for h in root.handlers if h not in before]:
            root.removeHandler(handler)
            handler.close()
        logbuf._installed = False
        logbuf._path = ""


def test_tail_reads_adaptively_small_window(tmp_path, monkeypatch):
    """limit 小时只读小窗口，不必每次吞 512KB；不够时再翻倍。"""
    path = tmp_path / "x.log"
    old = "2026-10-31 04:00:00,000 INFO x-drive.web 旧日志行\n" * 20000
    path.write_text(old + "2026-10-31 04:00:02,000 INFO x-drive.web 最新\n",
                    encoding="utf-8")
    monkeypatch.setattr(logbuf, "LOG_PATH", str(path))

    reads = []
    real = logbuf._read_tail

    def spy(p, size, budget):
        start, raw = real(p, size, budget)
        reads.append(len(raw))
        return start, raw

    monkeypatch.setattr(logbuf, "_read_tail", spy)
    out = logbuf.tail(limit=5)
    assert out["items"][-1]["text"] == "最新"
    assert sum(reads) < logbuf.TAIL_BYTES, "小 limit 不该总是读满 512KB"


def test_tail_filter_doubles_window_until_match(tmp_path, monkeypatch):
    """过滤命中点较远时会自动扩大窗口，不因小窗口漏掉旧记录。"""
    path = tmp_path / "x.log"
    pad = "2026-10-31 04:00:00,000 INFO x-drive.web 填充行\n" * 2000   # ~90KB
    path.write_text(
        "2026-10-31 03:59:59,000 ERROR x-drive.job 远处的错误\n"
        + pad + pad + "2026-10-31 04:00:02,000 INFO x-drive.web 收尾\n",
        encoding="utf-8")
    monkeypatch.setattr(logbuf, "LOG_PATH", str(path))
    out = logbuf.tail(limit=1, level="ERROR")
    assert [i["text"] for i in out["items"]] == ["远处的错误"]
