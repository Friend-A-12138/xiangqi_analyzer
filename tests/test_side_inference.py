"""auto 执子推断（原图几何）与迟滞稳定器单元测试"""
from src.side_inference import (AUTO_WINDOW, SideStabilizer,
                                infer_user_side_from_geometry)

# 棋盘图中的四角（ccr 默认 450x500 变换图）
SQUARE_CORNERS = [[50.0, 50.0], [400.0, 50.0], [50.0, 450.0], [400.0, 450.0]]

# 原图与规范棋盘同向：红方在屏幕下方
KEYPOINTS_RED_BOTTOM = [[50.0, 50.0], [400.0, 50.0], [50.0, 450.0], [400.0, 450.0]]

# 原图旋转 180°：规范棋盘的左上角落在原图右下角 → 黑方在屏幕下方
KEYPOINTS_BLACK_BOTTOM = [[400.0, 450.0], [50.0, 450.0], [400.0, 50.0], [50.0, 50.0]]

START_LAYOUT = [
    'rnbakabnr',
    '.........',
    '.c.....c.',
    'p.p.p.p.p',
    '.........',
    '.........',
    'P.P.P.P.P',
    '.C.....C.',
    '.........',
    'RNBAKABNR',
]


def start_board():
    """FEN 顺序（红方在下）的初始棋盘"""
    return [list(row) for row in START_LAYOUT]


def test_red_king_bottom_infers_red():
    """红帅投影在原图下方 → 用户执红"""
    assert infer_user_side_from_geometry(
        start_board(), KEYPOINTS_RED_BOTTOM, SQUARE_CORNERS) == 'red'


def test_red_king_top_infers_black():
    """原图旋转 180° 后红帅投影在上方 → 用户执黑"""
    assert infer_user_side_from_geometry(
        start_board(), KEYPOINTS_BLACK_BOTTOM, SQUARE_CORNERS) == 'black'


def test_missing_kings_falls_back_to_all_pieces():
    """一方将/帅被遮挡时，用双方棋子投影 y 的中位数比较"""
    board = start_board()
    board[9][4] = '.'   # 红帅缺失
    board[0][4] = '.'   # 黑将缺失

    assert infer_user_side_from_geometry(
        board, KEYPOINTS_RED_BOTTOM, SQUARE_CORNERS) == 'red'
    assert infer_user_side_from_geometry(
        board, KEYPOINTS_BLACK_BOTTOM, SQUARE_CORNERS) == 'black'


def test_only_red_king_visible_still_works():
    """只有红帅可见时也可用棋子中位 y 判断"""
    board = start_board()
    board[0][4] = '.'   # 黑将缺失

    assert infer_user_side_from_geometry(
        board, KEYPOINTS_RED_BOTTOM, SQUARE_CORNERS) == 'red'
    assert infer_user_side_from_geometry(
        board, KEYPOINTS_BLACK_BOTTOM, SQUARE_CORNERS) == 'black'


def test_occluded_cells_are_ignored():
    """遮挡 x 不参与推断（不能被当成黑方棋子）"""
    board = start_board()
    for row in range(10):
        for col in range(9):
            if board[row][col] in ('K', 'k'):
                continue
            board[row][col] = 'x'

    # 只剩将帅时仍按将帅上下判断
    assert infer_user_side_from_geometry(
        board, KEYPOINTS_RED_BOTTOM, SQUARE_CORNERS) == 'red'
    assert infer_user_side_from_geometry(
        board, KEYPOINTS_BLACK_BOTTOM, SQUARE_CORNERS) == 'black'


def test_absent_or_invalid_geometry_returns_none():
    """缺少几何、空棋盘、退化坐标 → None（不得猜测）"""
    assert infer_user_side_from_geometry(
        start_board(), None, SQUARE_CORNERS) is None
    assert infer_user_side_from_geometry(
        start_board(), KEYPOINTS_RED_BOTTOM, None) is None

    empty = [['.'] * 9 for _ in range(10)]
    assert infer_user_side_from_geometry(
        empty, KEYPOINTS_RED_BOTTOM, SQUARE_CORNERS) is None

    degenerate = [[100.0, 100.0]] * 4
    assert infer_user_side_from_geometry(
        start_board(), degenerate, SQUARE_CORNERS) is None


# ---------------------------------------------------------------------------
# 迟滞稳定器
# ---------------------------------------------------------------------------

def test_stabilizer_first_frame_applies_immediately():
    """尚无生效执子时，首帧有效推断立即生效"""
    assert SideStabilizer().update('black') == 'black'
    assert SideStabilizer().update('red') == 'red'


def test_stabilizer_alternating_frames_do_not_switch():
    """交替帧（red/black 抖动）不切换朝向"""
    stabilizer = SideStabilizer()
    assert stabilizer.update('red') == 'red'

    for inferred in ['black', 'red', 'black', 'red', 'black', 'red']:
        assert stabilizer.update(inferred) == 'red'

    assert stabilizer.side == 'red'
    assert stabilizer.count == 0


def test_stabilizer_alternating_black_start_does_not_switch():
    """从执黑开始交替帧同样不切换"""
    stabilizer = SideStabilizer()
    assert stabilizer.update('black') == 'black'

    for inferred in ['red', 'black', 'red', 'black']:
        assert stabilizer.update(inferred) == 'black'


def test_stabilizer_switches_after_three_consecutive_frames():
    """连续 3 帧推断一致才切换"""
    stabilizer = SideStabilizer()
    assert stabilizer.update('red') == 'red'

    assert stabilizer.update('black') == 'red'    # 1/3
    assert stabilizer.update('black') == 'red'    # 2/3
    assert stabilizer.update('black') == 'black'  # 3/3 → 切换
    assert stabilizer.count == 0


def test_stabilizer_switches_back_after_three_consecutive_frames():
    """切回另一方向同样需要连续 3 帧"""
    stabilizer = SideStabilizer()
    stabilizer.update('red')
    for _ in range(3):
        assert stabilizer.update('black') == ('black' if _ == 2 else 'red')

    assert stabilizer.update('red') == 'black'
    assert stabilizer.update('red') == 'black'
    assert stabilizer.update('red') == 'red'


def test_stabilizer_interrupt_resets_candidate_count():
    """中途出现一帧不同推断 → 候选计数清零重来"""
    stabilizer = SideStabilizer()
    stabilizer.update('red')

    stabilizer.update('black')   # 1
    stabilizer.update('black')   # 2
    assert stabilizer.update('red') == 'red'
    assert stabilizer.count == 0

    assert stabilizer.update('black') == 'red'    # 重新从 1 开始
    assert stabilizer.count == 1
    assert stabilizer.update('black') == 'red'    # 2
    assert stabilizer.update('black') == 'black'  # 3 → 切换


def test_stabilizer_none_frames_do_not_change_state():
    """无有效几何（None）不参与计数、不打断候选"""
    stabilizer = SideStabilizer()
    assert stabilizer.update(None) is None

    stabilizer.update('red')
    stabilizer.update('black')
    assert stabilizer.update(None) == 'red'
    assert stabilizer.count == 1

    assert stabilizer.update('black') == 'red'
    assert stabilizer.update('black') == 'black'


def test_stabilizer_custom_window_and_reset():
    """window 可配置；reset 清空所有状态"""
    stabilizer = SideStabilizer(window=2)
    stabilizer.update('red')
    assert stabilizer.update('black') == 'red'
    assert stabilizer.update('black') == 'black'

    stabilizer.reset()
    assert stabilizer.side is None and stabilizer.count == 0
    assert stabilizer.update('red') == 'red'

    assert AUTO_WINDOW == 3
    assert SideStabilizer().window == 3
