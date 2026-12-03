import numpy as np
from PIL import Image

from app.worker import features


class FakeEmbedder:
    def __init__(
        self,
        category_scores: dict[str, float],
        subcategory_scores: dict[str, float],
    ):
        self.category_scores = category_scores
        self.subcategory_scores = subcategory_scores

    def encode_images(self, images):
        return np.ones((len(images), 1), dtype=np.float32)

    def encode_text(self, texts):
        if texts == [f"這是一個{category}" for category in features.CATEGORIES]:
            return np.array(
                [[self.category_scores[category]] for category in features.CATEGORIES],
                dtype=np.float32,
            )
        for subcategories in features.SUBCATEGORIES.values():
            if texts == [f"這是一個{subcategory}" for subcategory in subcategories]:
                return np.array(
                    [[self.subcategory_scores.get(subcategory, 0.3)] for subcategory in subcategories],
                    dtype=np.float32,
                )
        if texts == [f"{material}材質的物品" for material in features.MATERIALS]:
            return np.full((len(texts), 1), 0.3, dtype=np.float32)
        if texts == ["外觀印有明顯品牌標誌或文字的物品", "表面素面無任何標誌與文字的物品"]:
            return np.array([[0.3], [0.2]], dtype=np.float32)
        if texts == ["物品上掛有吊飾掛繩或鑰匙圈", "沒有附掛任何吊飾或掛繩的物品"]:
            return np.array([[0.2], [0.3]], dtype=np.float32)
        raise AssertionError(f"Unexpected prompts: {texts}")


def _extract(monkeypatch, category_scores, subcategory_scores=None):
    fake = FakeEmbedder(category_scores, subcategory_scores or {})
    monkeypatch.setattr(features, "get_embedder", lambda: fake)
    return features._offline_clip_extract(
        [Image.new("RGB", (32, 32), (20, 20, 20))],
        ["黑色"],
        "",
        False,
    )


def test_ambiguous_category_is_left_unclassified(monkeypatch):
    scores = {category: 0.3 for category in features.CATEGORIES}
    scores.update({"其他": 0.3714, "水壺雨傘": 0.3697, "服飾配件": 0.3692})

    result = _extract(monkeypatch, scores)

    assert result["category"] is None
    assert result["subcategory"] is None
    assert "分類待確認" in result["tags"]
    assert "其他" not in result["tags"]
    assert "帽子" not in result["tags"]
    assert result["material"] == "其他"
    assert "保溫杯" not in result["caption"]
    assert "AI分類待確認" in result["caption"]


def test_ambiguous_subcategory_keeps_only_confident_parent_category(monkeypatch):
    scores = {category: 0.3 for category in features.CATEGORIES}
    scores["水壺雨傘"] = 0.42
    sub_scores = {"保溫杯": 0.410, "馬克杯": 0.404}

    result = _extract(monkeypatch, scores, sub_scores)

    assert result["category"] == "水壺雨傘"
    assert result["subcategory"] is None
    assert "保溫杯" not in result["tags"]
    assert "具體類型待確認" in result["tags"]
    assert "具體類型待確認" in result["caption"]


def test_search_tags_drop_conflicting_subcategory_and_keep_canonical_terms():
    result = features._enrich_search_tags(
        {
            "category": "水壺雨傘",
            "subcategory": None,
            "colors": ["黑色"],
            "material": "金屬",
            "tags": ["帽子", "分類待確認"],
        }
    )

    assert result["subcategory"] is None
    assert "帽子" not in result["tags"]
    assert "分類待確認" in result["tags"]
    assert "黑色" in result["tags"]
