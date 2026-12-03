"""Sentence embeddings shared by segmentation (task 5) and enrichment (task 6).

The default is all-MiniLM-L6-v2 (384 dimensions, matching `segments.embedding`) run through
fastembed: the same model as sentence-transformers, on ONNX Runtime, without PyTorch.
"""

from collections.abc import Sequence
from typing import Protocol

import numpy as np

from podtok_core.db.models import EMBEDDING_DIM


class Embedder(Protocol):
    name: str

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        """Return an (len(texts), dim) float32 array of L2-normalised vectors."""
        ...


def normalize_rows(vectors: np.ndarray) -> np.ndarray:
    vectors = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    return vectors / np.where(norms == 0, 1.0, norms)


class FastEmbedder:
    def __init__(self, model_name: str, *, batch_size: int = 64):
        self.name = model_name
        self.batch_size = batch_size
        self._model = None

    def _load(self):
        if self._model is None:
            from fastembed import TextEmbedding  # imported lazily: loads ONNX Runtime

            self._model = TextEmbedding(model_name=self.name)
        return self._model

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, EMBEDDING_DIM), dtype=np.float32)
        vectors = np.array(list(self._load().embed(list(texts), batch_size=self.batch_size)))
        if vectors.shape[1] != EMBEDDING_DIM:
            raise ValueError(
                f"{self.name} produces {vectors.shape[1]}-dim vectors; "
                f"segments.embedding needs {EMBEDDING_DIM}"
            )
        return normalize_rows(vectors)


def get_embedder(model_name: str | None = None) -> Embedder:
    from podtok_core import get_settings

    return FastEmbedder(model_name or get_settings().embedding_model)
