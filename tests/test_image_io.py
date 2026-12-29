"""图片读取：EXIF 方向校正 + HEIC 支持（可选 pillow-heif）测试"""
import io

import numpy as np
import pytest
from PIL import Image, ImageOps

import web.app as webapp
import src.image_io as image_io
from src.image_io import (ImageDecodeError, decode_image_bytes,
                          decode_image_file, heif_available, looks_like_heic)


def _pattern_image(width=40, height=20):
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    arr[:, :width // 2] = (255, 0, 0)
    arr[:, width // 2:] = (0, 0, 255)
    return Image.fromarray(arr)


def _jpeg_with_orientation(orientation=6, width=40, height=20):
    img = _pattern_image(width, height)
    exif = img.getexif()
    exif[0x0112] = orientation
    buf = io.BytesIO()
    img.save(buf, 'JPEG', exif=exif, quality=95)
    return buf.getvalue()


def test_exif_orientation_6_is_corrected():
    """竖拍照片（EXIF Orientation=6）：解码后宽高互换，方向与 exif_transpose 一致"""
    data = _jpeg_with_orientation(6)

    decoded = decode_image_bytes(data)

    with Image.open(io.BytesIO(data)) as im:
        expected = np.asarray(ImageOps.exif_transpose(im).convert('RGB'))[:, :, ::-1]

    assert decoded.shape == expected.shape
    assert decoded.shape == (40, 20, 3)      # 原图 40x20 → 校正后高40 宽20
    assert np.array_equal(decoded, expected)


def test_exif_orientation_1_unchanged():
    data = _jpeg_with_orientation(1)
    decoded = decode_image_bytes(data)
    assert decoded.shape == (20, 40, 3)


def test_decode_image_file_same_as_bytes(tmp_path):
    data = _jpeg_with_orientation(6)
    path = tmp_path / 'phone.jpg'
    path.write_bytes(data)

    assert np.array_equal(decode_image_file(path), decode_image_bytes(data))


def test_invalid_image_raises_clear_error():
    with pytest.raises(ImageDecodeError):
        decode_image_bytes(b'not an image')
    with pytest.raises(ImageDecodeError):
        decode_image_bytes(b'')


def test_heic_without_dependency_raises_hint(monkeypatch):
    """未安装 pillow-heif 时 HEIC 解码失败并提示转 JPEG"""
    heic_header = b'\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic'
    assert looks_like_heic(heic_header) is True
    assert looks_like_heic(b'\xff\xd8\xff\xe0' + b'0' * 20) is False

    monkeypatch.setattr(image_io, '_ensure_heif_registered', lambda: False)
    with pytest.raises(ImageDecodeError) as excinfo:
        decode_image_bytes(heic_header)
    assert 'pillow-heif' in str(excinfo.value)
    assert 'JPEG' in str(excinfo.value)


@pytest.mark.skipif(not heif_available(), reason='pillow-heif 未安装')
def test_heic_roundtrip():
    """安装了 pillow-heif 时可解码真实 HEIC 图片"""
    import pillow_heif
    pillow_heif.register_heif_opener()

    img = _pattern_image(32, 16)
    buf = io.BytesIO()
    img.save(buf, format='HEIF')
    data = buf.getvalue()

    assert looks_like_heic(data) is True
    decoded = decode_image_bytes(data)
    assert decoded.shape[:2] == (16, 32)
    # HEIC 有损压缩，不用精确像素值；只验证左右半区的颜色顺序（BGR）
    assert decoded[0, 0, 2] > 200 and decoded[0, 0, 0] < 50      # 左半原为红
    assert decoded[0, -1, 0] > 200 and decoded[0, -1, 2] < 50    # 右半原为蓝


class _CaptureAnalyzer:
    """记录收到的图像形状，返回最小可序列化结果"""

    def __init__(self):
        self.shapes = []

    def analyze_image(self, image, think_time=2000):
        self.shapes.append(image.shape)
        return {
            'fen': '4k4/9/9/9/9/9/9/9/9/4K4',
            'detect_time': 0.01,
            'confidence': 0.9,
            'best_move': 'h2e2',
            'orientation': 'red_bottom',
        }


@pytest.fixture()
def uploaded_client(tmp_path, monkeypatch):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({'engine_path': 'C:/fake/pikafish.exe'},
                    config_file_path=str(tmp_path / 'config.json'))
    analyzer = _CaptureAnalyzer()
    monkeypatch.setattr(webapp, 'get_analyzer', lambda: (analyzer, None))
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    return client, analyzer


def test_upload_route_corrects_exif_orientation(uploaded_client):
    client, analyzer = uploaded_client
    data = _jpeg_with_orientation(6)

    response = client.post('/api/upload',
                           data={'image': (io.BytesIO(data), 'phone.jpg')},
                           content_type='multipart/form-data')

    assert response.status_code == 200
    assert analyzer.shapes == [(40, 20, 3)]


@pytest.mark.skipif(not heif_available(), reason='pillow-heif 未安装')
def test_upload_route_accepts_heic(uploaded_client):
    import pillow_heif
    pillow_heif.register_heif_opener()

    client, analyzer = uploaded_client
    img = _pattern_image(32, 16)
    buf = io.BytesIO()
    img.save(buf, format='HEIF')

    response = client.post('/api/upload',
                           data={'image': (io.BytesIO(buf.getvalue()), 'photo.heic')},
                           content_type='multipart/form-data')

    assert response.status_code == 200
    assert analyzer.shapes == [(16, 32, 3)]


def test_upload_route_heic_missing_dep_returns_hint(uploaded_client, monkeypatch):
    client, analyzer = uploaded_client
    monkeypatch.setattr(image_io, '_ensure_heif_registered', lambda: False)
    heic_header = b'\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic'

    response = client.post('/api/upload',
                           data={'image': (io.BytesIO(heic_header), 'photo.heic')},
                           content_type='multipart/form-data')

    assert response.status_code == 400
    error = response.get_json().get('error', '')
    assert 'pillow-heif' in error and 'JPEG' in error
    assert analyzer.shapes == []
