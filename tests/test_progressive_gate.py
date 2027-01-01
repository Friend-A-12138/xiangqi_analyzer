"""渐进 UCI 输出 + 稳定帧闸门测试"""
import logging
import queue
from pathlib import Path

import numpy as np
import pytest

import src.chess_analyzer as module
import web.app as webapp
from src.chess_analyzer import PikafishEngine, parse_uci_info
from src.stable_gate import StableFrameGate, evaluate_frame_quality

FEN = 'rnbakabnr/9/9/9/9/9/9/9/9/RNBAKABNR'


def test_parse_uci_info_cp():
    info = parse_uci_info(
        'info depth 12 seldepth 18 score cp 35 nodes 1234 nps 5000 time 200 '
        'pv h2e2 h9g7 h0g2')
    assert info['depth'] == 12
    assert info['seldepth'] == 18
    assert info['score_cp'] == 35
    assert info['score'] == 0.35
    assert info['pv'] == ['h2e2', 'h9g7', 'h0g2']
    assert info['move'] == 'h2e2'
    assert info['nodes'] == 1234


def test_parse_uci_info_mate_and_negative_cp():
    mate = parse_uci_info('info depth 8 score mate 3 pv a0a1')
    assert mate['mate'] == 3
    assert mate['score'] == 'MateIn3'

    neg = parse_uci_info('info depth 4 score cp -120 pv b0c2')
    assert neg['score'] == -1.2


def test_parse_uci_info_ignores_non_info_lines():
    assert parse_uci_info('bestmove h2e2') is None
    assert parse_uci_info('info string NNUE evaluation using nnue') is None
    assert parse_uci_info('') is None
    assert parse_uci_info(None) is None


class _FakeStdout:
    def __init__(self):
        self._lines = queue.Queue()

    def feed(self, *lines):
        for line in lines:
            self._lines.put(line)

    def readline(self):
        return self._lines.get() + '\n'


class _FakeStdin:
    def __init__(self, out):
        self.out = out
        self.commands = []

    def write(self, text):
        command = text.strip()
        self.commands.append(command)
        if command == 'uci':
            self.out.feed('id name Fake', 'uciok')
        elif command == 'isready':
            self.out.feed('readyok')
        elif command.startswith('go'):
            self.out.feed(
                'info depth 1 score cp 10 pv h2e2',
                'info depth 5 seldepth 8 score cp 35 nodes 1000 nps 50000 time 20 pv h2e2 h9g7',
                'info depth 6 score mate 2 pv h2e5',
                'info string NNUE evaluation using nnue',
                'bestmove h2e2 ponder h9g7',
            )

    def flush(self):
        pass


class _FakeProcess:
    def __init__(self):
        self.stdout = _FakeStdout()
        self.stdin = _FakeStdin(self.stdout)
        self.returncode = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        self.returncode = 0

    def kill(self):
        self.returncode = 0


@pytest.fixture()
def fake_engine(tmp_path, monkeypatch):
    engine_path = tmp_path / 'pikafish.exe'
    engine_path.write_bytes(b'fake')
    process = _FakeProcess()
    monkeypatch.setattr(module.subprocess, 'Popen',
                        lambda *args, **kwargs: process)
    engine = PikafishEngine(str(engine_path))
    return engine, process


def test_engine_progress_callback_receives_depth_and_score(fake_engine):
    """渐进输出：info 行实时回调 depth/score/pv，不改变最终 bestmove"""
    engine, _ = fake_engine
    updates = []

    result = engine.get_best_move(FEN, think_time=10, side_to_move='w',
                                  progress_callback=updates.append)

    assert len(updates) == 3
    assert updates[0]['depth'] == 1 and updates[0]['score'] == 0.1
    assert updates[1]['depth'] == 5 and updates[1]['score_cp'] == 35
    assert updates[1]['move'] == 'h2e2'
    assert updates[2]['score'] == 'MateIn2'
    assert result['best_move'] == 'h2e2'


def test_engine_progress_callback_exception_is_tolerated(fake_engine):
    """回调抛异常不打断引擎读取"""
    engine, _ = fake_engine

    def bad_callback(info):
        raise ValueError('ui error')

    result = engine.get_best_move(FEN, think_time=10, side_to_move='w',
                                  progress_callback=bad_callback)
    assert result['best_move'] == 'h2e2'


def test_stable_gate_requires_consecutive_frames():
    gate = StableFrameGate(3)

    assert gate.update('A') == (False, 1)
    assert gate.update('A') == (False, 2)
    assert gate.update('A') == (True, 3)

    # FEN 变化重开计数
    assert gate.update('B') == (False, 1)
    assert gate.update('B') == (False, 2)
    assert gate.update('B') == (True, 3)


def test_stable_gate_invalid_and_reset():
    gate = StableFrameGate(2)
    gate.update('A')
    assert gate.update(None) == (False, 0)
    assert gate.count == 0

    gate.update('A')
    gate.reset()
    assert gate.last_fen is None and gate.count == 0

    one = StableFrameGate(1)
    assert one.update('A') == (True, 1)


def test_evaluate_frame_quality():
    assert evaluate_frame_quality(0.9, 0, 0.5) == (True, None)
    assert evaluate_frame_quality(0.9, 3, 0.5)[0] is False
    ok, reason = evaluate_frame_quality(0.3, 0, 0.5)
    assert ok is False and '置信度' in reason
    # 边界值：等于阈值通过
    assert evaluate_frame_quality(0.5, 0, 0.5)[0] is True


class _FakeCapture:
    def __init__(self, frames):
        self.frames = frames
        self.index = 0

    def capture_window(self, region=None):
        frame = self.frames[min(self.index, len(self.frames) - 1)]
        self.index += 1
        return frame


class _StopLoop(Exception):
    pass


class _GateAnalyzer:
    """按预设序列返回 prepared；记录引擎提交与渐进回调"""

    def __init__(self, specs):
        self.specs = specs
        self.index = 0
        self.finished = []
        self.progress = []

    def prepare_analysis(self, image):
        spec = self.specs[min(self.index, len(self.specs) - 1)]
        self.index += 1
        return {
            'fen': spec['fen'],
            'confidence': spec.get('confidence', 0.9),
            'occluded_count': spec.get('occluded', 0),
            'detect_time': 0.01,
            'keypoints': None,
            'timings': {'detect': 0.01, 'recognize': 0.01},
        }

    def finish_analysis(self, prepared, think_time=2000, progress_callback=None):
        self.finished.append(prepared['fen'])
        if progress_callback:
            progress_callback({'depth': 5, 'score': 0.3, 'move': 'h2e2'})
        result = dict(prepared)
        result.update({'arrow': None, 'best_move': 'h2e2',
                       'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.05}})
        return result


def test_analysis_loop_stable_gate_and_progress(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    frames = [np.full((32, 32, 3), i, dtype=np.uint8) for i in range(10)]
    FEN_A = '4k4/9/9/9/9/9/9/9/9/3K5'
    FEN_B = '3k5/9/9/9/9/9/9/9/9/4K4'
    specs = [
        {'fen': FEN_A}, {'fen': FEN_A}, {'fen': FEN_A},
        {'fen': FEN_A, 'occluded': 2},           # 遮挡拒识并重置
        {'fen': FEN_A}, {'fen': FEN_A}, {'fen': FEN_A},  # 重新累计 3 帧 → 放行（去重跳过）
        {'fen': FEN_B}, {'fen': FEN_B}, {'fen': FEN_B},  # 新 FEN 需 3 帧 → 提交引擎
    ]

    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x', 'source_type': 'screen', 'source_value': '',
        'analysis_interval': 1, 'think_time': 100,
        'stable_frame_count': 3, 'min_confidence': 0.5,
        'frame_diff_thresholds': {'screen': 0.0},
    }, config_file_path=str(tmp_path / 'config.json'))
    monkeypatch.setattr(webapp, 'screen_capture', _FakeCapture(frames))

    events = []
    monkeypatch.setattr(webapp.socketio, 'emit',
                        lambda name, payload=None: events.append((name, payload)))

    analyzer = _GateAnalyzer(specs)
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
        if state['sleeps'] >= len(specs):
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)

    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    assert analyzer.index == 10
    # 第一次 A 放行并分析；遮挡后重新累计的 A 属于同一 FEN → 去重跳过，不重复提交引擎
    assert len(analyzer.finished) == 2
    assert analyzer.finished == [FEN_A, FEN_B]

    counters = webapp.metrics.snapshot()['counters']
    assert counters['gate_checked'] == 10
    assert counters['gate_passed'] == 3
    assert counters['fen_dedup_skipped'] == 1
    assert counters['gate_rejected_occluded'] == 1
    assert counters['gate_waiting'] == 6

    progress_events = [payload for name, payload in events if name == 'engine_progress']
    assert len(progress_events) == 2
    assert progress_events[0]['depth'] == 5
    assert progress_events[0]['score'] == 0.3
    assert progress_events[0]['move'] == 'h2e2'
    assert len([name for name, _ in events if name == 'analysis_result']) == 2
    assert '稳定帧闸门' in caplog.text


def test_index_template_has_engine_progress_hooks():
    """首页包含渐进输出的显示区域与 socket 处理"""
    html = (Path(__file__).resolve().parent.parent / 'web' / 'templates'
            / 'index.html').read_text(encoding='utf-8')

    assert 'id="engine-progress"' in html
    assert "socket.on('engine_progress'" in html


def test_config_defaults_for_gate():
    from src.config import default_config, normalize_config
    defaults = default_config()
    assert defaults['stable_frame_count'] == 3
    assert defaults['min_confidence'] == 0.5

    normalized = normalize_config({'stable_frame_count': 99, 'min_confidence': 2})
    assert normalized['stable_frame_count'] == 30
    assert normalized['min_confidence'] == 1.0
