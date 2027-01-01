"""设置页按输入源记住信号源值（source_values）的回归测试"""
import argparse
import html as html_lib
import json
import re

import web.app as webapp
from src.config import (default_config, load_config, merge_cli_args,
                        normalize_config)

DEFAULT_STREAM = 'rtmp://127.0.0.1:1935/live/xiangqi'


def _custom_values():
    return {
        'file': '',
        'stream': 'rtmp://saved/live',
        'emulator': 'LDPlayer',
        'screen': '10,20,300,200',
    }


def _logged_in_client(tmp_path):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x',
        'source_type': 'stream',
        'source_value': 'rtmp://saved/live',
        'source_values': _custom_values(),
        'analysis_interval': 1,
        'think_time': 100,
    }, config_file_path=str(tmp_path / 'config.json'))
    webapp.metrics.reset()
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    return client, tmp_path / 'config.json'


def _input_value(page, input_id):
    match = re.search(
        r'<input[^>]*id="' + re.escape(input_id) + r'"[^>]*>', page, re.S)
    assert match is not None
    value = re.search(r'value="([^"]*)"', match.group(0), re.S)
    assert value is not None
    return html_lib.unescape(value.group(1))


def _script_source_values(page):
    match = re.search(r'const SOURCE_VALUES = (\{.*?\});', page, re.S)
    assert match is not None
    return json.loads(match.group(1))


def test_default_source_values_use_type_defaults():
    """没有历史记录时各输入源采用自己的默认值"""
    config = default_config()
    assert config['source_values'] == {
        'file': '',
        'stream': DEFAULT_STREAM,
        'emulator': 'MuMu',
        'screen': '',
    }

    emulator = normalize_config({'source_type': 'emulator'})
    assert emulator['source_value'] == 'MuMu'
    stream = normalize_config({'source_type': 'stream'})
    assert stream['source_value'] == DEFAULT_STREAM


def test_load_config_migrates_legacy_single_source_value(tmp_path):
    """旧配置只有 source_value：迁移到当前输入源，其他来源为默认值"""
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({
        'source_type': 'stream',
        'source_value': 'rtmp://legacy/live',
    }), encoding='utf-8')

    config = load_config(str(path))

    assert config['source_value'] == 'rtmp://legacy/live'
    assert config['source_values']['stream'] == 'rtmp://legacy/live'
    assert config['source_values']['emulator'] == 'MuMu'
    assert config['source_values']['screen'] == ''
    assert config['source_values']['file'] == ''

    # 旧配置里没有填流地址（视为没有历史记录）→ 使用流地址默认值
    path.write_text(json.dumps({
        'source_type': 'stream',
        'source_value': '',
    }), encoding='utf-8')
    loaded = load_config(str(path))
    assert loaded['source_value'] == DEFAULT_STREAM
    assert loaded['source_values']['stream'] == DEFAULT_STREAM


def test_api_source_type_switch_uses_remembered_values(tmp_path):
    """只切换 source_type 时，运行时 source_value 自动取该来源记住的值"""
    client, path = _logged_in_client(tmp_path)

    response = client.post('/api/config', json={'source_type': 'emulator'})
    assert response.status_code == 200
    assert webapp.analysis_config['source_value'] == 'LDPlayer'
    saved = json.loads(path.read_text(encoding='utf-8'))
    assert saved['source_type'] == 'emulator'
    assert saved['source_value'] == 'LDPlayer'
    assert saved['source_values'] == _custom_values()

    client.post('/api/config', json={'source_type': 'stream'})
    assert webapp.analysis_config['source_value'] == 'rtmp://saved/live'

    client.post('/api/config', json={'source_type': 'screen'})
    assert webapp.analysis_config['source_value'] == '10,20,300,200'
    assert webapp.analysis_config['source_values'] == _custom_values()


def test_settings_page_renders_each_source_from_memory(tmp_path):
    """设置页每个输入框只显示自己输入源的值，不再共用当前 source_value"""
    client, _ = _logged_in_client(tmp_path)
    page = client.get('/settings')
    assert page.status_code == 200
    text = page.get_data(as_text=True)

    assert _input_value(text, 'stream-url') == 'rtmp://saved/live'
    assert _input_value(text, 'emulator-name') == 'LDPlayer'
    assert _input_value(text, 'screen-region') == '10,20,300,200'
    assert _script_source_values(text) == _custom_values()
    assert 'source_values: sourceValues' in text


def test_settings_save_roundtrip_and_switch(tmp_path):
    """保存设置后各输入源的值都被记住，重载与切换时读取各自的值"""
    client, path = _logged_in_client(tmp_path)

    page = client.get('/settings').get_data(as_text=True)
    values = _script_source_values(page)
    assert values == _custom_values()

    # 模拟在设置页切换到模拟器并改为 Nox 后保存：提交完整 source_values
    values['emulator'] = 'Nox'
    response = client.post('/api/config', json={
        'source_type': 'emulator',
        'source_value': 'Nox',
        'source_values': values,
    })
    assert response.status_code == 200
    saved = json.loads(path.read_text(encoding='utf-8'))
    expected = _custom_values()
    expected['emulator'] = 'Nox'
    assert saved['source_values'] == expected
    assert saved['source_type'] == 'emulator'
    assert saved['source_value'] == 'Nox'
    assert webapp.analysis_config['source_value'] == 'Nox'

    # 重新打开设置页：当前模拟器显示 Nox，同时流/屏幕仍保留各自的值
    page = client.get('/settings').get_data(as_text=True)
    assert _input_value(page, 'emulator-name') == 'Nox'
    assert _input_value(page, 'stream-url') == 'rtmp://saved/live'
    assert _input_value(page, 'screen-region') == '10,20,300,200'

    # 切回流：自动采用记住的流地址
    client.post('/api/config', json={'source_type': 'stream'})
    assert webapp.analysis_config['source_value'] == 'rtmp://saved/live'
    page = client.get('/settings').get_data(as_text=True)
    assert _input_value(page, 'stream-url') == 'rtmp://saved/live'
    assert _input_value(page, 'emulator-name') == 'Nox'


def test_legacy_source_value_update_preserves_other_sources(tmp_path):
    """旧接口只提交 source_value 时只更新当前输入源，其他来源历史保留"""
    client, path = _logged_in_client(tmp_path)

    response = client.post('/api/config', json={
        'source_type': 'emulator',
        'source_value': 'BlueStacks',
    })

    assert response.status_code == 200
    expected = _custom_values()
    expected['emulator'] = 'BlueStacks'
    saved = json.loads(path.read_text(encoding='utf-8'))
    assert saved['source_value'] == 'BlueStacks'
    assert saved['source_values'] == expected
    assert webapp.analysis_config['source_values'] == expected


def test_cli_source_type_switch_uses_remembered_value():
    """命令行只切换输入源类型时也使用该来源记住的值"""
    args = argparse.Namespace(source_type='emulator')
    merged = merge_cli_args({
        'source_type': 'stream',
        'source_value': 'rtmp://saved/live',
        'source_values': _custom_values(),
    }, args)

    assert merged['source_type'] == 'emulator'
    assert merged['source_value'] == 'LDPlayer'
    assert merged['source_values']['emulator'] == 'LDPlayer'
    assert merged['source_values']['stream'] == 'rtmp://saved/live'
