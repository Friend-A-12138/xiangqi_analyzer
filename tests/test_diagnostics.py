"""诊断页 /diagnostics 与 /api/diagnostics 测试"""
import pytest

import web.app as webapp
import src.onnx_runtime as onnx_runtime


@pytest.fixture(autouse=True)
def _clean_metrics():
    webapp.metrics.reset()
    yield
    webapp.metrics.reset()


@pytest.fixture()
def logged_in_client(tmp_path):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({'engine_path': 'C:/fake/pikafish.exe'},
                    config_file_path=str(tmp_path / 'config.json'))
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    return client


def _seed_metrics():
    metrics = webapp.metrics
    metrics.record('detect', 0.05)
    metrics.record('detect', 0.03)
    metrics.record('engine', 0.5)
    metrics.count('frame_diff_checked', 10)
    metrics.count('frame_diff_changed', 3)
    metrics.count('frame_diff_skipped', 7)
    metrics.count('gate_checked', 5)
    metrics.count('gate_passed', 2)
    metrics.count('gate_waiting', 2)
    metrics.count('gate_rejected_occluded', 1)
    metrics.count('gate_rejected_invalid', 2)
    metrics.count('fen_dedup_skipped', 4)
    metrics.count('auto_own_move_skipped', 1)
    metrics.count('auto_transient_rejected', 2)
    metrics.count('auto_stale_result_discarded', 3)


def test_diagnostics_requires_login(tmp_path):
    """未登录访问诊断页跳转登录，JSON 接口返回 401"""
    webapp.user_manager.active_sessions.clear()
    client = webapp.app.test_client()

    response = client.get('/diagnostics')
    assert response.status_code == 302
    assert '/login' in response.headers.get('Location', '')

    api = client.get('/api/diagnostics')
    assert api.status_code == 401


def test_diagnostics_page_shows_metrics(logged_in_client, monkeypatch):
    """诊断页展示分段计时均值、provider、帧差命中率、闸门放行率"""
    monkeypatch.setattr(onnx_runtime, 'current_providers',
                        lambda: ['CUDAExecutionProvider', 'CPUExecutionProvider'])
    _seed_metrics()

    page = logged_in_client.get('/diagnostics')
    assert page.status_code == 200
    html = page.get_data(as_text=True)

    assert '服务诊断' in html
    assert 'CUDAExecutionProvider' in html
    assert '分段计时均值' in html
    assert 'detect' in html and 'engine' in html
    assert '50.00' in html or '80.00' in html      # detect 均值 40ms / engine 500ms 等
    assert '30.0%' in html                        # 帧差变化命中率 3/10
    assert '40.0%' in html                        # 闸门放行率 2/5
    assert '帧差分' in html and '稳定帧闸门' in html
    assert '去重跳过' in html and '4 次' in html
    assert '自动拦截己方局面' in html and '1 次' in html
    assert '忽略过渡局面' in html and '2 次' in html
    assert '丢弃过期推荐' in html and '3 次' in html
    assert '非法 FEN 拒识' in html and '2 次' in html


def test_diagnostics_api_returns_rates_and_provider(logged_in_client, monkeypatch):
    """JSON 诊断接口给出命中率、放行率与 provider"""
    monkeypatch.setattr(onnx_runtime, 'current_providers',
                        lambda: ['CUDAExecutionProvider', 'CPUExecutionProvider'])
    _seed_metrics()

    response = logged_in_client.get('/api/diagnostics')
    assert response.status_code == 200
    data = response.get_json()

    assert data['frame_diff']['checked'] == 10
    assert data['frame_diff']['hit_rate'] == pytest.approx(0.3)
    assert data['frame_diff']['skip_rate'] == pytest.approx(0.7)
    assert data['gate']['pass_rate'] == pytest.approx(0.4)
    assert data['gate']['passed'] == 2
    assert data['gate']['rejected_occluded'] == 1
    assert data['gate']['rejected_invalid'] == 2
    assert data['gate']['fen_dedup_skipped'] == 4
    assert data['gate']['auto_own_move_skipped'] == 1
    assert data['gate']['auto_transient_rejected'] == 2
    assert data['gate']['auto_stale_result_discarded'] == 3
    assert data['provider']['effective'] == ['CUDAExecutionProvider', 'CPUExecutionProvider']
    assert data['provider']['configured'] == ['CUDAExecutionProvider', 'CPUExecutionProvider']
    assert 'detect' in data['metrics']['stages']
    assert data['metrics']['stages']['detect']['count'] == 2


def test_nav_has_diagnostics_link(logged_in_client):
    """登录后的导航栏包含诊断入口"""
    page = logged_in_client.get('/').get_data(as_text=True)
    assert '/diagnostics' in page
