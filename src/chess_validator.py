import cv2
import numpy as np
import logging
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

# 棋子映射
CATEGORY_MAP = {
    '.': '.', 'x': 'x',
    '红帅': 'K', '红士': 'A', '红相': 'B', '红马': 'N', '红车': 'R', '红炮': 'C', '红兵': 'P',
    '黑将': 'k', '黑仕': 'a', '黑象': 'b', '黑傌': 'n', '黑車': 'r', '黑砲': 'c', '黑卒': 'p',
}
CATEGORY_MAP_REVERSE = {v: k for k, v in CATEGORY_MAP.items()}

# FEN 中允许出现的棋子字符
_FEN_PIECE_CHARS = {v for v in CATEGORY_MAP.values() if v not in ('.', 'x')}

# 九宫列
_PALACE_COLS = (3, 4, 5)

# 每个兵种每方的数量上限
_PIECE_LIMITS = {'A': 2, 'B': 2, 'N': 2, 'R': 2, 'C': 2, 'P': 5}


def _parse_fen_rows(fen: str):
    """把 FEN 棋盘部分解析为 10×9 字符矩阵；格式非法时抛 ValueError"""
    if not isinstance(fen, str) or not fen.strip():
        raise ValueError('FEN 为空')

    board_part = fen.strip().split(' ')[0]
    rows = board_part.split('/')
    if len(rows) != 10:
        raise ValueError(f'FEN 行数应为 10，实际 {len(rows)}')

    board = []
    for index, row in enumerate(rows):
        cells = []
        for ch in row:
            if ch.isdigit():
                count = int(ch)
                if count <= 0:
                    raise ValueError(f'FEN 第 {index} 行含非法数字')
                cells.extend(['.'] * count)
            elif ch in _FEN_PIECE_CHARS:
                cells.append(ch)
            else:
                raise ValueError(f'FEN 第 {index} 行含未知字符: {ch!r}')
        if len(cells) != 9:
            raise ValueError(f'FEN 第 {index} 行应为 9 列，实际 {len(cells)}')
        board.append(cells)
    return board


def validate_fen(fen: str) -> Tuple[bool, Optional[str]]:
    """校验检测得到的棋盘 FEN 是否基本合法（可提交引擎）

    检查项（不改变 FEN，只做判断）：
    - 10 行 × 9 列，仅含合法棋子字符与数字
    - 双将俱全且各只有一枚
    - 将帅不照面（同列且中间无棋子）
    - 帅/将与士/仕限制在九宫内；相/象不能过河
    - 兵/卒不能出现在己方底线/后方（红兵 0-6 行，黑卒 3-9 行）
    - 每个兵种数量不超过上限

    Args:
        fen: 棋盘 FEN（可带空格后的走子方等字段）

    Returns:
        tuple: (是否合法, 原因或 None)
    """
    try:
        board = _parse_fen_rows(fen)
    except ValueError as e:
        return False, str(e)

    for row_index, row in enumerate(board):
        for col, cell in enumerate(row):
            if cell == 'K':
                if not (7 <= row_index <= 9 and col in _PALACE_COLS):
                    return False, '红帅不在九宫内'
            elif cell == 'k':
                if not (0 <= row_index <= 2 and col in _PALACE_COLS):
                    return False, '黑将不在九宫内'
            elif cell in 'Aa':
                is_red = cell.isupper()
                rows_ok = (7 <= row_index <= 9) if is_red else (0 <= row_index <= 2)
                if not (rows_ok and col in _PALACE_COLS):
                    return False, '士/仕不在九宫内'
            elif cell in 'Bb':
                is_red = cell.isupper()
                if (is_red and row_index < 5) or ((not is_red) and row_index > 4):
                    return False, '相/象不能过河'
            elif cell == 'P':
                if row_index > 6:
                    return False, f'红兵出现在非法行: 第 {row_index} 行'
            elif cell == 'p':
                if row_index < 3:
                    return False, f'黑卒出现在非法行: 第 {row_index} 行'

    flat = [c for row in board for c in row]
    red_kings = flat.count('K')
    black_kings = flat.count('k')
    if red_kings != 1 or black_kings != 1:
        return False, f'双将不俱全（红帅 {red_kings}，黑将 {black_kings}）'

    red_pos = [(r, c) for r, row in enumerate(board) for c, ch in enumerate(row) if ch == 'K'][0]
    black_pos = [(r, c) for r, row in enumerate(board) for c, ch in enumerate(row) if ch == 'k'][0]
    if red_pos[1] == black_pos[1]:
        col = red_pos[1]
        low, high = sorted((red_pos[0], black_pos[0]))
        if all(board[r][col] == '.' for r in range(low + 1, high)):
            return False, '将帅照面'

    for piece, limit in _PIECE_LIMITS.items():
        for char in (piece, piece.lower()):
            count = flat.count(char)
            if count > limit:
                return False, f'棋子数量超限: {char} × {count}'

    return True, None

class ChessboardValidator:
    """棋盘校验器：只检测，不修改"""

    def __init__(self):
        """初始化（无开关，纯逻辑）"""
        pass

    def validate_per_cell_red(self, transformed_board, layout_2d, scores):
        hsv = cv2.cvtColor(transformed_board, cv2.COLOR_BGR2HSV)

        # 红色掩码
        lower_red1, upper_red1 = np.array([0, 50, 50]), np.array([10, 255, 255])
        lower_red2, upper_red2 = np.array([160, 50, 50]), np.array([180, 255, 255])
        red_mask = cv2.inRange(hsv, lower_red1, upper_red1) + \
                   cv2.inRange(hsv, lower_red2, upper_red2)

        kernel = np.ones((3, 3), np.uint8)
        red_mask = cv2.morphologyEx(red_mask, cv2.MORPH_OPEN, kernel)

        board_h, board_w = transformed_board.shape[:2]
        cell_h, cell_w = board_h // 10, board_w // 9

        recommend_flip = []

        for i in range(10):
            for j in range(9):
                piece = layout_2d[i][j]
                if piece not in CATEGORY_MAP or piece in ['.', 'x']:
                    continue

                # 提取格子区域
                y1, y2 = i * cell_h, (i + 1) * cell_h
                x1, x2 = j * cell_w, (j + 1) * cell_w
                cell_mask = red_mask[y1:y2, x1:x2]

                # 【补充定义】格子总像素
                total_pixels = cell_h * cell_w

                # 计算中心区域（50%中心）
                margin = 0.25
                cy1, cy2 = int(cell_h * margin), int(cell_h * (1 - margin))
                cx1, cx2 = int(cell_w * margin), int(cell_w * (1 - margin))
                center_mask = cell_mask[cy1:cy2, cx1:cx2]

                center_pixels = (cy2 - cy1) * (cx2 - cx1)
                center_red = cv2.countNonZero(center_mask)
                total_red = cv2.countNonZero(cell_mask)

                center_ratio = center_red / center_pixels
                edge_red = total_red - center_red
                edge_pixels = total_pixels - center_pixels
                edge_ratio = edge_red / edge_pixels if edge_pixels > 0 else 0

                # 调试输出（临时添加，方便你观察）
                if piece.startswith('红') or piece.startswith('黑'):
                    logger.debug(f"[{i},{j}] {piece}: 中心{center_ratio:.1%} 边缘{edge_ratio:.1%}")

                is_home_row = (i >= 8) or (i <= 1)

                if piece.startswith('红'):
                    # 底线需要边缘红色>10%才认为是污染，中场只需>5%
                    edge_threshold = 0.10 if is_home_row else 0.05

                    if center_ratio < 0.02 and edge_ratio > edge_threshold:
                        short = CATEGORY_MAP[piece]
                        target = CATEGORY_MAP_REVERSE[short.lower()]
                        recommend_flip.append({
                            'pos': (i, j), 'from': piece, 'to': target,
                            'reason': f'颜色污染(行{i}):中心{center_ratio:.1%} 边缘{edge_ratio:.1%}'
                        })

                elif piece.startswith('黑'):
                    # 黑子深入敌阵的判断（通常在中场，底线很少出现黑子标成红子的情况）
                    if center_ratio > 0.08:
                        # 如果是底线黑子中心有红，可能是误识别，谨慎处理
                        if is_home_row and scores[i][j] > 0.7:
                            continue  # 高置信度底线黑子不翻转

                        short = CATEGORY_MAP[piece]
                        target = CATEGORY_MAP_REVERSE[short.upper()]
                        recommend_flip.append({
                            'pos': (i, j), 'from': piece, 'to': target,
                            'reason': f'深入敌阵:中心{center_ratio:.1%}'
                        })

        if recommend_flip:
            logger.info(f"🎯 检测到 {len(recommend_flip)} 个颜色不匹配")
            for f in recommend_flip:
                logger.info(f"   [{f['pos']}] {f['from']} -> {f['to']} | {f['reason']}")

        return {
            'recommend_flip': recommend_flip,
            'overall_confidence': 0.8 if recommend_flip else 1.0
        }

    def _create_flip(self, piece, i, j):
        """辅助函数：生成翻转记录，使用查表法处理异体字"""
        short = CATEGORY_MAP[piece]
        if piece.startswith('红'):
            target_short = short.lower()
        else:
            target_short = short.upper()
        target_piece = CATEGORY_MAP_REVERSE[target_short]

        return {
            'pos': (i, j),
            'from': piece,
            'to': target_piece
        }