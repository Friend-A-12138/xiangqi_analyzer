"""非法 FEN 校验与闸门拒识测试"""
import logging

import numpy as np
import pytest

import web.app as webapp
from src.chess_validator import validate_fen

VALID_A = '4k4/9/9/9/9/9/9/9/9/3K5'
VALID_START = 'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RNBAKABNR'
INVALID_FACING = '4k4/9/9/9/9/9/9/9/9/4K4'


def test_valid_fens_pass():
    assert validate_fen(VALID_A) == (True, None)
    assert validate_fen(VALID_START) == (True, None)


def test_missing_kings_rejected():
    ok, reason = validate_fen('9/9/9/9/9/9/9/9/9/3K5')
    assert ok is False and '双将' in reason

    ok, reason = validate_fen('4k4/9/9/9/9/9/9/9/9/9')
    assert ok is False and '双将' in reason


def test_facing_kings_rejected():
    ok, reason = validate_fen(INVALID_FACING)
    assert ok is False and '照面' in reason

    # 中间有棋子遮挡则不算照面（红兵在第 6 行合法）
    ok, _ = validate_fen('4k4/9/9/9/9/9/4P4/9/9/4K4')
    assert ok is True


def test_pawn_on_illegal_row_rejected():
    ok, reason = validate_fen('4k4/9/9/9/9/9/9/4P4/9/3K5')
    assert ok is False and '红兵' in reason

    ok, reason = validate_fen('4k4/9/4p4/9/9/9/9/9/9/3K5')
    assert ok is False and '黑卒' in reason

    # 红兵在己方兵线（第6行）合法
    ok, _ = validate_fen('4k4/9/9/9/9/9/4P4/9/9/3K5')
    assert ok is True


def test_advisor_and_elephant_restrictions():
    ok, reason = validate_fen('4k4/9/9/9/9/9/9/9/9/A3K4')
    assert ok is False and '士/仕' in reason

    ok, reason = validate_fen('4k4/9/9/9/4B4/9/9/9/9/3K5')
    assert ok is False and '相/象' in reason


def test_king_out_of_palace_rejected():
    ok, reason = validate_fen('4k4/9/9/9/9/9/9/9/9/2K6')
    assert ok is False and '九宫' in reason


def test_malformed_fen_rejected():
    assert validate_fen('')[0] is False
    assert validate_fen('4k4/9/9/9/9/9/9/9/9')[0] is False       # 行数不足
    assert validate_fen('4k4/9/9/9/9/9/9/9/9/4K5')[0] is False    # 第 9 行列数不对
    assert validate_fen('4k4/9/4z4/9/9/9/9/9/9/3K5')[0] is False  # 未知字符


def test_piece_count_limits():
    ok, reason = validate_fen('4k4/9/9/9/9/9/9/9/RRR6/3K5')
    assert ok is False and '数量' in reason


class _Capture:
    def __init__(self, frames):
        self.frames = frames
        self.index = 0

    def capture_window(self, region=None):
        frame = self.frames[min(self.index, len(self.frames) - 1)]
        self.index += 1
        return frame


class _StopLoop(Exception):
    pass


class _InvalidFenAnalyzer:
    def __init__(self, fens):
        self.fens = fens
        self.index = 0
        self.finished = []

    def prepare_analysis(self, image):
        fen = self.fens[min(self.index, len(self.fens) - 1)]
        self.index += 1
        return {
            'fen': fen,
            'confidence': 0.9,
            'occluded_count': 0,
            'detect_time': 0.01,
            'keypoints': None,
            'timings': {'detect': 0.01, 'recognize': 0.01},
        }

    def finish_analysis(self, prepared, think_time=2000, progress_callback=None):
        self.finished.append(prepared['fen'])
        result = dict(prepared)
        result.update({'arrow': None, 'best_move': 'h2e2',
                       'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.05}})
        return result


def test_loop_rejects_invalid_fen_without_engine(tmp_path, monkeypatch, caplog):
    """非法 FEN 一律拒识：引擎零调用、计数 gate_rejected_invalid；后续合法 FEN 流程不受影响"""
    caplog.set_level(logging.INFO)
    fens = [INVALID_FACING] * 4 + [VALID_A] * 3
    frames = [np.full((32, 32, 3), i, dtype=np.uint8) for i in range(len(fens))]

    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x', 'source_type': 'screen', 'source_value': '',
        'analysis_interval': 1, 'think_time': 100,
        'stable_frame_count': 3, 'min_confidence': 0.5,
        'frame_diff_thresholds': {'screen': 0.0},
    }, config_file_path=str(tmp_path / 'config.json'))
    monkeypatch.setattr(webapp, 'screen_capture', _Capture(frames))
    events = []
    monkeypatch.setattr(webapp.socketio, 'emit',
                        lambda name, payload=None: events.append((name, payload)))

    analyzer = _InvalidFenAnalyzer(fens)
    webapp.analyzer = analyzer
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None
    webapp.running = True
    webapp.metrics.reset()

    state = {'sleeps': 0}

    def stop_sleep(seconds):
        state['sleeps'] += 1
        if state['sleeps'] >= len(fens):
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    # 前 4 帧非法 FEN 从未调用 finish_analysis（引擎零调用）
    assert analyzer.finished == [VALID_A]
    counters = webapp.metrics.snapshot()['counters']
    assert counters['gate_rejected_invalid'] == 4
    assert counters['gate_passed'] == 1
    assert len([n for n, _ in events if n == 'analysis_result']) == 1
    assert 'FEN 非法' in caplog.text
    assert '照面' in caplog.text
