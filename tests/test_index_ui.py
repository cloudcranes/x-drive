"""新版看板交互回归：播放器进度/续播/快捷键/错误态与设置保存失败提示。

在 Node 里用最小 Vue/DOM 桩执行 app/templates/index.html 的真实脚本，
不连网络也不起浏览器。
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[1] / "app" / "templates" / "index.html"

HARNESS = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert/strict");
const html = fs.readFileSync(process.argv[1], "utf8");
const src = html.match(/<script>([\s\S]*?)<\/script>/)[1];

const mounted = [], docListeners = {}, winListeners = {};
const storage = new Map();
const localStorage = {
  getItem: k => storage.has(k) ? storage.get(k) : null,
  setItem: (k, v) => storage.set(k, String(v)),
  removeItem: k => storage.delete(k),
};
let timerSeq = 0;
const document = {
  visibilityState: "visible", activeElement: null, pictureInPictureEnabled: false,
  addEventListener: (t, fn) => { (docListeners[t] ??= []).push(fn); },
  removeEventListener: (t, fn) => {
    const l = docListeners[t] || []; const i = l.indexOf(fn); if (i >= 0) l.splice(i, 1);
  },
};
const window = {
  addEventListener: (t, fn) => { (winListeners[t] ??= []).push(fn); },
  removeEventListener() {}, scrollTo() {},
};
const location = { origin: "http://test", href: "http://test/", pathname: "/", hash: "",
  reload() { location.reloaded = true; } };
const history = { replaceState() {} };
const response = (data, status = 200) => ({
  ok: status >= 200 && status < 300, status, json: async () => data,
});
function baseResponse(url) {
  if (url.includes("/api/health")) return response({ ok: true, ui_build: 1 });
  if (url.includes("/api/tasks")) return response({ tasks: [], stats: {} });
  if (url.includes("/api/jobs")) return response({ jobs: [], summary: {} });
  if (url.includes("/api/subs")) return response({ subs: [], backlog: { items: [], groups: {}, counts: {} } });
  if (url.includes("/api/settings")) return response({ ok: true, items: {} });
  return response({ ok: true });
}
const requests = [];
let fetchImpl = async url => baseResponse(String(url));
function setFetch(handler) {
  fetchImpl = async (url, opts = {}) => {
    const u = String(url);
    requests.push({ url: u, opts });
    return handler ? handler(u, opts) : baseResponse(u);
  };
}
async function flush() {
  for (let i = 0; i < 8; i++) await Promise.resolve();
}
function watchBodies() {
  return requests.filter(r => r.url.includes("/api/watch") && r.opts.method === "POST")
    .map(r => JSON.parse(r.opts.body));
}
function mockVideo(duration = 100, currentTime = 0) {
  return {
    duration, currentTime, playbackRate: 1, volume: 1, muted: false, paused: true,
    play() { return Promise.resolve(); }, pause() {}, load() {}, removeAttribute() {},
    addEventListener() {}, removeEventListener() {},
  };
}
let captured = null;
const Vue = {
  ref: value => ({ value }),
  computed: fn => ({ get value() { return fn(); } }),
  watch() {},
  onMounted(fn) { mounted.push(fn); },
  onUnmounted() {},
  nextTick(fn) {
    if (typeof fn === "function") fn();
    return Promise.resolve();
  },
  createApp(config) { captured = config; return { mount() {} }; },
};
const ctx = {
  Vue, document, window, location, history, localStorage, console, assert,
  fetch: (...a) => fetchImpl(...a),
  setTimeout: () => ++timerSeq, clearTimeout: () => {},
  setInterval: () => ++timerSeq, clearInterval: () => {},
  confirm: () => true, prompt: () => null,
  btoa: s => String(s), atob: s => String(s),
};
vm.createContext(ctx);
vm.runInContext(src, ctx);
const app = captured.setup();
'''


def run_js(body: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for offline index UI behavior tests")
    script = HARNESS + "\n(async()=>{\n" + body + "\n})().catch(e=>{console.error(e);process.exitCode=1});"
    proc = subprocess.run(
        [node, "-e", script, str(PAGE)],
        capture_output=True, text=True, timeout=20,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_template_player_markup_handles_error_and_focus():
    html = PAGE.read_text(encoding="utf-8")
    assert '@error="onError"' in html, "video 需要绑定错误处理，否则流失败只会一直转圈"
    assert 'tabindex="-1"' in html, "播放器对话框要可聚焦，才能接住快捷键"
    assert 'role="alert"' in html


def test_progress_save_omits_done_and_preserves_manual_done():
    run_js(r'''
      setFetch((u, opts) => {
        if (u.includes("/api/watch") && opts.method === "POST") return response({ok: true, watch: {}});
        return baseResponse(u);
      });
      app.player.value = {code: "ABC-1", playing: true, controls: true, menu: "", info: false};
      app.video.value = mockVideo(100, 10);
      app.onPause();
      await flush();
      const bodies = watchBodies();
      assert.equal(bodies.length, 1);
      assert.deepEqual(bodies[0], {code: "ABC-1", pos: 10, dur: 100});
    ''')


def test_toggle_done_does_not_send_zero_progress():
    run_js(r'''
      setFetch((u, opts) => {
        if (u.includes("/api/watch") && opts.method === "POST") return response({ok: true, watch: {}});
        return baseResponse(u);
      });
      await app.toggleDone({code: "ABC-1"});
      await flush();
      let bodies = watchBodies();
      assert.deepEqual(bodies[0], {code: "ABC-1", done: true});
      await app.toggleDone({code: "ABC-1", watch: {done: true, pos: 30, dur: 100}});
      await flush();
      bodies = watchBodies();
      assert.deepEqual(bodies[1], {code: "ABC-1", done: false});
      assert.equal("pos" in bodies[1], false);
      assert.equal("dur" in bodies[1], false);
    ''')


def test_resume_near_end_starts_from_beginning():
    run_js(r'''
      app.player.value = {code: "ABC-1", dur: 0, pos: 0, resumeAt: 95, resume: "1:35", rate: 1};
      app.video.value = mockVideo(100, 0);
      app.onMeta();
      assert.equal(app.video.value.currentTime, 0, "接近结尾不该续播到 95 秒");
      assert.equal(app.player.value.resumeAt, 0);
      assert.equal(app.player.value.resume, "");

      app.player.value = {code: "ABC-1", dur: 0, pos: 0, resumeAt: 30, resume: "0:30", rate: 1};
      app.video.value = mockVideo(100, 0);
      app.onMeta();
      assert.equal(app.video.value.currentTime, 30, "正常进度应续播");
      assert.equal(app.player.value.resumeAt, 30);
    ''')


def test_play_focuses_dialog_and_shortcuts_respect_modifiers():
    run_js(r'''
      let focused = 0;
      app.playerRoot.value = {focus(opts) {
        focused++;
        assert.equal(opts && opts.preventScroll, true);
      }};
      setFetch((u) => {
        if (u.includes("/api/cloud/directlink")) {
          return response({ok: true, play: "http://127.0.0.1/a.mp4", playable: true, medias: []});
        }
        return baseResponse(u);
      });
      await app.play({code: "ABC-1", meta: {title: "T"}, watch: {pos: 95, dur: 100, done: false}});
      assert.equal(focused, 1, "打开播放器后焦点要移入对话框");
      assert.equal(app.player.value.resumeAt, 0, "接近结尾不设续播点");

      const v = mockVideo(100, 0);
      app.video.value = v;
      for (const fn of mounted) fn();
      await flush();
      const keydown = (docListeners.keydown || [])[0];
      assert.equal(typeof keydown, "function");
      let prevented = 0;
      const target = {tagName: "DIV", closest: () => null, isContentEditable: false};
      keydown({key: "ArrowRight", ctrlKey: false, metaKey: false, altKey: false,
        target, preventDefault() { prevented++; }});
      assert.equal(prevented, 1);
      assert.equal(v.currentTime, 10);
      keydown({key: "ArrowRight", ctrlKey: true, metaKey: false, altKey: false,
        target, preventDefault() { prevented++; }});
      assert.equal(v.currentTime, 10, "Ctrl 组合键不能触发快进");
      assert.equal(prevented, 1);
    ''')


def test_video_error_stops_spinner_and_shows_message():
    run_js(r'''
      app.player.value = {code: "ABC-1", loading: true, playing: true, controls: false, error: ""};
      app.video.value = {error: {code: 4}};
      app.onError();
      assert.equal(app.player.value.loading, false);
      assert.equal(app.player.value.playing, false);
      assert.equal(app.player.value.controls, true);
      assert.match(app.player.value.error, /格式不支持/);
    ''')


def test_settings_failure_details_are_visible():
    run_js(r'''
      async function saveWith(payload) {
        setFetch((u, opts) => {
          if (u.includes("/api/settings") && opts.method === "POST") return response(payload);
          return baseResponse(u);
        });
        app.draft.value = {A: "bad"};
        app.settingsBase.value = {A: "good"};
        await app.saveSettings();
        await flush();
      }
      await saveWith({ok: false, saved: [], failed: {A: "类型不匹配"}});
      assert.equal(app.saveOk.value, false);
      assert.match(app.saveMsg.value, /保存失败/);
      assert.match(app.saveMsg.value, /A/);
      assert.match(app.saveMsg.value, /类型不匹配/);

      await saveWith({ok: false, saved: [], failed: {"*": "db locked"},
        error: "批量写设置失败：db locked"});
      assert.equal(app.saveOk.value, false);
      assert.match(app.saveMsg.value, /db locked/);

      await saveWith({ok: false, saved: ["A"], failed: {B: "类型不匹配"}});
      assert.equal(app.saveOk.value, true);
      assert.match(app.saveMsg.value, /已保存 1 项/);
      assert.match(app.saveMsg.value, /B（类型不匹配）/);
    ''')


def test_settings_success_message_still_works():
    run_js(r'''
      setFetch((u, opts) => {
        if (u.includes("/api/settings") && opts.method === "POST") {
          return response({ok: true, saved: ["A"], failed: {}});
        }
        return baseResponse(u);
      });
      app.draft.value = {A: "new"};
      app.settingsBase.value = {A: "old"};
      await app.saveSettings();
      await flush();
      assert.equal(app.saveOk.value, true);
      assert.match(app.saveMsg.value, /已保存 1 项/);
    ''')


def test_watch_toggles_update_locally_without_full_reload():
    run_js(r'''
      const srv = {pos: 10, dur: 100, pct: 10, done: false, fav: false};
      setFetch((u, opts) => {
        if (u.includes("/api/watch") && opts.method === "POST") {
          const b = JSON.parse(opts.body);
          if (b.fav !== undefined) srv.fav = b.fav;
          if (b.done !== undefined) srv.done = b.done;
          return response({ok: true, code: b.code, watch: Object.assign({}, srv)});
        }
        return baseResponse(u);
      });
      const task = {code: "ABC-1", watch: Object.assign({}, srv)};
      const other = {code: "XYZ-2", watch: {fav: false, done: false}};
      app.tasks.value = [task, other];
      app.detail.value = task;
      const before = requests.length;

      await app.toggleFav(task);
      await flush();
      let made = requests.slice(before).map(r => r.url);
      assert.equal(made.some(u => u.includes("/api/tasks")), false, "收藏不该整页重拉 /api/tasks");
      assert.equal(app.tasks.value[0].watch.fav, true);
      assert.equal(app.detail.value.watch.fav, true);

      const before2 = requests.length;
      await app.toggleDone(app.detail.value);
      await flush();
      made = requests.slice(before2).map(r => r.url);
      assert.equal(made.some(u => u.includes("/api/tasks")), false, "已看切换不该整页重拉");
      assert.equal(app.tasks.value[0].watch.done, true);
      assert.equal(app.detail.value.watch.done, true);
      assert.equal(app.tasks.value[1].watch.done, false, "别的条目不受影响");
    ''')
