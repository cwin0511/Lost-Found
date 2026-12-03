import cv2
import numpy as np
from PIL import Image

from app.worker import photo


class FakeEmbedder:
    def encode_images(self, images):
        assert len(images) == 2
        return np.array([[3.0, 4.0], [0.0, 5.0]], dtype=np.float32)


def _checkerboard(size: int = 128) -> np.ndarray:
    rows, cols = np.indices((size, size))
    checker = ((rows // 8 + cols // 8) % 2 * 180 + 40).astype(np.uint8)
    return np.repeat(checker[:, :, None], 3, axis=2)


def test_select_hero_photo_prefers_sharper_exposed_frame(tmp_path):
    sharp = _checkerboard()
    sharp_path = tmp_path / "sharp.jpg"
    blurred_path = tmp_path / "blurred.jpg"
    Image.fromarray(sharp).save(sharp_path)
    Image.fromarray(cv2.GaussianBlur(sharp, (31, 31), 0)).save(blurred_path)

    hero, sharpness = photo.select_hero_photo([blurred_path, sharp_path])

    assert hero == sharp_path
    assert sharpness > 0


def test_photo_processing_writes_static_cutout_and_search_embedding(tmp_path, monkeypatch):
    source = tmp_path / "source.jpg"
    second_source = tmp_path / "second.jpg"
    Image.fromarray(_checkerboard()).save(source)
    Image.fromarray(np.rot90(_checkerboard())).save(second_source)
    rgb = np.full((128, 128, 3), (30, 80, 140), dtype=np.uint8)
    mask = np.zeros((128, 128), dtype=np.uint8)
    mask[24:104, 24:104] = 255

    monkeypatch.setattr(photo, "segment_image", lambda _path: (rgb.copy(), mask.copy()))
    monkeypatch.setattr(
        photo,
        "extract_item_features",
        lambda paths, masks, is_sensitive_hint: {
            "category": "水壺雨傘",
            "subcategory": "杯子",
            "colors": ["藍色"],
            "material": "金屬",
            "tags": ["水壺雨傘", "杯子", "藍色"],
            "is_sensitive": False,
            "caption": "藍色杯子",
        },
    )
    monkeypatch.setattr(photo, "get_embedder", lambda: FakeEmbedder())

    result = photo.process_photo_item([source, second_source], tmp_path / "out")

    assert result.updates["status"] == "available"
    assert result.updates["render_mode"] == "photo"
    assert result.updates["metrics_json"]["background_removed"] is True
    assert result.updates["metrics_json"]["photo_count"] == 2
    assert result.updates["metrics_json"]["photo_files"] == ["photo_000.png", "photo_001.png"]
    with Image.open(tmp_path / "out" / "photo.png") as cutout:
        assert cutout.mode == "RGBA"
        assert cutout.getpixel((0, 0))[3] == 0
        assert cutout.getpixel((cutout.width // 2, cutout.height // 2))[3] > 0
    assert (tmp_path / "out" / "thumb.jpg").is_file()
    assert (tmp_path / "out" / "photo_000.png").is_file()
    assert (tmp_path / "out" / "photo_001.png").is_file()
    assert result.embeddings[0]["kind"] == "view_0"
    assert result.embeddings[1]["kind"] == "view_1"
    assert result.embeddings[2]["kind"] == "mean"
    np.testing.assert_allclose(result.embeddings[0]["vec"], [0.6, 0.8])
