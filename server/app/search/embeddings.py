from __future__ import annotations

from functools import lru_cache
import os
from threading import Lock
from typing import Iterable

import numpy as np
from opencc import OpenCC
from PIL import Image
import torch

from app.config import get_settings

MODEL_ID = "OFA-Sys/chinese-clip-vit-base-patch16"


def _extract_tensor(out) -> torch.Tensor:
    if isinstance(out, torch.Tensor):
        return out
    if hasattr(out, "pooler_output") and out.pooler_output is not None:
        return out.pooler_output
    if hasattr(out, "last_hidden_state"):
        return out.last_hidden_state[:, 0, :]
    return out[0]


def vec_to_blob(vec: np.ndarray) -> bytes:
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(arr))
    if norm > 1e-8:
        arr = arr / norm
    return arr.tobytes()


def blob_to_vec(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32).copy()


class ChineseClipEmbedder:
    """Chinese-CLIP (ViT-B/16) 單例編碼器：自動將繁體中文轉為簡體以對齊預訓練詞表。"""

    def __init__(self, model_id: str = MODEL_ID) -> None:
        settings = get_settings()
        settings.hf_home.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("HF_HOME", str(settings.hf_home))

        from transformers import ChineseCLIPModel, ChineseCLIPProcessor

        self._cc = OpenCC("t2s")
        self._processor = ChineseCLIPProcessor.from_pretrained(model_id)
        self._model = ChineseCLIPModel.from_pretrained(model_id)
        self._model.eval()
        self.dim = int(self._model.config.projection_dim)
        self._text_cache: dict[str, np.ndarray] = {}
        self._lock = Lock()

    def encode_images(self, images: Iterable[Image.Image], batch_size: int = 8) -> np.ndarray:
        imgs = [im.convert("RGB") for im in images]
        if not imgs:
            return np.zeros((0, self.dim), dtype=np.float32)

        chunks: list[np.ndarray] = []
        for i in range(0, len(imgs), batch_size):
            batch = imgs[i : i + batch_size]
            inputs = self._processor(images=batch, return_tensors="pt")
            with torch.no_grad():
                feat = _extract_tensor(self._model.get_image_features(**inputs))
                feat = feat / feat.norm(dim=-1, keepdim=True).clamp(min=1e-8)
                chunks.append(feat.cpu().numpy().astype(np.float32))
        return np.vstack(chunks)

    def encode_text(self, texts: Iterable[str]) -> np.ndarray:
        raw_list = [t.strip() for t in texts if t and t.strip()]
        if not raw_list:
            return np.zeros((0, self.dim), dtype=np.float32)

        missing = [t for t in raw_list if t not in self._text_cache]
        if missing:
            simp = [self._cc.convert(t) for t in missing]
            with self._lock:
                inputs = self._processor(text=simp, padding=True, truncation=True, return_tensors="pt")
                with torch.no_grad():
                    feat = _extract_tensor(self._model.get_text_features(**inputs))
                    feat = feat / feat.norm(dim=-1, keepdim=True).clamp(min=1e-8)
                    vecs = feat.cpu().numpy().astype(np.float32)
                for raw, vec in zip(missing, vecs):
                    self._text_cache[raw] = vec

        return np.vstack([self._text_cache[t] for t in raw_list])


_EMBEDDER_LOCK = Lock()
_EMBEDDER_INSTANCE: ChineseClipEmbedder | None = None


def get_embedder() -> ChineseClipEmbedder:
    global _EMBEDDER_INSTANCE
    if _EMBEDDER_INSTANCE is None:
        with _EMBEDDER_LOCK:
            if _EMBEDDER_INSTANCE is None:
                _EMBEDDER_INSTANCE = ChineseClipEmbedder()
    return _EMBEDDER_INSTANCE
