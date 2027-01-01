"""R18 回归：诊断区分稳定通过、去重跳过与实际提交引擎次数"""
import web.app as webapp


def _setup_client(tmp_path):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({'engine_path': 'C:/fake/pikafish.exe'},
                    config_file_path=str(tmp_path / 'config.json'))
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    return client


def test_diagnostics_separates_engine_submitted_from_gate_passed(tmp_path):
    """5 帧进入闸门：3 次稳定通过、2 次去重、实际仅 1 次提交引擎"""
    client = _setup_client(tmp_path)
    metrics = webapp.metrics
    metrics.reset()
    metrics.count('gate_checked', 5)
    metrics.count('gate_passed', 3)
    metrics.count('fen_dedup_skipped', 2)
    metrics.count('engine_submitted', 1)

    response = client.get('/api/diagnostics')
    assert response.status_code == 200
    gate = response.get_json()['gate']
    assert gate['checked'] == 5
    assert gate['passed'] == 3
    assert gate['fen_dedup_skipped'] == 2
    assert gate['engine_submitted'] == 1
    assert gate['pass_rate'] == 0.6

    page = client.get('/diagnostics').get_data(as_text=True)
    assert '稳定通过率' in page
    assert '60.0%' in page
    assert '稳定通过：3 次' in page
    assert '去重跳过：2 次' in page
    assert '实际提交引擎：1 次' in page
    assert '次进入闸门的帧提交引擎' not in page


def test_diagnostics_engine_submitted_defaults_to_zero(tmp_path):
    """旧诊断数据没有 engine_submitted 计数时显示 0，而不是沿用 passed"""
    client = _setup_client(tmp_path)
    metrics = webapp.metrics
    metrics.reset()
    metrics.count('gate_checked', 4)
    metrics.count('gate_passed', 4)
    metrics.count('fen_dedup_skipped', 4)

    gate = client.get('/api/diagnostics').get_json()['gate']
    assert gate['passed'] == 4
    assert gate['fen_dedup_skipped'] == 4
    assert gate['engine_submitted'] == 0
    assert gate['auto_own_move_skipped'] == 0
    assert gate['auto_transient_rejected'] == 0
    assert gate['auto_stale_result_discarded'] == 0
