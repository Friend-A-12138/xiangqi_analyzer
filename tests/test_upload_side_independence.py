"""R09 回归：独立上传按本图判断执子，不污染视频防抖，请求固定使用 prepared 执子"""
import web.app as webapp
from web.app import serialize_result
from src.chess_analyzer import XiangqiAnalyzer
from src.side_inference import AUTO_WINDOW, SideStabilizer
import src.chess_analyzer as module

FEN = 'rnbakabnr/9/.c.....c./p.p.p.p.p/9/9/P.P.P.P.P/.C.....C./9/RNBAKABNR'


def _expand(fen):
    board = []
    for row in fen.split('/'):
        cells = []
        for ch in row:
            if ch.isdigit():
                cells.extend(['.'] * int(ch))
            else:
                cells.append(ch)
        board.append(cells)
    return board


def _auto_analyzer():
    analyzer = object.__new__(XiangqiAnalyzer)
    analyzer.player_side = 'auto'
    analyzer._effective_side = None
    analyzer._side_stabilizer = SideStabilizer(AUTO_WINDOW)
    return analyzer


class _StubEngine:
    def __init__(self):
        self.calls = []

    def get_best_move(self, fen, think_time=2000, depth=None, side_to_move=None,
                      progress_callback=None):
        self.calls.append({
            'fen': fen,
            'think_time': think_time,
            'side_to_move': side_to_move,
        })
        return {'best_move': 'h2e2', 'score': 0.42, 'error': None}


def test_independent_images_use_own_side_and_do_not_pollute_video(monkeypatch):
    """4 张独立图的几何推断 red/black/black/black，视频之后仍重新防抖"""
    inferred = iter(['red', 'black', 'black', 'black',
                     'black', 'red', 'red', 'red'])
    monkeypatch.setattr(module, 'infer_user_side_from_geometry',
                        lambda *args, **kwargs: next(inferred))
    analyzer = _auto_analyzer()

    independent = [
        analyzer._resolve_player_side({}, [], use_side_history=False)
        for _ in range(4)
    ]

    assert independent == ['red', 'black', 'black', 'black']
    assert analyzer._side_stabilizer.side is None
    assert analyzer._side_stabilizer.count == 0
    assert analyzer._effective_side is None

    # 随后进入连续视频：首帧立即生效，切换到另一方仍需 AUTO_WINDOW 帧
    assert analyzer._resolve_player_side({}, []) == 'black'
    assert analyzer._resolve_player_side({}, []) == 'black'
    assert analyzer._resolve_player_side({}, []) == 'black'
    assert analyzer._resolve_player_side({}, []) == 'red'


def test_finish_analysis_uses_prepared_side_for_engine_notation_and_voice():
    """prepare 红方后共享状态已被改成黑方，完成旧请求仍按红方搜索/记谱/播报"""
    analyzer = object.__new__(XiangqiAnalyzer)
    analyzer.player_side = 'auto'
    analyzer._effective_side = 'black'   # 模拟其他请求已把共享状态切到黑方
    analyzer.engine = _StubEngine()

    prepared = {
        'fen': FEN,
        'board': _expand(FEN),
        'player_side': 'red',
        'player_side_mode': 'auto',
        'keypoints': None,
        'board_corners': None,
        'timings': {},
    }

    result = analyzer.finish_analysis(prepared, think_time=100)

    assert analyzer.engine.calls == [{
        'fen': FEN, 'think_time': 100, 'side_to_move': 'w'}]
    assert result['player_side'] == 'red'
    assert result['best_move'] == 'h2e2'
    assert result['best_move_cn'] == '炮二平五'
    assert serialize_result(result)['voice_text'] == '红方，炮二平五'


def test_analyze_image_disables_video_side_history():
    """独立图片入口显式关闭连续帧执子历史"""
    analyzer = object.__new__(XiangqiAnalyzer)
    seen = {}

    def fake_prepare(image, use_side_history=True):
        seen['prepare_history'] = use_side_history
        return {'fen': FEN, 'board': _expand(FEN), 'player_side': 'red'}

    def fake_finish(prepared, think_time=2000, progress_callback=None):
        seen['think_time'] = think_time
        return {'ok': True}

    analyzer.prepare_analysis = fake_prepare
    analyzer.finish_analysis = fake_finish

    assert analyzer.analyze_image(object(), think_time=123) == {'ok': True}
    assert seen == {'prepare_history': False, 'think_time': 123}


class _ResetAnalyzer:
    def __init__(self):
        self.resets = 0

    def reset_side_tracking(self):
        self.resets += 1


def test_start_analysis_resets_side_history(tmp_path, monkeypatch):
    """重新开始实时分析时丢弃上一轮连续视频的执子防抖历史"""
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({'engine_path': 'x'}, config_file_path=str(tmp_path / 'config.json'))
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})

    analyzer = _ResetAnalyzer()
    monkeypatch.setattr(webapp, 'get_analyzer', lambda: (analyzer, None))
    monkeypatch.setattr(webapp, 'capture_loop', lambda: None)
    monkeypatch.setattr(webapp, 'analysis_loop', lambda: None)
    webapp.running = False

    response = client.post('/api/start')

    assert response.status_code == 200
    assert analyzer.resets == 1
    client.post('/api/stop')
    webapp.running = False
