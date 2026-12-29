"""图片读取工具：HEIC 兼容（可选 pillow-heif）+ EXIF 方向校正

- OpenCV 的 ``cv2.imdecode`` 不处理 EXIF Orientation，竖拍手机照片会旋转 90°；
  这里统一用 Pillow 读取并 ``ImageOps.exif_transpose`` 校正方向，再转成 BGR ndarray。
- HEIC/HEIF 需要可选依赖 pillow-heif（``pip install -r requirements-heic.txt``）；
  未安装时抛出带提示的 ImageDecodeError（提示用户转 JPEG），不会让服务崩溃。
"""

from io import BytesIO
from pathlib import Path
from typing import Union

import cv2
import numpy as np

_HEIF_REGISTERED = False

# ISO BMFF 中 HEIF 的常见 major brand
_HEIF_BRANDS = (b'heic', b'heix', b'hevc', b'hevx', b'mif1', b'msf1')


class ImageDecodeError(Exception):
    """图片无法解码（消息可直接展示给用户）"""


def heif_available() -> bool:
    """pillow-heif 是否已安装"""
    try:
        import pillow_heif  # noqa: F401
        return True
    except Exception:
        return False


def looks_like_heic(data: bytes) -> bool:
    """通过 ftyp brand 判断字节流是否是 HEIC/HEIF"""
    if not data or len(data) < 12:
        return False
    if data[4:8] != b'ftyp':
        return False
    return data[8:12].lower() in _HEIF_BRANDS


def _ensure_heif_registered() -> bool:
    """注册 pillow-heif 的 PIL opener（只做一次）"""
    global _HEIF_REGISTERED
    if _HEIF_REGISTERED:
        return True
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
        _HEIF_REGISTERED = True
        return True
    except Exception:
        return False


_HEIF_HINT = ('HEIC 图片需要可选依赖 pillow-heif：请执行 pip install -r requirements-heic.txt '
              '后重试，或把图片转换为 JPEG 再上传')


def _to_bgr(im) -> np.ndarray:
    """PIL Image → OpenCV BGR ndarray"""
    rgb = np.asarray(im.convert('RGB'))
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR).copy()


def _decode_with_pillow(im) -> np.ndarray:
    """按 EXIF Orientation 校正方向后转 BGR；校正失败则退回原图"""
    from PIL import ImageOps

    try:
        im = ImageOps.exif_transpose(im)
    except Exception:
        pass
    return _to_bgr(im)


def _decode_fallback_cv2(data: bytes):
    arr = np.frombuffer(data, np.uint8)
    return cv2.imdecode(arr, cv2.IMREAD_COLOR)


def decode_image_bytes(data: Union[bytes, bytearray]) -> np.ndarray:
    """把上传的图片字节流解码为 BGR ndarray（已按 EXIF 校正方向）

    Raises:
        ImageDecodeError: 空数据、无法解码，或 HEIC 缺 pillow-heif
    """
    if not data:
        raise ImageDecodeError('图片内容为空')

    data = bytes(data)
    is_heic = looks_like_heic(data)

    if is_heic and not _ensure_heif_registered():
        raise ImageDecodeError(_HEIF_HINT)

    try:
        from PIL import Image
    except Exception:
        # Pillow 不可用时退回 OpenCV（无 EXIF/HEIC 支持）
        image = _decode_fallback_cv2(data)
        if image is None:
            raise ImageDecodeError('无法读取图片')
        return image

    try:
        with Image.open(BytesIO(data)) as im:
            return _decode_with_pillow(im)
    except Exception as e:
        if is_heic:
            raise ImageDecodeError(f'HEIC 图片解码失败：{e}') from e

    image = _decode_fallback_cv2(data)
    if image is None:
        raise ImageDecodeError('无法读取图片')
    return image


def decode_image_file(path: Union[str, Path]) -> np.ndarray:
    """读取图片文件为 BGR ndarray（EXIF 校正 + HEIC 兼容）

    Raises:
        ImageDecodeError: 文件不存在/无法解码，或 HEIC 缺 pillow-heif
    """
    path = Path(path)
    if not path.exists():
        raise ImageDecodeError(f'图片文件不存在: {path}')

    data = path.read_bytes()
    suffix = path.suffix.lower()
    if suffix in ('.heic', '.heif') and not _ensure_heif_registered():
        raise ImageDecodeError(_HEIF_HINT)

    try:
        from PIL import Image
    except Exception:
        image = cv2.imread(str(path))
        if image is None:
            raise ImageDecodeError('无法读取图片')
        return image

    try:
        with Image.open(path) as im:
            return _decode_with_pillow(im)
    except Exception as e:
        if suffix in ('.heic', '.heif'):
            raise ImageDecodeError(f'HEIC 图片解码失败：{e}') from e

    image = cv2.imread(str(path))
    if image is None:
        raise ImageDecodeError('无法读取图片')
    return image
