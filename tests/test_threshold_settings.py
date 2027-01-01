"""R12 回归：设置页画面变化阈值按输入源保存并实际生效"""
import json
import re

import numpy as np

import web.app as webapp
from src.config import (default_config, frame_diff_threshold_for, load_config)
from src.frame_diff import frame_signature, is_frame_changed


def _custom_thresholds():
    return {'file': 3.0, 'emulator': 4.5, 'screen': 9.0, 'stream': 20.0}


def _logged_in_client(tmp_path, overrides=None):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    config = {
        'engine_path': 'x',
        'source_type': 'screen',
        'source_value': '',
        'analysis_interval': 1,
        'think_time': 100,
        'frame_diff_thresholds': _custom_thresholds(),
    }
    config.update(overrides or {})
    webapp.init_app(config, config_file_path=str(tmp_path / 'config.json'))
    webapp.metrics.reset()
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    return client, tmp_path / 'config.json'


def _saved(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _settings_js(html):
    """取出设置页内嵌的阈值映射与输入框当前值"""
    map_match = re.search(
        r'const FRAME_DIFF_THRESHOLDS = (\{.*?\});', html, re.S)
    input_match = re.search(
        r'id="frame-diff-threshold"[^>]*?value="([^"]*)"', html, re.S)
    assert map_match is not None and input_match is not None
    return json.loads(map_match.group(1)), float(input_match.group(1))


def test_load_config_migrates_legacy_single_threshold(tmp_path):
    """旧配置只有单值：迁移为当前输入源阈值，其他场景保留默认"""
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({
        'source_type': 'screen',
        'frame_diff_threshold': 0,
    }), encoding='utf-8')

    config = load_config(str(path))

    defaults = default_config()['frame_diff_thresholds']
    assert config['frame_diff_thresholds']['screen'] == 0.0
    assert config['frame_diff_thresholds']['stream'] == defaults['stream']
    assert config['frame_diff_thresholds']['emulator'] == defaults['emulator']
    assert config['frame_diff_thresholds']['file'] == defaults['file']
    assert frame_diff_threshold_for(config) == 0.0


def test_load_config_prefers_explicit_thresholds_over_legacy(tmp_path):
    """同时存在新阈值字典时，以字典为准，不被旧单值覆盖"""
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({
        'source_type': 'screen',
        'frame_diff_threshold': 3,
        'frame_diff_thresholds': {'screen': 7.0},
    }), encoding='utf-8')

    config = load_config(str(path))

    assert config['frame_diff_thresholds']['screen'] == 7.0
    assert frame_diff_threshold_for(config) == 7.0


def test_legacy_post_sets_current_source_and_preserves_others(tmp_path):
    """旧接口单值只改当前输入源；写回文件、运行配置与诊断阈值一致"""
    client, path = _logged_in_client(tmp_path)

    response = client.post('/api/config', json={
        'source_type': 'screen',
        'frame_diff_threshold': 0,
    })

    assert response.status_code == 200
    expected = _custom_thresholds()
    expected['screen'] = 0.0
    assert _saved(path)['frame_diff_thresholds'] == expected
    assert webapp.analysis_config['frame_diff_thresholds'] == expected
    assert frame_diff_threshold_for(webapp.analysis_config) == 0.0

    diagnostics = client.get('/api/diagnostics')
    assert diagnostics.status_code == 200
    assert diagnostics.get_json()['frame_diff']['threshold'] == 0.0


def test_thresholds_payload_merges_per_source(tmp_path):
    """只提交一个场景的阈值时保留其他场景，不会被默认值覆盖"""
    client, path = _logged_in_client(tmp_path)
    client.post('/api/config', json={'frame_diff_thresholds': {'screen': 0}})
    client.post('/api/config', json={'frame_diff_thresholds': {'stream': 20}})

    expected = _custom_thresholds()
    expected['screen'] = 0.0
    expected['stream'] = 20.0
    assert _saved(path)['frame_diff_thresholds'] == expected
    assert webapp.analysis_config['frame_diff_thresholds'] == expected


def test_settings_save_and_reload_uses_source_threshold(tmp_path):
    """设置页保存当前输入源的阈值后，重载页面、诊断和实际帧差判断都生效"""
    client, path = _logged_in_client(tmp_path)

    # 首次打开设置页：显示 screen 的 9.0，阈值映射包含其他输入源
    page = client.get('/settings')
    assert page.status_code == 200
    thresholds, shown = _settings_js(page.get_data(as_text=True))
    assert thresholds == _custom_thresholds()
    assert shown == 9.0

    # 模拟页面 saveSettings：只改当前输入源，提交完整阈值映射
    thresholds['screen'] = 0.0
    response = client.post('/api/config', json={
        'source_type': 'screen',
        'source_value': '',
        'frame_diff_thresholds': thresholds,
    })
    assert response.status_code == 200
    assert _saved(path)['frame_diff_thresholds']['screen'] == 0.0

    # 重新打开设置页：当前输入框与 JS 阈值映射都是 0
    page = client.get('/settings')
    html = page.get_data(as_text=True)
    reloaded, shown = _settings_js(html)
    assert shown == 0.0
    assert reloaded['screen'] == 0.0
    assert reloaded['stream'] == 20.0
    assert reloaded['emulator'] == 4.5
    assert 'frame_diff_thresholds: thresholds' in html

    # 诊断显示生效阈值 0；0 表示不跳过，连完全相同的画面也放行
    data = client.get('/api/diagnostics').get_json()
    threshold = data['frame_diff']['threshold']
    assert threshold == 0.0
    frame = np.zeros((64, 64, 3), dtype=np.uint8)
    signature = frame_signature(frame)
    changed, score = is_frame_changed(signature, signature, threshold)
    assert score == 0.0
    assert changed is True
