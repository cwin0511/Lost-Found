from __future__ import annotations

import numpy as np

from app.search.vocabulary import normalize_colors
from app.worker.features import extract_dominant_colors


def _solid_fg(rgb: tuple[int, int, int], size: int = 120) -> tuple[list[np.ndarray], list[np.ndarray]]:
    img = np.full((size, size, 3), 245, dtype=np.uint8)
    mask = np.zeros((size, size), dtype=np.uint8)
    img[20:100, 20:100] = np.array(rgb, dtype=np.uint8)
    mask[20:100, 20:100] = 255
    return [img], [mask]


def test_dark_chromatic_colors_not_confused_with_black():
    # Dark navy blue -> 藍色 (not 黑色)
    rgbs, masks = _solid_fg((20, 40, 88))
    assert extract_dominant_colors(rgbs, masks)[0] == "藍色"

    # Dark forest green -> 綠色 (not 黑色)
    rgbs, masks = _solid_fg((24, 65, 38))
    assert extract_dominant_colors(rgbs, masks)[0] == "綠色"

    # Dark burgundy red -> 紅色 (not 黑色 / 棕色)
    rgbs, masks = _solid_fg((112, 24, 34))
    assert extract_dominant_colors(rgbs, masks)[0] == "紅色"


def test_achromatic_and_brown_and_specular_suppression():
    # Matte black with 15% white specular highlight -> ["黑色"] only
    img = np.full((120, 120, 3), 24, dtype=np.uint8)
    mask = np.zeros((120, 120), dtype=np.uint8)
    mask[20:100, 20:100] = 255
    img[25:40, 25:65] = 250  # glossy highlight
    assert extract_dominant_colors([img], [mask]) == ["黑色"]

    # Warm indoor light white -> 白色
    rgbs, masks = _solid_fg((242, 236, 222))
    assert extract_dominant_colors(rgbs, masks)[0] == "白色"

    # Silver -> 銀色
    rgbs, masks = _solid_fg((185, 190, 196))
    assert extract_dominant_colors(rgbs, masks)[0] == "銀色"

    # Brown leather -> 棕色
    rgbs, masks = _solid_fg((120, 74, 40))
    assert extract_dominant_colors(rgbs, masks)[0] == "棕色"


def test_normalize_colors_synonyms():
    assert normalize_colors(["霧面黑", "深藍色"]) == ["黑色", "藍色"]
    assert normalize_colors(["霧面黑", "深藍色", "香檳金", "咖啡色"], max_items=4) == [
        "黑色",
        "藍色",
        "金色",
        "棕色",
    ]
