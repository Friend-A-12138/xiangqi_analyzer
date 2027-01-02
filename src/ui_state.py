"""对局界面状态识别：结算/结果页、3D 结算、断线、阻塞弹窗。

实时分析循环在提交引擎前、自动下棋在点击前都会调用这里的检测：

- 专用模板：用少量不含用户信息的界面截图区域做多尺度模板匹配；
- 通用遮罩：检测位于画面中央、面积较大且接近矩形的面板（弹窗、菜单、
  结算画面等），仅用于模拟器/桌面屏幕等 UI 输入，作为未内置模板的阻塞
  界面兜底。RTMP/眼镜 stream 输入不启用该启发式：眼镜可能拍摄实物棋盘，
  棋盘本身也是中央矩形，启用会把棋盘误判成弹窗；stream 仍保留固定模板和
  ``blocking_*.png`` 扩展模板；
- 未命中时返回 ``playing``，不影响正常对局。

模板放在 ``assets/ui_templates``；可以按 ``blocking_*.png`` 增加自定义阻塞
弹窗模板，无需改代码（详细说明见该目录的 README）。
"""
from dataclasses import dataclass
import json
import logging
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TEMPLATE_DIR = PROJECT_ROOT / 'assets' / 'ui_templates'
REFERENCE_WIDTH = 765
MATCH_WIDTH = 382
# 输入帧会按宽度归一化到参考比例，模板只需一个尺度；正常对局帧的
# 9 次 matchTemplate 因此降为 3 次（382 宽匹配约 30ms 含遮罩检测）。
DEFAULT_SCALES = (1.0,)

STATE_LABELS = {
    'playing': '对局中',
    'result': '结算/结果页',
    'settlement': '3D 结算动画',
    'disconnect': '断线/对局结束提示',
    'blocking': '弹窗/非对局界面',
}

_PREFIX_STATES = (
    ('result_', 'result'),
    ('settlement_', 'settlement'),
    ('disconnect_', 'disconnect'),
    ('blocking_', 'blocking'),
)


def should_check_generic_overlay(source_type) -> bool:
    """是否对该输入源启用通用居中面板遮罩。

    通用遮罩依赖“中央大矩形近似 UI 面板”的假设，对真实相机画面不成立：
    眼镜 RTMP 中的实物棋盘/折叠棋盘也经常是中央矩形，会被误判为阻塞弹窗。
    因此 stream 输入只保留固定/扩展模板匹配，模板仍能识别结算页、3D 结算、
    断线和 ``blocking_*.png`` 弹窗；模拟器、屏幕等 UI 输入继续使用兜底遮罩。
    """
    return str(source_type or '').strip().lower() != 'stream'

# 通用遮罩检测参数（在 765 宽参考画面上）
_OVERLAY_MIN_AREA_RATIO = 0.025
_OVERLAY_MAX_AREA_RATIO = 0.30
_OVERLAY_MIN_RECTANGULARITY = 0.72
_OVERLAY_ASPECT_RANGE = (1.15, 3.2)
_OVERLAY_CENTER_X = (0.28, 0.72)
_OVERLAY_CENTER_Y = (0.15, 0.85)
_OVERLAY_MIN_WIDTH = 100
_OVERLAY_MIN_HEIGHT = 60


@dataclass(frozen=True)
class UiState:
    """一次界面识别结果。"""

    state: str = 'playing'
    label: str = STATE_LABELS['playing']
    confidence: float = 0.0
    matched: Optional[str] = None

    @property
    def blocked(self) -> bool:
        """是否为非对局/阻塞状态（需要暂停引擎提交和自动点击）。"""
        return self.state != 'playing'

    def to_dict(self) -> dict:
        return {
            'state': self.state,
            'label': self.label,
            'blocked': self.blocked,
            'confidence': round(float(self.confidence), 4),
            'matched': self.matched,
        }


def _normalize_gray(frame) -> Optional[np.ndarray]:
    """把输入帧转为 765 宽参考灰度图；无效帧返回 None。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
        return None
    try:
        if frame.ndim == 2:
            gray = frame
        elif frame.ndim == 3 and frame.shape[2] == 1:
            gray = frame[:, :, 0]
        elif frame.ndim == 3 and frame.shape[2] == 3:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        elif frame.ndim == 3 and frame.shape[2] == 4:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGRA2GRAY)
        else:
            return None
        if gray.dtype != np.uint8:
            gray = np.clip(gray, 0, 255).astype(np.uint8)
        height, width = gray.shape[:2]
        if width <= 0 or height <= 0:
            return None
        if width != REFERENCE_WIDTH:
            new_height = max(1, int(round(height * REFERENCE_WIDTH / width)))
            interp = cv2.INTER_AREA if width > REFERENCE_WIDTH else cv2.INTER_LINEAR
            gray = cv2.resize(gray, (REFERENCE_WIDTH, new_height),
                              interpolation=interp)
        return gray
    except Exception:
        return None


class UiStateDetector:
    """识别对局中 / 结算 / 阻塞界面。"""

    def __init__(self, template_dir=None, *, enabled: bool = True,
                 overlay_check: bool = True,
                 scales: Sequence[float] = DEFAULT_SCALES):
        self.template_dir = Path(template_dir) if template_dir else DEFAULT_TEMPLATE_DIR
        self.enabled = bool(enabled)
        self.overlay_check = bool(overlay_check)
        self.scales = tuple(sorted(
            {float(scale) for scale in scales if float(scale) > 0},
            key=lambda value: abs(value - 1.0)))
        self._templates = self._load_templates() if self.enabled else []

    def _load_templates(self) -> List[dict]:
        """读取模板清单，并自动发现 blocking_*.png 扩展模板。"""
        templates: List[dict] = []
        if not self.template_dir.exists():
            return templates

        manifest_entries: List[dict] = []
        manifest_file = self.template_dir / 'manifest.json'
        if manifest_file.exists():
            try:
                raw = json.loads(manifest_file.read_text(encoding='utf-8'))
                if isinstance(raw, list):
                    manifest_entries = [item for item in raw if isinstance(item, dict)]
            except Exception as exc:
                logger.warning(f"界面模板清单读取失败: {exc}")

        seen_files = set()
        for entry in manifest_entries:
            name = str(entry.get('file') or '').strip()
            if not name or name in seen_files:
                continue
            seen_files.add(name)
            state = entry.get('state')
            if state not in ('result', 'settlement', 'disconnect', 'blocking'):
                state = 'blocking'
            templates.append({
                'file': name,
                'state': state,
                'label': str(entry.get('label') or STATE_LABELS[state]),
                'threshold': float(entry.get('threshold', 0.82)),
            })

        # 约定：放在模板目录里的 blocking_*.png 会自动作为阻塞界面模板。
        for path in sorted(self.template_dir.glob('blocking_*.png')):
            if path.name in seen_files:
                continue
            templates.append({
                'file': path.name,
                'state': 'blocking',
                'label': STATE_LABELS['blocking'],
                'threshold': 0.82,
            })
            seen_files.add(path.name)

        loaded: List[dict] = []
        for entry in templates:
            path = self.template_dir / entry['file']
            image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
            if image is None or image.size == 0:
                logger.warning(f"界面模板无法读取，已忽略: {path}")
                continue
            entry = dict(entry)
            entry['image'] = image
            match_factor = MATCH_WIDTH / float(REFERENCE_WIDTH)
            match_base = cv2.resize(
                image,
                (max(1, int(round(image.shape[1] * match_factor))),
                 max(1, int(round(image.shape[0] * match_factor)))),
                interpolation=cv2.INTER_AREA)
            entry['scaled'] = []
            for scale in self.scales:
                scaled = match_base
                if scale != 1.0:
                    scaled = cv2.resize(
                        match_base, None, fx=scale, fy=scale,
                        interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
                entry['scaled'].append(scaled)
            loaded.append(entry)
        return loaded

    def _match_templates(self, gray: np.ndarray) -> Optional[UiState]:
        for template in self._templates:
            for scale, image in zip(self.scales, template['scaled']):
                h, w = image.shape[:2]
                if h > gray.shape[0] or w > gray.shape[1]:
                    continue
                try:
                    score = float(cv2.matchTemplate(
                        gray, image, cv2.TM_CCOEFF_NORMED).max())
                except cv2.error:
                    continue
                if not np.isfinite(score):
                    continue
                threshold = template['threshold']
                if score >= threshold:
                    state = UiState(
                        state=template['state'],
                        label=template['label'],
                        confidence=score,
                        matched=template['file'])
                    return state
        return None

    @staticmethod
    def _find_overlay(gray: np.ndarray) -> Optional[dict]:
        """寻找中央大矩形面板（弹窗/遮罩/非对局菜单）。"""
        height, width = gray.shape[:2]
        if height < 60 or width < 100:
            return None
        blurred = cv2.GaussianBlur(gray, (3, 3), 0)
        edges = cv2.Canny(blurred, 40, 120)
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
        edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel, iterations=2)
        contours, _ = cv2.findContours(edges, cv2.RETR_LIST,
                                       cv2.CHAIN_APPROX_SIMPLE)
        frame_area = float(height * width)
        for contour in contours:
            x, y, bw, bh = cv2.boundingRect(contour)
            if bw < _OVERLAY_MIN_WIDTH or bh < _OVERLAY_MIN_HEIGHT:
                continue
            if x <= 3 or y <= 3 or x + bw >= width - 3 or y + bh >= height - 3:
                continue
            contour_area = cv2.contourArea(contour)
            if contour_area <= 0:
                continue
            rectangularity = contour_area / float(bw * bh)
            aspect = max(bw, bh) / float(min(bw, bh))
            center_x = (x + bw / 2.0) / width
            center_y = (y + bh / 2.0) / height
            area_ratio = (bw * bh) / frame_area
            if rectangularity < _OVERLAY_MIN_RECTANGULARITY:
                continue
            if not (_OVERLAY_ASPECT_RANGE[0] <= aspect <= _OVERLAY_ASPECT_RANGE[1]):
                continue
            if not (_OVERLAY_CENTER_X[0] <= center_x <= _OVERLAY_CENTER_X[1]):
                continue
            if not (_OVERLAY_CENTER_Y[0] <= center_y <= _OVERLAY_CENTER_Y[1]):
                continue
            if not (_OVERLAY_MIN_AREA_RATIO <= area_ratio <= _OVERLAY_MAX_AREA_RATIO):
                continue
            return {
                'bbox': [int(x), int(y), int(bw), int(bh)],
                'area_ratio': area_ratio,
                'rectangularity': rectangularity,
                'aspect': aspect,
            }
        return None

    def detect(self, frame, overlay_check: Optional[bool] = None) -> UiState:
        """识别一帧的界面状态；未命中时返回 playing。

        Args:
            frame: BGR/灰度输入帧
            overlay_check: 仅本次调用是否启用通用居中面板兜底；None 表示使用
                实例的 ``overlay_check``。实时循环按输入源传入，
                ``stream`` 为 False（只做模板），其它 UI 输入为 True。
        """
        if not self.enabled:
            return UiState()
        gray = _normalize_gray(frame)
        if gray is None:
            return UiState()
        # 空白/近似纯色画面没有可用于匹配的界面纹理，直接放行，
        # 避免测试和未就绪画面反复执行模板匹配。
        if float(gray.std()) < 2.0:
            return UiState()

        # 模板匹配在 382 宽灰度图上做，降低正常对局帧 9 次 matchTemplate
        # 的开销；遮罩检测仍在 765 宽图上做，保持面积/轮廓参数的稳定性。
        match_height = max(1, int(round(
            gray.shape[0] * MATCH_WIDTH / float(gray.shape[1]))))
        match_gray = cv2.resize(
            gray, (MATCH_WIDTH, match_height), interpolation=cv2.INTER_AREA)
        matched = self._match_templates(match_gray)
        if matched is not None:
            return matched

        use_overlay = self.overlay_check if overlay_check is None else bool(
            overlay_check)
        if use_overlay:
            overlay = self._find_overlay(gray)
            if overlay is not None:
                # 置信度使用矩形度，诊断里可据此判断遮罩匹配质量
                return UiState(
                    state='blocking',
                    label=STATE_LABELS['blocking'],
                    confidence=overlay['rectangularity'],
                    matched='overlay')
        return UiState()

    @property
    def template_names(self) -> Tuple[str, ...]:
        return tuple(template['file'] for template in self._templates)
