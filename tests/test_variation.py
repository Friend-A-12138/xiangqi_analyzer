"""T02：变招——整局局面历史、重复触发、候选过滤与自动下棋集成。"""
import queue

import numpy as np
import pytest

import src.chess_analyzer as analyzer_module
import web.app as webapp
from src.auto_player import (EmulatorAutoPlayer, board_after_move,
                             board_to_fen)
from src.chess_analyzer import (PikafishEngine, XiangqiAnalyzer,
                                parse_uci_info)
from src.config import default_config, normalize_config
from src.variation import (VariationTracker,
                           filter_long_check_candidates,
                           score_to_centipawns)
from src.xiangqi_rules import is_in_check

FEN_START = 'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RNBAKABNR'
LONG_CHECK_A = '4k4/3R5/9/9/9/9/9/9/9/5K3'
LONG_CHECK_B = '3k5/4R4/9/9/9/9/9/9/9/5K3'


def _expand(fen):
    board = []
    for row in fen.split('/'):
        cells = []
        for ch in row:
            cells.extend(['.'] * int(ch) if ch.isdigit() else [ch])
        board.append(cells)
    return board


def _prepared(board, side='red'):
    return {
        'fen': board_to_fen(board),
        'board': [row[:] for row in board],
        'player_side': side,
        'confidence': 0.9,
        'occluded_count': 0,
        'keypoints': None,
        'timings': {'detect': 0.01, 'recognize': 0.01},
    }


def _arrow():
    return {
        'from_square': 'h2', 'to_square': 'e2', 'side': 'red',
        'original': {'from': [10, 20], 'to': [30, 40], 'cell': 40},
    }


def test_is_in_check_rook_cannon_horse_and_pawn():
    """长将规则依赖的将军判断覆盖车/炮/马/兵的基本攻击方式。"""
    rook_check = _expand(
        '4k4/4R4/9/9/9/9/9/9/9/5K3')
    assert is_in_check(rook_check, 'black') is True
    assert is_in_check(rook_check, 'red') is False

    cannon_check = _expand(
        '4k4/4r4/4C4/9/9/9/9/9/9/5K3')
    assert is_in_check(cannon_check, 'black') is True

    horse_check = _expand(
        '4k4/2N6/9/9/9/9/9/9/9/5K3')
    assert is_in_check(horse_check, 'black') is True

    pawn_check = _expand(
        '4k4/4P4/9/9/9/9/9/9/9/5K3')
    assert is_in_check(pawn_check, 'black') is True


def test_is_in_check_initial_position_and_facing_kings():
    inner = _expand(FEN_START)
    assert is_in_check(inner, 'red') is False
    assert is_in_check(inner, 'black') is False

    facing = _expand('4k4/9/9/9/9/9/9/9/9/4K4')
    assert is_in_check(facing, 'red') is True
    assert is_in_check(facing, 'black') is True


def test_long_check_requires_three_complete_cycles():
    """单方长将必须形成三个完整循环才触发规则变招。"""
    tracker = VariationTracker()  # 默认同一局面 4 次（含首次）
    assert tracker.threshold == 4
    a = _expand(LONG_CHECK_A)
    b = _expand(LONG_CHECK_B)
    boards = [a, b]
    moves = ['d8e8', 'e8d8']
    for index in range(6):
        board = boards[index % 2]
        fen = board_to_fen(board)
        plan = tracker.begin_position(fen, 'red', board=board)
        expected_occurrence = index // 2 + 1
        assert plan.occurrence == expected_occurrence
        assert plan.new_arrival is True
        assert plan.should_vary is False
        assert tracker.record_move(
            fen, 'red', moves[index % 2], board) is True

    final = tracker.begin_position(
        board_to_fen(a), 'red', board=a)
    assert final.occurrence == 4
    assert final.should_vary is True
    assert final.reason == 'long_check'
    assert final.cycle_length == 2
    assert tracker.snapshot()['repeated_positions'] == 2

    # 新局初始局面会清空历史
    assert tracker.mark_initial_arrival() is True
    assert tracker.snapshot()['positions'] == 0


def test_variation_tracker_clears_history_when_browsing_back_to_last_decision():
    """回到上一次决策局面视为悔棋：清空局面历史并从该局面重新计数。"""
    tracker = VariationTracker(threshold=4)
    initial = _expand(FEN_START)
    fen_a = board_to_fen(initial)
    tracker.begin_position(fen_a, 'red', board=initial)
    tracker.record_move(fen_a, 'red', 'h2e2', initial)
    board_b = board_after_move(initial, 'h2e2')
    fen_b = board_to_fen(board_b)
    tracker.begin_position(fen_b, 'red', board=board_b)
    tracker.record_move(fen_b, 'red', 'a3a4', board_b)

    undo = tracker.begin_position(fen_b, 'red', board=board_b)
    assert undo.history_reset is True
    assert undo.new_arrival is True
    assert undo.occurrence == 1
    assert undo.should_vary is False
    snapshot = tracker.snapshot()
    assert snapshot['positions'] == 1
    assert snapshot['used_moves'] == 0
    assert snapshot['undo_resets'] == 1


def test_generic_repetition_cycles_do_not_force_variation():
    """普通循环（未证明我方单方长将）即使多次重复也不自动变招。"""
    for cycle_length in (2, 4, 6):
        tracker = VariationTracker()
        positions = [f'cycle-{index}' for index in range(cycle_length)]
        for _ in range(3):
            for index, fen in enumerate(positions):
                plan = tracker.begin_position(fen, 'red')
                assert plan.should_vary is False
                tracker.record_move(fen, 'red', f'move{index}')
        back = tracker.begin_position(positions[0], 'red')
        assert back.occurrence == 4
        assert back.should_vary is False
        assert back.reason == 'not_long_check'


def test_filter_long_check_candidates_only_rejects_continuing_check():
    """长将变招只排除继续将军的候选；不再按历史已用/历史局面过滤。"""
    board = _expand(LONG_CHECK_A)
    candidates = [
        {'move': 'd8e8', 'score': 0.5},   # 继续将军
        {'move': 'd8c8', 'score': 0.4},   # 不将军
        {'move': 'bad', 'score': 0.1},
    ]
    allowed, rejected = filter_long_check_candidates(
        candidates, board, 'red')
    assert [item['move'] for item in allowed] == ['d8c8']
    reasons = {item['move']: item['reason'] for item in rejected}
    assert reasons['d8e8'] == 'continues_check'
    assert reasons['bad'] == 'invalid_move'

    # 不将军的候选即使曾是历史局面的一部分也不会被排除。
    allowed, rejected = filter_long_check_candidates(
        [{'move': 'd8c8', 'score': 0.1}], board, 'red')
    assert [item['move'] for item in allowed] == ['d8c8']
    assert rejected == []

    # 必胜将杀属于立即结束对局，不应被长将过滤排除。
    allowed, rejected = filter_long_check_candidates(
        [{'move': 'd8e8', 'score': 'MateIn1'}], board, 'red')
    assert [item['move'] for item in allowed] == ['d8e8']
    assert rejected == []

    allowed, rejected = filter_long_check_candidates(
        [{'move': 'd8e8', 'score': 0.5}], None, 'red')
    assert allowed == []
    assert rejected[0]['reason'] == 'missing_board'


def test_filter_long_check_candidates_enforces_score_loss_limit():
    """不继续将军但评分下降超限的候选不能被选为替代着。"""
    board = _expand(LONG_CHECK_A)
    candidates = [
        {'move': 'd8e8', 'score': 0.5},   # 原最佳，继续将军
        {'move': 'd8c8', 'score': 0.4},   # 降 0.10，允许
        {'move': 'd8b8', 'score': 0.2},   # 降 0.30，超过 0.20 上限
        {'move': 'd8a8', 'score': None},  # 评分缺失，不能证明质量
    ]
    allowed, rejected = filter_long_check_candidates(
        candidates, board, 'red', max_score_loss_cp=20,
        original_best_move='d8e8', original_score=0.5)
    assert [item['move'] for item in allowed] == ['d8c8']
    reasons = {item['move']: item['reason'] for item in rejected}
    assert reasons['d8e8'] == 'continues_check'
    assert reasons['d8b8'] == 'score_limit_exceeded'
    assert reasons['d8a8'] == 'missing_score'

    # 如果唯一不将军的候选低于评分上限，应返回无可用替代。
    allowed, rejected = filter_long_check_candidates(
        [candidates[0], candidates[2]], board, 'red',
        max_score_loss_cp=20, original_best_move='d8e8',
        original_score=0.5)
    assert allowed == []
    assert any(item['reason'] == 'score_limit_exceeded'
               for item in rejected)
    assert score_to_centipawns('MateIn2') > score_to_centipawns(0.5)
    assert score_to_centipawns('MateIn-1') < score_to_centipawns(-0.5)


def _fake_engine(reply):
    class _Engine:
        def __init__(self):
            self.calls = []

        def get_best_move(self, fen, **kwargs):
            self.calls.append(dict(kwargs))
            return dict(reply)

    return _Engine()


def _finish_with(reply, prepared, **kwargs):
    analyzer = XiangqiAnalyzer.__new__(XiangqiAnalyzer)
    analyzer.engine = _fake_engine(reply)
    analyzer._ensure_engine_started = lambda: None
    result = analyzer.finish_analysis(prepared, think_time=100, **kwargs)
    return result, analyzer.engine.calls


def test_finish_analysis_variation_only_when_requested_keeps_manual_best():
    """手动分析仍用引擎最佳着；只有长将规则请求时才改走非将军候选。"""
    board = _expand(LONG_CHECK_A)
    prepared = _prepared(board)
    reply = {
        'best_move': 'd8e8', 'score': 0.5,
        'pv': ['d8e8', 'e9d9'],
        'candidates': [
            {'move': 'd8e8', 'score': 0.5, 'pv': ['d8e8']},
            {'move': 'd8c8', 'score': 0.4, 'pv': ['d8c8']},
        ],
    }
    manual, calls = _finish_with(reply, prepared)
    assert manual['best_move'] == 'd8e8'
    assert 'variation' not in manual
    assert 'multipv' not in calls[0]

    varied, calls = _finish_with(
        reply, prepared, multipv=4, rule_variation='long_check')
    assert calls[0]['multipv'] == 4
    assert varied['best_move'] == 'd8c8'
    assert varied['variation']['alternative_found'] is True
    assert varied['variation']['original_best_move'] == 'd8e8'
    assert varied['variation']['rule'] == 'long_check'


def test_finish_analysis_variation_without_alternative_marks_autoplay_pause():
    """MultiPV 候选全部继续将军时保留最佳着展示，但标记无替代走法。"""
    board = _expand(LONG_CHECK_A)
    prepared = _prepared(board)
    reply = {
        'best_move': 'd8e8', 'score': 0.5,
        'candidates': [{'move': 'd8e8', 'score': 0.5},
                       {'move': 'd8d9', 'score': 0.4}],
    }
    result, _ = _finish_with(
        reply, prepared, multipv=4,
        rule_variation='long_check')
    assert result['best_move'] == 'd8e8'
    assert result['variation']['alternative_found'] is False
    assert result['variation']['reason'] == 'no_alternative'


def test_parse_uci_info_multipv():
    info = parse_uci_info(
        'info depth 12 seldepth 18 multipv 2 score cp 35 nodes 100 pv b2e2 h9g7')
    assert info['multipv'] == 2
    assert info['move'] == 'b2e2'
    assert info['pv'] == ['b2e2', 'h9g7']
    assert info['score'] == pytest.approx(0.35)


class _MultiPvStdout:
    def __init__(self):
        self.lines = queue.Queue()

    def feed(self, *lines):
        for line in lines:
            self.lines.put(line)

    def readline(self):
        return self.lines.get() + '\n'


class _MultiPvStdin:
    def __init__(self, out):
        self.out = out
        self.commands = []
        self.multipv = 1

    def write(self, text):
        command = text.strip()
        self.commands.append(command)
        if command == 'uci':
            self.out.feed('id name Fake', 'uciok')
        elif command == 'isready':
            self.out.feed('readyok')
        elif command.startswith('setoption name MultiPV value '):
            self.multipv = int(command.rsplit(' ', 1)[-1])
        elif command.startswith('go'):
            if self.multipv > 1:
                self.out.feed(
                    'info depth 12 multipv 1 score cp 40 pv h2e2 h9g7',
                    'info depth 12 multipv 2 score cp 25 pv b2e2 h9g7',
                    'info depth 12 multipv 3 score cp 10 pv h0g2 h9g7',
                    'bestmove h2e2')
            else:
                self.out.feed(
                    'info depth 10 score cp 42 pv h2e2 h9g7',
                    'bestmove h2e2')

    def flush(self):
        pass


class _MultiPvProcess:
    def __init__(self):
        self.stdout = _MultiPvStdout()
        self.stdin = _MultiPvStdin(self.stdout)
        self.returncode = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        self.returncode = 0

    def kill(self):
        self.returncode = 0


def test_engine_requests_and_parses_multipv(tmp_path, monkeypatch):
    """MultiPV 搜索返回按引擎排序的候选，并在后续普通搜索恢复 MultiPV=1。"""
    engine_path = tmp_path / 'pikafish.exe'
    engine_path.write_bytes(b'fake')
    process = _MultiPvProcess()
    monkeypatch.setattr(analyzer_module.subprocess, 'Popen',
                        lambda *args, **kwargs: process)
    engine = PikafishEngine(str(engine_path))

    result = engine.get_best_move(FEN_START, think_time=10,
                                  side_to_move='w', multipv=3)
    assert result['best_move'] == 'h2e2'
    assert [item['move'] for item in result['candidates']] == [
        'h2e2', 'b2e2', 'h0g2']
    assert result['candidates'][1]['score'] == pytest.approx(0.25)
    assert 'setoption name MultiPV value 3' in process.stdin.commands

    result = engine.get_best_move(FEN_START, think_time=10,
                                  side_to_move='w')
    assert 'setoption name MultiPV value 1' in process.stdin.commands
    assert [item['move'] for item in result['candidates']] == ['h2e2']


def test_variation_config_defaults_and_clamping():
    config = default_config()
    assert config['variation_enabled'] is False
    assert config['variation_threshold'] == 4
    normalized = normalize_config({
        'variation_enabled': 'true', 'variation_threshold': 99})
    assert normalized['variation_enabled'] is True
    assert normalized['variation_threshold'] == 10
    assert normalize_config({'variation_threshold': 1})[
        'variation_threshold'] == 4
    assert normalize_config({'variation_threshold': 3})[
        'variation_threshold'] == 4
    assert config['variation_max_score_loss'] == 100
    assert normalize_config({'variation_max_score_loss': 999})[
        'variation_max_score_loss'] == 500
    assert normalize_config({'variation_max_score_loss': -5})[
        'variation_max_score_loss'] == 0


def test_finish_analysis_rule_variation_pauses_when_score_drops_too_much():
    """评分下降超限时不点击次优替代着，保留原最佳供展示并记录原因。"""
    prepared = _prepared(_expand(LONG_CHECK_A))
    reply = {
        'best_move': 'd8e8', 'score': 0.5,
        'candidates': [
            {'move': 'd8e8', 'score': 0.5},
            {'move': 'd8c8', 'score': 0.2},
        ],
    }
    result, _ = _finish_with(
        reply, prepared, multipv=4, rule_variation='long_check',
        max_score_loss_cp=20)
    assert result['best_move'] == 'd8e8'
    assert result['variation']['alternative_found'] is False
    assert result['variation']['reason'] == (
        'no_alternative_within_score_limit')
    assert result['variation']['selected_move'] is None


def test_settings_page_exposes_variation_controls_and_saves(tmp_path):
    """设置页可开关规则变招、配置 4–10 阈值，并通过 /api/config 持久化。"""
    _setup_variation_web(tmp_path, variation_enabled=False,
                         variation_threshold=4)
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    page = client.get('/settings').get_data(as_text=True)
    assert 'variation-enabled' in page
    assert 'variation-threshold' in page
    assert '手动分析仍显示最佳着' in page
    assert '单方长将' in page
    assert 'min="4"' in page
    assert 'variation-max-score-loss' in page
    assert '规则变招允许的最大评分下降' in page

    response = client.post('/api/config', json={
        'variation_enabled': True,
        'variation_threshold': 5,
        'variation_max_score_loss': 250,
    })
    body = response.get_json()
    assert response.status_code == 200
    assert body['success'] is True
    assert webapp.analysis_config['variation_enabled'] is True
    assert webapp.analysis_config['variation_threshold'] == 5
    assert webapp.analysis_config['variation_max_score_loss'] == 250
    page = client.get('/settings').get_data(as_text=True)
    assert 'checked' in page
    assert 'value="5"' in page
    assert 'value="250"' in page


class _StopLoop(Exception):
    pass


class _FakeEmulator:
    def __init__(self, frames, origin=(100, 200)):
        self.frames = frames
        self.origin = tuple(origin)
        self.control_mode = 'window'
        self.emulator_name = 'MuMu'

    def capture(self, region=None):
        frame = self.frames[min(_FakeEmulator.index, len(self.frames) - 1)]
        _FakeEmulator.index += 1
        return frame

    def get_capture_origin(self):
        return self.origin


_FakeEmulator.index = 0


def _setup_variation_web(tmp_path, **overrides):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    config = {
        'engine_path': 'x',
        'source_type': 'emulator',
        'source_value': 'MuMu',
        'auto_play': True,
        'variation_enabled': True,
        'variation_threshold': 4,
        'emulator_control_mode': 'window',
        'analysis_interval': 1,
        'think_time': 100,
        'stable_frame_count': 1,
        'frame_diff_thresholds': {'emulator': 0.0},
    }
    config.update(overrides)
    webapp.init_app(config, config_file_path=str(tmp_path / 'config.json'))
    webapp.running = False
    webapp.auto_play_expected_fen = None
    webapp.auto_play_expected_board = None
    webapp.auto_play_expected_side = None
    webapp.latest_result = None
    webapp.latest_arrow = None
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None
    webapp.metrics.reset()
    _FakeEmulator.index = 0


def test_analysis_loop_triggers_rule_variation_after_three_long_check_cycles(
        tmp_path, monkeypatch):
    """自动下棋长将循环三次：第 4 次到达同一局面才请求非将军候选。"""
    _setup_variation_web(tmp_path)
    a = _expand(LONG_CHECK_A)
    b = _expand(LONG_CHECK_B)
    boards = [a, b]
    sequence = [0, 1, 0, 1, 0, 1, 0]
    frames = []
    for index in range(len(sequence)):
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        frame[0, 0] = (index + 1, index + 1, index + 1)
        frames.append(frame)

    emulator = _FakeEmulator(frames)
    monkeypatch.setattr(webapp, 'emulator_capture', emulator)
    clicks = []
    monkeypatch.setattr(webapp, 'auto_player', EmulatorAutoPlayer(
        click_delay=0, clicker=lambda x, y: clicks.append((x, y)),
        sleeper=lambda _: None))

    class _Analyzer:
        def __init__(self):
            self.prepare_calls = 0
            self.finish_calls = []

        def prepare_analysis(self, frame):
            index = int(frame[0, 0, 0]) - 1
            self.prepare_calls += 1
            return _prepared(boards[sequence[index]])

        def finish_analysis(self, prepared, think_time=2000,
                            progress_callback=None, **kwargs):
            self.finish_calls.append(dict(kwargs))
            result = dict(prepared)
            is_variation = kwargs.get('rule_variation') == 'long_check'
            original_best = ('d8e8' if prepared['fen'] == board_to_fen(a)
                             else 'e8d8')
            result.update({
                'best_move': 'd8c8' if is_variation else original_best,
                'score': 0.4,
                'arrow': _arrow(),
                'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.01},
            })
            if is_variation:
                result['variation'] = {
                    'triggered': True,
                    'rule': 'long_check',
                    'alternative_found': True,
                    'original_best_move': original_best,
                    'selected_move': 'd8c8',
                }
            return result

    analyzer = _Analyzer()
    monkeypatch.setattr(webapp, 'analyzer', analyzer)
    monkeypatch.setattr(webapp, '_auto_play_result_still_current',
                        lambda result: (True, ''))
    monkeypatch.setattr(webapp.socketio, 'emit',
                        lambda name, payload=None: None)
    webapp.running = True
    sleeps = []

    def stop_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= len(sequence):
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    assert analyzer.prepare_calls == 7
    assert len(analyzer.finish_calls) == 7
    for index, kwargs in enumerate(analyzer.finish_calls):
        if index == 6:
            assert kwargs['multipv'] == 4
            assert kwargs['rule_variation'] == 'long_check'
        else:
            assert 'multipv' not in kwargs
            assert 'rule_variation' not in kwargs
    # 第一次只是当前残局；每次点击和对手一步都补齐后，引擎看到完整循环。
    assert 'move_history' not in analyzer.finish_calls[0]
    assert analyzer.finish_calls[1]['move_history']['moves'] == [
        'd8e8', 'e9d9']
    assert analyzer.finish_calls[6]['move_history']['moves'] == [
        'd8e8', 'e9d9', 'e8d8', 'd9e9',
        'd8e8', 'e9d9', 'e8d8', 'd9e9',
        'd8e8', 'e9d9', 'e8d8', 'd9e9',
    ]
    assert analyzer.finish_calls[1]['move_history']['base_fen'] == (
        LONG_CHECK_A)
    assert len(clicks) == 14
    counters = webapp.metrics.snapshot()['counters']
    assert counters['variation_triggered'] == 1
    assert counters['variation_alternative_chosen'] == 1
    assert counters['variation_clicked'] == 1
    assert counters.get('variation_no_alternative', 0) == 0
    assert counters.get('game_history_used', 0) == 6
    assert counters.get('game_history_move_appended', 0) == 13
    assert counters.get('game_history_reset', 0) == 0
    assert webapp.variation_tracker.snapshot()['positions'] == 2
    assert webapp.variation_tracker.snapshot()['max_occurrence'] == 4
    assert webapp.variation_tracker.snapshot()['repeated_positions'] == 2
    assert webapp.variation_tracker.snapshot()['used_moves'] == 3
    assert webapp.variation_pause_reason == ''


def test_maybe_auto_play_pauses_without_alternative(tmp_path, monkeypatch):
    """无替代走法时只跳过点击并给出暂停说明，不消耗点击/预期局面。"""
    _setup_variation_web(tmp_path)
    initial = _expand(FEN_START)
    emulator = _FakeEmulator([np.zeros((16, 16, 3), dtype=np.uint8)])
    monkeypatch.setattr(webapp, 'emulator_capture', emulator)
    clicks = []
    monkeypatch.setattr(webapp, 'auto_player', EmulatorAutoPlayer(
        click_delay=0, clicker=lambda x, y: clicks.append((x, y)),
        sleeper=lambda _: None))
    result = _prepared(initial)
    result.update({
        'best_move': 'h2e2', 'arrow': _arrow(), 'score': 0.5,
        'variation': {'triggered': True, 'alternative_found': False,
                      'reason': 'no_alternative'},
    })
    assert webapp._maybe_auto_play(result, (100, 200)) is False
    assert clicks == []
    assert webapp.auto_play_expected_fen is None
    assert webapp.variation_pause_reason

    manual = _prepared(initial)
    manual.update({'best_move': 'h2e2', 'arrow': _arrow()})
    assert webapp._maybe_auto_play(manual, (100, 200)) is True
    assert clicks == [(110, 220), (130, 240)]
    assert webapp.variation_pause_reason == ''
