"""R16 回归：配置先落盘再替换运行配置，写入失败时保持原状态"""
import json

import web.app as webapp
from src.config import load_config


class _SentinelAnalyzer:
    def __init__(self):
        self.quit_calls = 0

    def quit(self):
        self.quit_calls += 1


def _client(tmp_path, config_path, monkeypatch):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'C:/fake/pikafish.exe',
        'think_time': 1000,
        'player_side': 'red',
    }, config_file_path=str(config_path))
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    return client


def _set_failure_sentinels():
    analyzer = _SentinelAnalyzer()
    webapp.analyzer = analyzer
    webapp.running = False
    webapp.analysis_run_id = 123
    webapp.last_board_roi = (1, 2, 3, 4)
    webapp.last_analyzed_signature = 'SIG'
    webapp.last_analyzed_fen = 'OLD_FEN'
    webapp.last_analyzed_side = 'red'
    webapp.latest_arrow = {'from_square': 'h2', 'to_square': 'e2'}
    webapp.frame_gate.last_fen = 'OLD_FEN'
    webapp.frame_gate.count = 2
    return analyzer


def test_config_save_failure_keeps_runtime_and_analyzer(tmp_path, monkeypatch):
    """config_file 指向目录本身：写入失败返回 500，内存配置与分析器不变"""
    bad_path = tmp_path / 'config_dir'
    bad_path.mkdir()
    client = _client(tmp_path, bad_path, monkeypatch)
    original = dict(webapp.analysis_config)
    gate = webapp.frame_gate
    analyzer = _set_failure_sentinels()

    response = client.post('/api/config', json={
        'think_time': 777,
        'player_side': 'black',
    })

    assert response.status_code == 500
    body = response.get_json()
    assert body.get('success') is not True
    assert '保存' in body['error']

    assert webapp.analysis_config['think_time'] == original['think_time'] == 1000
    assert webapp.analysis_config['player_side'] == 'red'
    assert webapp.analyzer is analyzer
    assert analyzer.quit_calls == 0
    assert webapp.frame_gate is gate
    assert webapp.frame_gate.last_fen == 'OLD_FEN'
    assert webapp.frame_gate.count == 2
    assert webapp.analysis_run_id == 123
    assert webapp.last_board_roi == (1, 2, 3, 4)
    assert webapp.last_analyzed_signature == 'SIG'
    assert webapp.last_analyzed_fen == 'OLD_FEN'
    assert webapp.latest_arrow == {'from_square': 'h2', 'to_square': 'e2'}

    webapp.analyzer = None
    webapp.running = False


def test_config_update_aborts_before_analyzer_on_false_save(tmp_path, monkeypatch):
    """save_config 返回 False：不替换配置、不释放分析器、不递增轮次"""
    config_path = tmp_path / 'config.json'
    client = _client(tmp_path, config_path, monkeypatch)
    original = dict(webapp.analysis_config)
    gate = webapp.frame_gate
    analyzer = _set_failure_sentinels()
    monkeypatch.setattr(webapp, 'save_config', lambda *args, **kwargs: False)

    response = client.post('/api/config', json={'think_time': 888})

    assert response.status_code == 500
    body = response.get_json()
    assert body.get('success') is not True
    assert '保存' in body['error']
    assert webapp.analysis_config['think_time'] == original['think_time'] == 1000
    assert webapp.analyzer is analyzer
    assert analyzer.quit_calls == 0
    assert webapp.frame_gate is gate
    assert webapp.analysis_run_id == 123

    webapp.analyzer = None
    webapp.running = False


def test_config_update_success_replaces_runtime_and_reloads(tmp_path, monkeypatch):
    """保存成功才替换运行配置；写出的 JSON 重载后能读到新值"""
    config_path = tmp_path / 'config.json'
    client = _client(tmp_path, config_path, monkeypatch)
    analyzer = _SentinelAnalyzer()
    webapp.analyzer = analyzer

    response = client.post('/api/config', json={'think_time': 777})
    assert response.status_code == 200
    body = response.get_json()
    assert body['success'] is True
    assert webapp.analysis_config['think_time'] == 777
    assert body['config']['think_time'] == 777
    assert analyzer.quit_calls == 1

    saved = json.loads(config_path.read_text(encoding='utf-8'))
    assert saved['think_time'] == 777
    assert load_config(str(config_path))['think_time'] == 777
    webapp.analyzer = None
