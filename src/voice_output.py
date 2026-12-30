"""语音播报文本生成

手机端 /voice 页面会把 serialize_result() 里的 voice_text 用浏览器
SpeechSynthesis 念出来（经蓝牙输出到眼镜扬声器）。
"""

from typing import Optional


def build_voice_text(result: Optional[dict]) -> Optional[str]:
    """把分析结果转成一句口语播报文本

    Args:
        result: 分析结果（含 best_move_cn / best_move / player_side）

    Returns:
        str | None: 例如 “红方，炮二平五”；没有走法时返回 None
    """
    if not isinstance(result, dict):
        return None

    move = result.get('best_move_cn') or result.get('best_move')
    if not move:
        return None

    side = result.get('player_side')
    if side == 'red':
        prefix = '红方'
    elif side == 'black':
        prefix = '黑方'
    else:
        prefix = ''

    text = f'{prefix}，{move}' if prefix else str(move)
    return text
