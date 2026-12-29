"""端到端（真实检测器 + 桩引擎）：上传接口在 auto 模式下的执子推断

用示例图旋转 180° 模拟“黑方在下方”的画面，走 /api/upload 验证：
orientation=black_bottom、走子方为黑、记谱为黑方阿拉伯数字格式。
"""
import io
import re
from pathlib import Path

import cv2
import pytest

import web.app as webapp
from src.chess_analyzer import XiangqiAnalyzer

ROOT = Path(__file__).resolve().parent.parent
POSE = ROOT / 'onnx' / 'pose' / '4_v6-0301.onnx'
CLASSIFIER = ROOT / 'onnx' / 'layout_recognition' / 'nano_v3-0319.onnx'
DEMO = ROOT / 'Chinese_Chess_Recognition' / 'examples' / 'demo002.png'

pytestmark = pytest.mark.skipif(
    not (DEMO.exists() and POSE.exists() and CLASSIFIER.exists()),
    reason='需要检测模型与示例图（Chinese_Chess_Recognition 子模块）')


class StubEngine:
    """按走子方返回固定走法；记录引擎收到的 side_to_move"""

    def __init__(self):
        self.sides = []

    def get_best_move(self, fen, think_time=2000, depth=None, side_to_move=None,
                      progress_callback=None):
        self.sides.append(side_to_move)
        move = 'e4e5' if side_to_move == 'w' else 'f9e8'
        return {'best_move': move, 'score': 0.1, 'error': None}


def _build_analyzer(player_side):
    analyzer = XiangqiAnalyzer('unused-engine.exe', str(POSE), str(CLASSIFIER),
                               player_side=player_side,
                               onnx_providers=['CPUExecutionProvider'])
    analyzer.engine = StubEngine()          # 不启动真实 Pikafish
    return analyzer


def _upload(tmp_path, monkeypatch, player_side, rotate=True):
    analyzer = _build_analyzer(player_side)

    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({'engine_path': 'unused-engine.exe', 'player_side': player_side,
                     'onnx_providers': ['CPUExecutionProvider']},
                    config_file_path=str(tmp_path / 'config.json'))
    monkeypatch.setattr(webapp, 'get_analyzer', lambda: (analyzer, None))

    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})

    image = cv2.imread(str(DEMO))
    if rotate:
        image = cv2.rotate(image, cv2.ROTATE_180)
    ok, buffer = cv2.imencode('.png', image)
    assert ok

    response = client.post(
        '/api/upload',
        data={'image': (io.BytesIO(buffer.tobytes()), 'demo.png')},
        content_type='multipart/form-data')
    return response.get_json(), analyzer


def test_upload_rotated_image_auto_infers_black(tmp_path, monkeypatch):
    """旋转 180° 的图 + auto → 黑方在下、按黑方走子、阿拉伯数字记谱"""
    body, analyzer = _upload(tmp_path, monkeypatch, 'auto')

    assert body['orientation'] == 'black_bottom'
    assert body['player_side'] == 'black'          # 实际生效执子
    assert body['player_side_mode'] == 'auto'      # 配置值仍为 auto
    assert analyzer.engine.sides == ['b']          # 引擎收到的走子方是黑
    assert body['best_move'] == 'f9e8'
    assert body['best_move_cn'] == '士6进5'          # 黑方阿拉伯数字格式
    assert re.search(r'\d', body['best_move_cn'])
    assert any('黑' in cell for cell in body['view'][9])   # 底部是黑子


def test_upload_original_image_auto_infers_red(tmp_path, monkeypatch):
    """原图（红方在下）+ auto → 仍判红"""
    body, analyzer = _upload(tmp_path, monkeypatch, 'auto', rotate=False)

    assert body['orientation'] == 'red_bottom'
    assert body['player_side'] == 'red'
    assert body['player_side_mode'] == 'auto'
    assert analyzer.engine.sides == ['w']
    assert body['best_move'] == 'e4e5'
    assert body['best_move_cn'] == '兵五进一'


def test_upload_rotated_image_explicit_sides_unchanged(tmp_path, monkeypatch):
    """显式 red/black 行为不变：black → 黑在下按黑走；red → 红在下按红走"""
    body_black, analyzer_black = _upload(tmp_path, monkeypatch, 'black')
    assert body_black['orientation'] == 'black_bottom'
    assert body_black['player_side'] == 'black'
    assert body_black['player_side_mode'] == 'black'
    assert analyzer_black.engine.sides == ['b']

    body_red, analyzer_red = _upload(tmp_path, monkeypatch, 'red')
    assert body_red['orientation'] == 'red_bottom'
    assert body_red['player_side'] == 'red'
    assert body_red['player_side_mode'] == 'red'
    assert analyzer_red.engine.sides == ['w']
    assert body_red['best_move_cn'] == '兵五进一'
