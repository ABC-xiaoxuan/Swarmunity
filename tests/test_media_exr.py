"""Synthetic OpenEXR previews through the local ASGI app."""

import io
import sys

import numpy as np
import OpenEXR
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from zhongling import media_viewer, ui_server


@pytest.mark.parametrize(
    "layout,dtype",
    [("RGB", np.float32), ("RGBA", np.float16), ("Y", np.float16), ("YA", np.float32)],
)
def test_exr_preview(tmp_path, monkeypatch, layout, dtype):
    monkeypatch.setattr(media_viewer, "cv2", None)
    path = tmp_path / "渲染预览.exr"
    values = {"R": 0.25, "G": 0.125, "B": 0.0, "A": 0.0, "Y": 0.25}
    channels = {name: np.full((4, 8), values[name], dtype=dtype) for name in layout}
    channels[layout[0]][-1, -1] = 2.0
    OpenEXR.File({}, channels).write(str(path))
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


@pytest.mark.parametrize("names", [("A",), ("Z",), ("R", "G", "B", "layer.R")])
def test_exr_unsupported_channels(tmp_path, names):
    path = tmp_path / "unsupported.exr"
    OpenEXR.File({}, {name: np.ones((2, 2), np.float32) for name in names}).write(str(path))
    with pytest.raises(ValueError, match="单层"):
        media_viewer.load_linear_rgb(path)


def test_exr_corrupt_and_missing_decoder(tmp_path, monkeypatch):
    path = tmp_path / "bad.exr"
    path.write_bytes(b"invalid")
    client = TestClient(ui_server.app)
    response = client.get("/api/media/render", params={"path": str(path)})
    assert response.status_code == 400
    assert "EXR" in response.json()["detail"]

    monkeypatch.setitem(sys.modules, "OpenEXR", None)
    response = client.get("/api/media/render", params={"path": str(path)})
    assert response.status_code == 500
    assert "requirements.txt" in response.json()["detail"]
