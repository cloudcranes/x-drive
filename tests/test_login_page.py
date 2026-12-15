"""登录页交互回归：401 后按钮必须恢复可点，连续失败三次才锁定。"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[1] / "app" / "login.html"

HARNESS = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert/strict");
const html = fs.readFileSync(process.argv[1], "utf8");
const src = html.match(/<script>([\s\S]*?)<\/script>/)[1];

class El {
  constructor(id) {
    this.id = id; this.value = ""; this.textContent = ""; this.disabled = false;
    this.style = {}; this.offsetWidth = 0; this.listeners = {};
    this.classList = { add(){}, remove(){}, contains(){ return false; } };
  }
  addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); }
  setAttribute() {}
  select() {}
  focus() {}
}

const els = new Map();
const get = id => { if (!els.has(id)) els.set(id, new El(id)); return els.get(id); };
const document = { getElementById: id => get(id) };
const replaced = [];
const location = { origin: "http://test", replace: u => replaced.push(u) };
const loginResponse = {
  ok: false, status: 401, body: { ok: false, error: "账号或密码不正确" }
};

async function fetch(url) {
  if (String(url).includes("/api/health")) {
    return { ok: true, status: 200, json: async () => ({ ok: true, tasks: 0, files: 0 }) };
  }
  return {
    ok: loginResponse.ok, status: loginResponse.status,
    json: async () => loginResponse.body
  };
}

const ctx = {
  document, location, fetch, console,
  setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
};
vm.createContext(ctx);
vm.runInContext(src, ctx);

const form = get("form"), u = get("u"), p = get("p");
const go = get("go"), goText = get("goText"), err = get("err");
u.value = "admin";
p.value = "wrong";
const submit = () => form.listeners.submit[0]({ preventDefault() {} });

(async () => {
  await submit();
  assert.equal(go.disabled, false, "一次 401 后按钮应恢复可点");
  assert.equal(goText.textContent, "进入控制台");
  assert.match(err.textContent, /账号或密码不正确/);

  await submit();
  assert.equal(go.disabled, false, "两次 401 后按钮仍应恢复");

  await submit();
  assert.equal(go.disabled, true, "连续三次失败后应锁定");
  assert.match(goText.textContent, /稍后再试/);
  assert.match(err.textContent, /失败次数过多/);
})().catch(e => { console.error(e); process.exitCode = 1; });
'''


def test_login_401_reenables_button_and_locks_after_three_failures():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for offline login page behavior test")
    proc = subprocess.run(
        [node, "-e", HARNESS, str(PAGE)],
        capture_output=True, text=True, timeout=20,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
