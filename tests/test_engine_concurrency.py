"""R05 回归：实时分析与上传共用引擎时，UCI 交互必须串行、结果不能互换"""
import threading
import time

import pytest

import src.chess_analyzer as module
from src.chess_analyzer import PikafishEngine, XiangqiAnalyzer

FEN_A = '4k4/9/9/9/9/9/9/9/9/3K5'
FEN_B = '3k5/9/9/9/9/9/9/9/9/4K4'


class _FakeStdout:
    def __init__(self, process):
        self.process = process
        self._lines = []
        self._condition = threading.Condition()

    def feed(self, *lines):
        with self._condition:
            self._lines.extend(lines)
            self._condition.notify_all()

    def readline(self):
        with self._condition:
            while not self._lines:
                self._condition.wait(timeout=0.05)
                if not self._lines:
                    return ''
            line = self._lines.pop(0)
        if line.startswith('bestmove h2e2'):
            self.process.first_bestmove_read.set()
        return line + '\n'


class _FakeStdin:
    def __init__(self, process):
        self.process = process
        self.commands = []
        self._current_fen = None
        self._go_count = 0
        self._lock = threading.Lock()

    def write(self, text):
        command = text.strip()
        go_number = None
        fen = None
        with self._lock:
            self.commands.append(command)
            if command == 'uci':
                self.process.stdout.feed('id name Fake', 'uciok')
            elif command == 'isready':
                self.process.stdout.feed('readyok')
            elif command.startswith('position fen '):
                fen = command.split('position fen ', 1)[1].split(' ', 1)[0]
                self._current_fen = fen
                self.process.positions.append(fen)
                if fen == FEN_B:
                    self.process.second_position_before_first_result = (
                        not self.process.first_bestmove_read.is_set())
                    self.process.second_position.set()
            elif command.startswith('go'):
                self._go_count += 1
                go_number = self._go_count
                fen = self._current_fen
                if go_number == 1:
                    self.process.first_go.set()

        if go_number == 1:
            # 第一个搜索保持进行中，直到测试确认第二个请求确实在等待
            self.process.release_first.wait(timeout=8)
        if fen == FEN_A:
            self.process.stdout.feed(
                'info depth 10 score cp 42 pv h2e2 h9g7',
                'bestmove h2e2')
        elif fen == FEN_B:
            self.process.stdout.feed(
                'info depth 11 score cp -15 pv b2e2 b9c7',
                'bestmove b2e2')

    def flush(self):
        pass


class _BlockingProcess:
    def __init__(self):
        self.stdout = _FakeStdout(self)
        self.stdin = _FakeStdin(self)
        self.returncode = None
        self.positions = []
        self.first_go = threading.Event()
        self.release_first = threading.Event()
        self.second_position = threading.Event()
        self.first_bestmove_read = threading.Event()
        self.second_position_before_first_result = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        self.returncode = 0

    def kill(self):
        self.returncode = 0


def _make_engine(tmp_path, monkeypatch):
    engine_path = tmp_path / 'pikafish.exe'
    engine_path.write_bytes(b'fake')
    process = _BlockingProcess()
    monkeypatch.setattr(module.subprocess, 'Popen',
                        lambda *args, **kwargs: process)
    return PikafishEngine(str(engine_path)), process


def test_concurrent_searches_wait_and_keep_their_own_results(tmp_path, monkeypatch):
    """R05：第一个搜索未完成前，第二个请求不能写 position/go，结果和进度归属正确"""
    engine, process = _make_engine(tmp_path, monkeypatch)
    results = {}
    progress_a = []
    progress_b = []
    errors = []
    second_thread_started = threading.Event()

    def request_a():
        try:
            results['a'] = engine.get_best_move(
                FEN_A, think_time=10, side_to_move='w',
                progress_callback=progress_a.append)
        except Exception as exc:  # pragma: no cover - failure diagnostics
            errors.append(exc)

    def request_b():
        second_thread_started.set()
        try:
            results['b'] = engine.get_best_move(
                FEN_B, think_time=10, side_to_move='b',
                progress_callback=progress_b.append)
        except Exception as exc:  # pragma: no cover - failure diagnostics
            errors.append(exc)

    first = threading.Thread(target=request_a)
    first.start()
    assert process.first_go.wait(timeout=3), '第一个搜索未发出 go'

    second = threading.Thread(target=request_b)
    second.start()
    assert second_thread_started.wait(timeout=3)

    # 第一个搜索仍挂在 go 上；第二个请求必须等待，而不是抢先写 position。
    assert process.second_position.wait(timeout=0.3) is False
    process.release_first.set()

    first.join(timeout=6)
    second.join(timeout=6)
    assert not first.is_alive() and not second.is_alive()
    assert errors == []

    assert process.positions == [FEN_A, FEN_B]
    assert process.second_position_before_first_result is False
    assert results['a']['fen'] == FEN_A
    assert results['a']['best_move'] == 'h2e2'
    assert results['b']['fen'] == FEN_B
    assert results['b']['best_move'] == 'b2e2'

    assert [item.get('depth') for item in progress_a] == [10]
    assert [item.get('depth') for item in progress_b] == [11]
    assert progress_a[0]['score'] == 0.42
    assert progress_b[0]['score'] == -0.15


def test_concurrent_first_requests_create_only_one_engine(tmp_path, monkeypatch):
    """两个请求同时首次分析时只创建一个引擎进程"""
    created = []
    constructor_entered = threading.Event()
    release_constructor = threading.Event()

    class _SlowEngine:
        def __init__(self, engine_path, uci_options=None):
            created.append(self)
            constructor_entered.set()
            release_constructor.wait(timeout=3)

    monkeypatch.setattr(module, 'PikafishEngine', _SlowEngine)
    analyzer = object.__new__(XiangqiAnalyzer)
    analyzer.engine = None
    analyzer._engine_start_lock = threading.Lock()
    analyzer.engine_path = str(tmp_path / 'pikafish.exe')
    analyzer.uci_options = {}

    first = threading.Thread(target=analyzer._ensure_engine_started)
    first.start()
    assert constructor_entered.wait(timeout=3)

    second = threading.Thread(target=analyzer._ensure_engine_started)
    second.start()
    time.sleep(0.1)  # 让第二个线程有机会进入首次启动分支
    release_constructor.set()

    first.join(timeout=5)
    second.join(timeout=5)
    assert len(created) == 1
    assert analyzer.engine is created[0]
