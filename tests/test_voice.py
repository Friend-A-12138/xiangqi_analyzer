"""语音播报：文本生成 + /voice 页面（需登录）测试"""
import pytest

import web.app as webapp
from src.voice_output import build_voice_text


def test_build_voice_text_red():
    assert build_voice_text(
        {'best_move_cn': '炮二平五', 'player_side': 'red'}) == '红方，炮二平五'


def test_build_voice_text_black():
    assert build_voice_text(
        {'best_move_cn': '马8进7', 'player_side': 'black'}) == '黑方，马8进7'


def test_build_voice_text_fallbacks():
    # 无中文记谱时用坐标走法
    assert build_voice_text({'best_move': 'h2e2'}) == 'h2e2'
    # 无走法 / 非字典 → None
    assert build_voice_text({'best_move_cn': None, 'best_move': None}) is None
    assert build_voice_text(None) is None
    assert build_voice_text('not a dict') is None


def test_red_notation_and_voice_use_standard_file_numbers():
    """红方路号从右往左：h2e2 → 炮二平五 → 语音“红方，炮二平五”"""
    from src.xiangqi_notation import move_to_chinese

    board = [['.'] * 9 for _ in range(10)]
    board[7][7] = 'C'  # 红炮在 h2
    result = move_to_chinese(board, 'h2e2')
    assert result['text'] == '炮二平五'
    assert build_voice_text({'best_move_cn': result['text'], 'player_side': 'red'}) == '红方，炮二平五'


def test_serialize_result_includes_voice_text():
    data = webapp.serialize_result({
        'fen': '4k4/9/9/9/9/9/9/9/9/3K5',
        'best_move': 'h2e2',
        'best_move_cn': '炮八平五',
        'player_side': 'red',
        'detect_time': 0.02,
        'confidence': 0.9,
    })
    assert data['voice_text'] == '红方，炮八平五'


@pytest.fixture()
def logged_in_client(tmp_path):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({'engine_path': 'C:/fake/pikafish.exe'},
                    config_file_path=str(tmp_path / 'config.json'))
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    return client


def test_voice_page_requires_login(tmp_path):
    webapp.user_manager.active_sessions.clear()
    client = webapp.app.test_client()
    response = client.get('/voice')
    assert response.status_code == 302
    assert '/login' in response.headers.get('Location', '')


def test_voice_page_contains_speech_hooks(logged_in_client):
    response = logged_in_client.get('/voice')
    assert response.status_code == 200
    html = response.get_data(as_text=True)

    for needle in ('voice-toggle', 'speechSynthesis', 'SpeechSynthesisUtterance',
                   "voiceSocket.on('analysis_result'", 'voice_text', 'zh-CN',
                   '开启语音播报', 'requestWakeLock'):
        assert needle in html, needle


def test_nav_has_voice_link(logged_in_client):
    page = logged_in_client.get('/').get_data(as_text=True)
    assert '/voice' in page
