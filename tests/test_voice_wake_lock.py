"""R19 回归：/voice 的屏幕常亮锁在停止与快速开关时正确释放"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HARNESS = r"""
const vm = require('vm');
const fs = require('fs');
const pageScript = fs.readFileSync(process.argv[2], 'utf8');

function makeElement() {
  return {
    textContent: '', innerHTML: '', className: '', handlers: {},
    addEventListener: function(type, fn) { this.handlers[type] = fn; }
  };
}
const elements = {
  'voice-toggle': makeElement(),
  'voice-status': makeElement(),
  'voice-move': makeElement()
};
const documentHandlers = {};
const document = {
  visibilityState: 'visible',
  hidden: false,
  getElementById: function(id) { return elements[id] || null; },
  addEventListener: function(type, fn) { documentHandlers[type] = fn; }
};
const locks = [];
const pending = [];
function makeLock(label) {
  const listeners = {};
  return {
    label: label,
    releaseCalls: 0,
    release: function() {
      this.releaseCalls += 1;
      if (listeners.release) listeners.release.forEach(function(fn) { fn(); });
    },
    addEventListener: function(type, fn) {
      if (!listeners[type]) listeners[type] = [];
      listeners[type].push(fn);
    }
  };
}
const navigator = {
  wakeLock: {
    request: function(type) {
      let resolve, reject;
      const promise = new Promise(function(res, rej) { resolve = res; reject = rej; });
      const rec = {type: type, resolve: resolve, reject: reject, promise: promise};
      pending.push(rec);
      return promise;
    }
  }
};
const synth = {
  getVoices: function() { return []; },
  addEventListener: function() {},
  cancel: function() {},
  speak: function() {}
};
function SpeechSynthesisUtterance(text) { this.text = text; }
const window = {speechSynthesis: synth, SpeechSynthesisUtterance: SpeechSynthesisUtterance};
const io = function() { return {on: function() {}}; };
const context = vm.createContext({
  window: window, document: document, navigator: navigator, io: io,
  console: console, Promise: Promise, setTimeout: setTimeout, clearTimeout: clearTimeout
});
vm.runInContext(pageScript, context);
const click = function() { elements['voice-toggle'].handlers.click(); };
const flush = async function() {
  for (let i = 0; i < 10; i += 1) await Promise.resolve();
};
const activeCount = function() {
  return locks.filter(function(lock) { return lock.releaseCalls === 0; }).length;
};

(async function() {
  const results = {};

  // 正常开启 → 授权成功 → 停止
  click();
  let rec = pending.shift();
  const lock1 = makeLock('normal');
  locks.push(lock1);
  rec.resolve(lock1);
  await flush();
  results.afterAcquire = lock1.releaseCalls;
  click();
  await flush();
  results.normalRelease = lock1.releaseCalls;

  // 重新开启：应当发起一次新申请并只有一个活动锁
  click();
  rec = pending.shift();
  const lock2 = makeLock('reopen');
  locks.push(lock2);
  rec.resolve(lock2);
  await flush();
  results.reopenActive = activeCount();
  click();
  await flush();
  results.reopenRelease = lock2.releaseCalls;

  // 申请完成前立即停止，再重新开启；旧申请迟到必须立即释放
  click();
  const recA = pending.shift();
  click();
  click();
  const recB = pending.shift();
  const lockA = makeLock('lateA');
  const lockB = makeLock('lateB');
  locks.push(lockA, lockB);
  recA.resolve(lockA);
  await flush();
  results.lateRelease = lockA.releaseCalls;
  results.lateActive = activeCount();
  recB.resolve(lockB);
  await flush();
  results.quickToggleActive = activeCount();

  // 已持锁时可见性变化不应重复申请
  const pendingBeforeVisibility = pending.length;
  documentHandlers.visibilitychange();
  await flush();
  results.visibilityExtra = pending.length - pendingBeforeVisibility;

  click();
  await flush();
  results.lockBRelease = lockB.releaseCalls;

  // 最终重新开启也只留下一个锁
  click();
  rec = pending.shift();
  const lockC = makeLock('final');
  locks.push(lockC);
  rec.resolve(lockC);
  await flush();
  results.finalActive = activeCount();
  documentHandlers.visibilitychange();
  await flush();
  results.finalPending = pending.length;
  click();
  await flush();
  results.finalRelease = lockC.releaseCalls;
  results.totalActive = activeCount();

  console.log(JSON.stringify(results));
})().catch(function(err) {
  console.error(err && err.stack ? err.stack : err);
  process.exit(1);
});
"""


def _voice_script():
    template = (Path(__file__).resolve().parent.parent / 'web' / 'templates'
                / 'voice.html').read_text(encoding='utf-8')
    scripts = re.findall(r'<script>(.*?)</script>', template, re.S)
    assert len(scripts) == 1
    return scripts[0]


def test_voice_wake_lock_releases_on_stop_and_late_acquisition(tmp_path):
    node = shutil.which('node')
    if not node:
        pytest.skip('node 不可用，跳过 Wake Lock 行为测试')

    script = tmp_path / 'voice_page.js'
    harness = tmp_path / 'wake_harness.js'
    script.write_text(_voice_script(), encoding='utf-8')
    harness.write_text(HARNESS, encoding='utf-8')

    proc = subprocess.run(
        [node, str(harness), str(script)],
        capture_output=True, text=True, encoding='utf-8', timeout=30)
    assert proc.returncode == 0, proc.stderr

    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result['afterAcquire'] == 0
    assert result['normalRelease'] == 1
    assert result['reopenActive'] == 1
    assert result['reopenRelease'] == 1
    assert result['lateRelease'] == 1
    assert result['lateActive'] == 1
    assert result['quickToggleActive'] == 1
    assert result['visibilityExtra'] == 0
    assert result['lockBRelease'] == 1
    assert result['finalActive'] == 1
    assert result['finalPending'] == 0
    assert result['finalRelease'] == 1
    assert result['totalActive'] == 0
