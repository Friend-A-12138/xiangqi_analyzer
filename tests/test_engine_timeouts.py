"""R10 回归：引擎阻塞读取不再拖住超时，超时后停止搜索并隔离迟到响应"""
import queue
import threading
import time

import pytest

import src.chess_analyzer as module
from src.chess_analyzer import PikafishEngine

FEN_A = '4k4/9/9/9/9/9/9/9/9/3K5'
FEN_B = '3k5/9/9/9/9/9/9/9/9/4K4'
_EOF = object()


class _BlockingStdout:
    """模拟真实管道：无输出时阻塞 readline，而不是立即返回空串"""

    def __init__(self):
        self._lines = queue.Queue()
        self.closed = False

    def feed(self, *lines):
        for line in lines:
            self._lines.put(line)

    def close(self):
        if not self.closed:
            self.closed = True
            self._lines.put(_EOF)

    def readline(self):
        line = self._lines.get()
        if line is _EOF:
            raise EOFError
        return line + '\n'


class _FakeStdin:
    def __init__(self, process):
        self.process = process
        self.commands = []
        self.respond_isready = True
        self.auto_bestmove = False

    def write(self, text):
        command = text.strip()
        self.commands.append(command)
        if command == 'uci':
            self.process.stdout.feed('id name Fake', 'uciok')
        elif command == 'isready' and self.respond_isready:
            self.process.stdout.feed('readyok')
        elif command.startswith('go') and self.auto_bestmove:
            self.process.stdout.feed(
                'info depth 20 score cp 5 pv b2e2 h9g7',
                'bestmove b2e2')
        elif command == 'quit':
            self.process.stdout.close()
            self.process.returncode = 0

    def flush(self):
        pass


class _FakeProcess:
    def __init__(self):
        self.stdout = _BlockingStdout()
        self.stdin = _FakeStdin(self)
        self.returncode = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        self.returncode = 0
        self.stdout.close()

    def kill(self):
        self.returncode = 0
        self.stdout.close()


def _make_engine(tmp_path, monkeypatch, timeout=1):
    engine_path = tmp_path / 'pikafish.exe'
    engine_path.write_bytes(b'fake')
    process = _FakeProcess()
    monkeypatch.setattr(module.subprocess, 'Popen',
                        lambda *args, **kwargs: process)
    engine = PikafishEngine(str(engine_path), timeout=timeout)
    return engine, process


def test_wait_for_response_times_out_while_engine_is_alive(tmp_path, monkeypatch):
    """握手：写端 0.4 秒后才发 readyok，0.05 秒超时必须按期抛出"""
    engine, process = _make_engine(tmp_path, monkeypatch, timeout=1)
    late_sent = threading.Event()

    def send_late_readyok():
        time.sleep(0.4)
        process.stdout.feed('readyok')
        late_sent.set()

    sender = threading.Thread(target=send_late_readyok, daemon=True)
    sender.start()
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        engine._wait_for_response('readyok', max_time=0.05)
    elapsed = time.monotonic() - start

    assert elapsed < 0.25
    assert late_sent.is_set() is False
    sender.join(timeout=1)
    assert late_sent.is_set()
    engine.quit()


def test_search_timeout_returns_promptly_stops_and_isolates_late_bestmove(
        tmp_path, monkeypatch):
    """搜索：引擎沉默时按期返回 timeout；stop 后迟到的 bestmove 不污染下一次请求"""
    engine, process = _make_engine(tmp_path, monkeypatch, timeout=0.1)
    process.stdin.auto_bestmove = False

    start = time.monotonic()
    first = engine.get_best_move(FEN_A, think_time=10, side_to_move='w')
    elapsed = time.monotonic() - start

    assert first['error'] == 'timeout'
    assert elapsed < 0.4
    assert 'stop' in process.stdin.commands

    # 模拟停止/超时之后才迟到的上一局搜索输出
    process.stdout.feed(
        'info depth 99 score cp 999 pv h2e2',
        'bestmove h2e2')

    process.stdin.auto_bestmove = True
    second = engine.get_best_move(FEN_B, think_time=10, side_to_move='b')

    assert second.get('error') is None
    assert second['fen'] == FEN_B
    assert second['best_move'] == 'b2e2'
    assert all('h2e2' not in line for line in second['responses'])
    engine.quit()
