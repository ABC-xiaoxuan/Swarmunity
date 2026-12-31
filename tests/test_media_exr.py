"""Synthetic OpenEXR previews, OOM header guards, and optional-decoder fallback tests."""

from __future__ import annotations

import io
import sys
import types
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from zhongling import media_viewer, ui_server

try:
    import OpenEXR as _REAL_OPENEXR
except Exception:
    _REAL_OPENEXR = None


def _write_synthetic_exr(path: Path, channels: dict[str, np.ndarray]) -> None:
    """Write a synthetic EXR using either OpenEXR >= 3.3 File API or legacy OutputFile API."""
    if _REAL_OPENEXR is None:
        pytest.skip("OpenEXR optional dependency is not installed")
    if hasattr(_REAL_OPENEXR, "File"):
        _REAL_OPENEXR.File({}, channels).write(str(path))
        return
    if hasattr(_REAL_OPENEXR, "OutputFile"):
        import Imath

        first = next(iter(channels.values()))
        height, width = int(first.shape[0]), int(first.shape[1])
        hdr = _REAL_OPENEXR.Header(width, height)
        chan_spec = {}
        payload = {}
        for name, arr in channels.items():
            if arr.dtype == np.float16:
                chan_spec[name] = Imath.Channel(Imath.PixelType(Imath.PixelType.HALF))
                payload[name] = np.ascontiguousarray(arr, dtype=np.float16).tobytes()
            else:
                chan_spec[name] = Imath.Channel(Imath.PixelType(Imath.PixelType.FLOAT))
                payload[name] = np.ascontiguousarray(arr, dtype=np.float32).tobytes()
        hdr["channels"] = chan_spec
        out = _REAL_OPENEXR.OutputFile(str(path), hdr)
        try:
            out.writePixels(payload)
        finally:
            out.close()
        return
    pytest.skip("Unsupported OpenEXR module in test environment")


@pytest.mark.parametrize(
    "layout,dtype",
    [("RGB", np.float32), ("RGBA", np.float16), ("Y", np.float16), ("YA", np.float32)],
)
def test_exr_preview(tmp_path, monkeypatch, layout, dtype):
    if _REAL_OPENEXR is None:
        pytest.skip("OpenEXR optional dependency is not installed")
    monkeypatch.setattr(media_viewer, "cv2", None)
    path = tmp_path / "渲染预览.exr"
    values = {"R": 0.25, "G": 0.125, "B": 0.0, "A": 0.0, "Y": 0.25}
    channels = {name: np.full((4, 8), values[name], dtype=dtype) for name in layout}
    channels[layout[0]][-1, -1] = 2.0
    _write_synthetic_exr(path, channels)
    client = TestClient(ui_server.app)
    url = "/api/media/render"
    response = client.get(url, params={"path": str(path)})
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/webp"
    with Image.open(io.BytesIO(response.content)) as image:
        image.load()
        assert image.format == "WEBP" and image.size == (8, 4)

    rgb, _ = media_viewer.load_linear_rgb(path.resolve())
    assert rgb.dtype == np.float32 and rgb[-1, -1, 0] == 2.0

    # Linear 0.25 and 0.125 become sRGB 137 and 99. +1 EV doubles linear values.
    for ev, red, green in [(0, 137, 99), (1, 188, 137)]:
        response = client.get(url, params={"path": str(path), "fmt": "png", "tm": "linear", "ev": ev})
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        with Image.open(io.BytesIO(response.content)) as image:
            assert image.format == "PNG"
            assert image.getpixel((0, 0)) == ((red,) * 3 if "Y" in layout else (red, green, 0))


def test_exr_multi_aov_and_prefixed_layers(tmp_path, monkeypatch):
    """Multi-AOV EXRs (RGB + albedo/normal/depth) and prefixed beauty layers must preview cleanly."""
    if _REAL_OPENEXR is None:
        pytest.skip("OpenEXR optional dependency is not installed")
    monkeypatch.setattr(media_viewer, "cv2", None)

    # 1. Standard R/G/B + A + extra AOV channels (albedo.*, normal.*, depth.Y)
    p_aov = tmp_path / "multi_aov.exr"
    _write_synthetic_exr(
        p_aov,
        {
            "R": np.full((4, 6), 0.5, dtype=np.float32),
            "G": np.full((4, 6), 0.25, dtype=np.float32),
            "B": np.full((4, 6), 0.125, dtype=np.float32),
            "A": np.ones((4, 6), dtype=np.float32),
            "albedo.R": np.ones((4, 6), dtype=np.float32),
            "albedo.G": np.ones((4, 6), dtype=np.float32),
            "albedo.B": np.ones((4, 6), dtype=np.float32),
            "normal.R": np.zeros((4, 6), dtype=np.float32),
            "depth.Y": np.full((4, 6), 3.0, dtype=np.float32),
        },
    )
    rgb, meta = media_viewer.load_linear_rgb(p_aov.resolve())
    assert meta["width"] == 6 and meta["height"] == 4
    assert np.allclose(rgb[0, 0], [0.5, 0.25, 0.125])

    # 2. Prefixed-only layered EXR (e.g. ViewLayer.Combined.R/G/B alongside albedo.R/G/B)
    p_layered = tmp_path / "layered.exr"
    _write_synthetic_exr(
        p_layered,
        {
            "albedo.R": np.full((3, 5), 0.9, dtype=np.float32),
            "albedo.G": np.full((3, 5), 0.9, dtype=np.float32),
            "albedo.B": np.full((3, 5), 0.9, dtype=np.float32),
            "ViewLayer.Combined.R": np.full((3, 5), 0.2, dtype=np.float32),
            "ViewLayer.Combined.G": np.full((3, 5), 0.4, dtype=np.float32),
            "ViewLayer.Combined.B": np.full((3, 5), 0.6, dtype=np.float32),
        },
    )
    rgb2, meta2 = media_viewer.load_linear_rgb(p_layered.resolve())
    assert meta2["width"] == 5 and meta2["height"] == 3
    assert np.allclose(rgb2[0, 0], [0.2, 0.4, 0.6])


@pytest.mark.parametrize("names", [("A",), ("Z",)])
def test_exr_unsupported_channels(tmp_path, names):
    if _REAL_OPENEXR is None:
        pytest.skip("OpenEXR optional dependency is not installed")
    path = tmp_path / "unsupported.exr"
    _write_synthetic_exr(path, {name: np.ones((2, 2), np.float32) for name in names})
    with pytest.raises(ValueError, match="未找到可预览的 RGB 或 Y"):
        media_viewer.load_linear_rgb(path)


def test_exr_header_only_rejects_oversize_before_pixel_read(tmp_path, monkeypatch):
    """Header-only dataWindow guard must reject huge dimensions before allocating pixels."""
    path = tmp_path / "bomb.exr"
    path.write_bytes(b"fake-exr")
    separate_called = False

    class _FakeChannel:
        def __init__(self, name: str):
            self.name = name
            self.xSampling = 1
            self.ySampling = 1

    class _FakePart:
        def type(self):
            return 1

    class _FakeFile:
        def __init__(self, _filename, header_only=False, separate_channels=False):
            nonlocal separate_called
            if separate_channels:
                separate_called = True
            self.parts = [_FakePart()]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def header(self):
            return {
                "dataWindow": np.array([[0, 0], [19999, 19999]], dtype=np.int32),
                "channels": [_FakeChannel("R"), _FakeChannel("G"), _FakeChannel("B")],
            }

    fake_mod = types.SimpleNamespace(File=_FakeFile, scanlineimage=1, tiledimage=2)
    monkeypatch.setitem(sys.modules, "OpenEXR", fake_mod)
    monkeypatch.setattr(media_viewer, "cv2", None)

    client = TestClient(ui_server.app)
    response = client.get("/api/media/render", params={"path": str(path)})
    assert response.status_code == 400
    assert "分辨率过大" in response.json()["detail"]
    assert separate_called is False


def test_exr_cv2_fallback_when_openexr_missing(tmp_path, monkeypatch):
    """When OpenEXR is not installed, cv2 fallback should decode EXR cleanly."""
    path = tmp_path / "fallback.exr"
    path.write_bytes(b"fake-exr-for-cv2")

    # OpenCV returns BGR float32; (B=0.0, G=0.125, R=0.25) -> RGB (0.25, 0.125, 0.0)
    fake_bgr = np.zeros((4, 6, 3), dtype=np.float32)
    fake_bgr[:, :, 0] = 0.0
    fake_bgr[:, :, 1] = 0.125
    fake_bgr[:, :, 2] = 0.25

    fake_cv2 = types.SimpleNamespace(
        IMREAD_UNCHANGED=-1,
        imread=lambda *_a, **_kw: fake_bgr.copy(),
    )
    monkeypatch.setitem(sys.modules, "OpenEXR", None)
    monkeypatch.setattr(media_viewer, "cv2", fake_cv2)

    rgb, meta = media_viewer.load_linear_rgb(path.resolve())
    assert meta["width"] == 6 and meta["height"] == 4
    assert rgb.dtype == np.float32
    assert np.allclose(rgb[0, 0], [0.25, 0.125, 0.0])


def test_exr_corrupt_and_missing_decoder(tmp_path, monkeypatch):
    path = tmp_path / "bad.exr"
    path.write_bytes(b"invalid")
    client = TestClient(ui_server.app)

    if _REAL_OPENEXR is not None:
        response = client.get("/api/media/render", params={"path": str(path)})
        assert response.status_code == 400
        assert "EXR" in response.json()["detail"]

    # Both OpenEXR and cv2 unavailable -> clear optional-dependency install hint (500)
    monkeypatch.setitem(sys.modules, "OpenEXR", None)
    monkeypatch.setattr(media_viewer, "cv2", None)
    response = client.get("/api/media/render", params={"path": str(path)})
    assert response.status_code == 500
    detail = response.json()["detail"]
    assert "OpenEXR>=3.3.0" in detail
    assert "requirements.txt" not in detail

    # OpenEXR unavailable and cv2 wheel lacks OpenEXR codec (imread/imdecode return None) -> same clear hint
    fake_cv2_no_exr = types.SimpleNamespace(
        IMREAD_UNCHANGED=-1,
        imread=lambda *_a, **_kw: None,
        imdecode=lambda *_a, **_kw: None,
    )
    monkeypatch.setattr(media_viewer, "cv2", fake_cv2_no_exr)
    response = client.get("/api/media/render", params={"path": str(path)})
    assert response.status_code == 500
    assert "OpenEXR>=3.3.0" in response.json()["detail"]
