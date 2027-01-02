"""后台思考：UCI 状态机、历史/局面匹配和旧结果安全隔离。"""

import queue
import time
from pathlib import Path

import src.chess_analyzer as analyzer_module
import web.app as webapp
from src.auto_player import board_after_move, board_to_fen
from src.chess_analyzer import PikafishEngine, XiangqiAnalyzer
from src.config import default_config, normalize_config
from src.game_history import GameHistoryTracker, board_from_fen, replay_history

FEN_START = 'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RNBAKABNR'


def _history():
    moves = ['h2e2', 'h9g7']
    current, side, _ = replay_history(FEN_START, 'w', moves)
    return moves, current, {
        'base_fen': FEN_START, 'base_side': 'w', 'moves': moves,
        'current_fen': current, 'side_to_move': 'w',
    }


class _FakeStdout:
    def __init__(self):
        self.lines = queue.Queue()

    def readline(self):
        return self.lines.get() + '\n'


class _FakeStdin:
    def __init__(self, process):
        self.process = process
        self.commands = []

    def write(self, text):
        command = text.strip()
        self.commands.append(command)
        out = self.process.stdout.lines
        if command == 'uci':
            out.put('id name FakePonder')
            out.put('uciok')
        elif command == 'isready':
            out.put('readyok')
        elif command.startswith('go ponder '):
            self.process.pondering = True
            out.put('info depth 8 score cp 20 pv h2e2 h9g7')
        elif command == 'ponderhit':
            if self.process.pondering:
                self.process.pondering = False
                out.put('info depth 12 score cp 30 pv h0g2 i9h9')
                out.put('bestmove h0g2 ponder i9h9')
        elif command == 'stop':
            if self.process.pondering:
                self.process.pondering = False
                out.put('bestmove h2e2 ponder h9g7')
        elif command.startswith('go '):
            out.put('info depth 6 score cp 10 pv b2e2 h9g7')
            out.put('bestmove b2e2 ponder h9g7')
        elif command == 'quit':
            self.process.returncode = 0

    def flush(self):
        pass


class _FakePonderProcess:
    def __init__(self):
        self.stdin = _FakeStdin(self)
        self.stdout = _FakeStdout()
        self.returncode = None
        self.pondering = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        self.returncode = 0

    def kill(self):
        self.returncode = 0


def _wait_for(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _engine(tmp_path, monkeypatch):
    engine_path = tmp_path / 'pikafish.exe'
    engine_path.write_bytes(b'fake')
    process = _FakePonderProcess()
    monkeypatch.setattr(analyzer_module.subprocess, 'Popen',
                        lambda *args, **kwargs: process)
    engine = PikafishEngine(str(engine_path), timeout=2)
    return engine, process


def test_ponder_starts_and_matching_request_gets_ponderhit(tmp_path, monkeypatch):
    """预测请求完全匹配时发 ponderhit，并标记结果来自后台思考。"""
    engine, process = _engine(tmp_path, monkeypatch)
    try:
        moves, current, history = _history()
        assert engine.start_ponder(
            current, 100, side_to_move='w', move_history=history,
            max_seconds=3)
        assert _wait_for(lambda: any(
            command.startswith('go ponder ') for command in process.stdin.commands))
        result = engine.get_best_move(
            current, think_time=100, side_to_move='w', move_history=history,
            allow_ponder_claim=True)
        assert result['best_move'] == 'h0g2'
        assert result.get('ponder_hit') is True
        assert result['history_used'] is True
        assert 'go ponder movetime 100' in process.stdin.commands
        assert 'ponderhit' in process.stdin.commands
        assert not engine.has_ponder()
    finally:
        engine.quit()


def test_ponder_mismatch_cancels_and_never_reuses_prediction(tmp_path, monkeypatch):
    """局面/历史不匹配时先 stop 后台搜索，再用真实局面正常搜索。"""
    engine, process = _engine(tmp_path, monkeypatch)
    try:
        _, current, history = _history()
        assert engine.start_ponder(
            current, 100, side_to_move='w', move_history=history,
            max_seconds=3)
        assert _wait_for(lambda: any(
            command.startswith('go ponder ') for command in process.stdin.commands))
        result = engine.get_best_move(
            current, think_time=50, side_to_move='w', allow_ponder_claim=True)
        assert not result.get('ponder_hit')
        assert result['best_move'] == 'b2e2'
        commands = process.stdin.commands
        assert 'stop' in commands
        stop_index = commands.index('stop')
        assert any(command.startswith('go movetime') for command in commands[stop_index + 1:])
        assert not engine.has_ponder()
    finally:
        engine.quit()


def test_ponder_cancel_releases_engine_for_normal_search(tmp_path, monkeypatch):
    engine, process = _engine(tmp_path, monkeypatch)
    try:
        _, current, history = _history()
        assert engine.start_ponder(
            current, 100, side_to_move='w', move_history=history,
            max_seconds=3)
        assert _wait_for(lambda: any(
            command.startswith('go ponder ') for command in process.stdin.commands))
        assert engine.cancel_ponder() is True
        assert not engine.has_ponder()
        result = engine.get_best_move(
            current, think_time=50, side_to_move='w', move_history=history)
        assert result['best_move'] == 'b2e2'
        assert not result.get('ponder_hit')
    finally:
        engine.quit()


def test_finish_analysis_propagates_ponder_claim_and_hit():
    class _Engine:
        def __init__(self):
            self.calls = []

        def get_best_move(self, fen, **kwargs):
            self.calls.append(dict(kwargs))
            return {
                'best_move': 'h2e2', 'score': 0.2, 'pv': ['h2e2'],
                'ponder_move': 'h9g7', 'ponder_hit': True,
                'history_used': True, 'history_plies': 2,
            }

    board = board_from_fen(FEN_START)
    prepared = {
        'fen': FEN_START, 'board': board, 'player_side': 'red',
        'confidence': 0.9, 'occluded_count': 0,
        'timings': {'detect': 0.01, 'recognize': 0.01},
    }
    analyzer = XiangqiAnalyzer.__new__(XiangqiAnalyzer)
    analyzer.engine = _Engine()
    analyzer._ensure_engine_started = lambda: None
    result = analyzer.finish_analysis(
        prepared, think_time=10, allow_ponder_claim=True)
    assert analyzer.engine.calls[0]['allow_ponder_claim'] is True
    assert result['ponder_hit'] is True
    assert result['ponder_move'] == 'h9g7'


def test_ponder_config_defaults_and_settings(tmp_path):
    config = default_config()
    assert config['ponder_enabled'] is False
    assert config['ponder_max_seconds'] == 10
    normalized = normalize_config({
        'ponder_enabled': 'true', 'ponder_max_seconds': 999})
    assert normalized['ponder_enabled'] is True
    assert normalized['ponder_max_seconds'] == 60
    assert normalize_config({'ponder_max_seconds': 1})[
        'ponder_max_seconds'] == 2
    template = (
        Path(webapp.__file__).parent / 'templates' / 'settings.html'
    ).read_text(encoding='utf-8')
    assert 'ponder-enabled' in template


def test_repetition_rule_mode_config_and_engine_options(monkeypatch):
    """规则模式显式可配，默认 AsianRule；进入引擎时合并为 UCI 选项。"""
    config = default_config()
    assert config['repetition_rule'] == 'AsianRule'
    assert normalize_config({'repetition_rule': 'NotARule'})[
        'repetition_rule'] == 'AsianRule'
    assert normalize_config({'repetition_rule': 'ChineseRule'})[
        'repetition_rule'] == 'ChineseRule'
    monkeypatch.setattr(webapp, 'analysis_config', {
        'uci_options': {'Threads': 8, 'Hash': 512},
        'repetition_rule': 'ChineseRule',
    })
    options = webapp._configured_uci_options()
    assert options == {
        'Threads': 8, 'Hash': 512, 'Repetition Rule': 'ChineseRule'}
    template = (
        Path(webapp.__file__).parent / 'templates' / 'settings.html'
    ).read_text(encoding='utf-8')
    assert 'repetition-rule' in template
    assert 'ChineseRule' in template


def test_maybe_start_ponder_builds_predicted_history_and_request(monkeypatch):
    class _Analyzer:
        def __init__(self):
            self.calls = []

        def start_ponder(self, fen, think_time, **kwargs):
            self.calls.append(
                {'fen': fen, 'think_time': think_time, **kwargs})
            return True

    tracker = GameHistoryTracker()
    tracker.reset_to_initial()
    initial = board_from_fen(FEN_START)
    tracker.record_clicked_move(FEN_START, 'red', 'h2e2', initial)
    expected_board = board_after_move(initial, 'h2e2')
    predicted_board = board_after_move(expected_board, 'h9g7')
    predicted_fen = board_to_fen(predicted_board)
    analyzer = _Analyzer()
    monkeypatch.setattr(webapp, 'game_history_tracker', tracker)
    monkeypatch.setattr(webapp, 'analyzer', analyzer)
    monkeypatch.setattr(webapp, 'analysis_config', {
        'ponder_enabled': True, 'auto_play': True,
        'source_type': 'emulator', 'think_time': 100,
        'ponder_max_seconds': 3,
    })
    result = {
        'fen': FEN_START, 'board': initial, 'player_side': 'red',
        'best_move': 'h2e2', 'ponder_move': 'h9g7',
    }
    assert webapp._maybe_start_ponder(result, expected_board) is True
    assert len(analyzer.calls) == 1
    call = analyzer.calls[0]
    assert call['fen'] == predicted_fen
    assert call['think_time'] == 100
    assert call['side_to_move'] == 'w'
    assert call['max_seconds'] == 3
    assert call['move_history']['moves'] == ['h2e2', 'h9g7']
    assert call['move_history']['base_fen'] == FEN_START


def test_maybe_start_ponder_rejects_wrong_side_prediction(monkeypatch):
    class _Analyzer:
        def start_ponder(self, *args, **kwargs):
            raise AssertionError('不应启动')

    tracker = GameHistoryTracker()
    tracker.reset_to_initial()
    initial = board_from_fen(FEN_START)
    tracker.record_clicked_move(FEN_START, 'red', 'h2e2', initial)
    expected_board = board_after_move(initial, 'h2e2')
    monkeypatch.setattr(webapp, 'game_history_tracker', tracker)
    monkeypatch.setattr(webapp, 'analyzer', _Analyzer())
    monkeypatch.setattr(webapp, 'analysis_config', {
        'ponder_enabled': True, 'auto_play': True,
        'source_type': 'emulator', 'think_time': 100,
        'ponder_max_seconds': 3,
    })
    # 用红方自己的棋子 h0g2 冒充对手预测，is_opponent_reply 必须拒绝。
    result = {
        'fen': FEN_START, 'board': initial, 'player_side': 'red',
        'best_move': 'h2e2', 'ponder_move': 'h0g2',
    }
    assert webapp._maybe_start_ponder(result, expected_board) is False
