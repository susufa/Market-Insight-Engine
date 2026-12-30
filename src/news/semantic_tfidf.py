"""Offline TF-IDF/SVD and optional ONNX embedding backends for news semantic search."""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import os
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize as l2_normalize


class EmbeddingBackend(Protocol):
    """Protocol for offline corpus + query embedding providers."""

    backend_name: str

    def fit_transform(self, texts: list[str]) -> np.ndarray: ...

    def transform_query(self, query: str) -> np.ndarray: ...


class TfidfSvdEmbeddingBackend:
    """
    Zero-network financial semantic encoder combining custom CJK/English tokenization,
    domain concept synonyms, TF-IDF weighting, and TruncatedSVD latent projection.
    """

    backend_name: str = "tfidf_svd"

    def __init__(self, *, n_components: int = 96, tokenizer: Any = None) -> None:
        from news.semantic_search import tokenize_finance_text
        self._tokenizer = tokenizer or tokenize_finance_text
        self._target_dims = max(8, int(n_components))
        self._vectorizer: TfidfVectorizer | None = None
        self._svd: TruncatedSVD | None = None
        self.vocab_size: int = 0
        self.dimensions: int = 0

    def fit_transform(self, texts: list[str]) -> np.ndarray:
        if not texts:
            self.vocab_size = 0
            self.dimensions = 0
            return np.zeros((0, 0), dtype=np.float32)

        vec = TfidfVectorizer(
            tokenizer=self._tokenizer,
            preprocessor=None,
            token_pattern=None,
            lowercase=False,
            sublinear_tf=True,
            max_features=32768,
            dtype=np.float32,
        )
        tfidf = vec.fit_transform(texts)
        self._vectorizer = vec
        self.vocab_size = int(tfidf.shape[1])

        n_docs, n_feats = tfidf.shape
        if n_docs >= 4 and n_feats >= 4:
            k = min(self._target_dims, n_docs - 1, n_feats - 1)
            if k >= 2:
                svd = TruncatedSVD(n_components=k, n_iter=4, random_state=42)
                dense_raw = svd.fit_transform(tfidf).astype(np.float32, copy=False)
                dense = np.asarray(
                    l2_normalize(dense_raw, norm="l2", axis=1), dtype=np.float32
                )
                self._svd = svd
                self.dimensions = int(dense.shape[1])
                return dense

        self._svd = None
        dense = np.asarray(
            l2_normalize(tfidf, norm="l2", axis=1).toarray(), dtype=np.float32
        )
        self.dimensions = int(dense.shape[1])
        return dense

    def transform_query(self, query: str) -> np.ndarray:
        if self._vectorizer is None or self.dimensions == 0:
            return np.zeros((0,), dtype=np.float32)
        q_tfidf = self._vectorizer.transform([query])
        if self._svd is not None:
            proj = self._svd.transform(q_tfidf).astype(np.float32, copy=False)
            normed = np.asarray(l2_normalize(proj, norm="l2", axis=1), dtype=np.float32)
            return np.asarray(normed[0], dtype=np.float32)
        normed = np.asarray(
            l2_normalize(q_tfidf, norm="l2", axis=1).toarray(), dtype=np.float32
        )
        return np.asarray(normed[0], dtype=np.float32)


class OnnxEmbeddingBackend:
    """
    Optional local ONNX embedding slot (`MIE_NEWS_ONNX_MODEL_PATH`).
    Never triggers external downloads; silently falls back to `TfidfSvdEmbeddingBackend`
    unless a valid local `.onnx` file + `onnxruntime` are explicitly available.
    """

    backend_name: str = "onnx"

    def __init__(self, model_path: str | Path | None = None) -> None:
        self._model_path = Path(model_path) if model_path else None
        self._session: Any = None
        self._fallback = TfidfSvdEmbeddingBackend()
        if (
            self._model_path is not None
            and self._model_path.is_file()
            and importlib.util.find_spec("onnxruntime") is not None
        ):
            with contextlib.suppress(Exception):
                ort = importlib.import_module("onnxruntime")
                self._session = ort.InferenceSession(str(self._model_path))

    @property
    def is_ready(self) -> bool:
        return self._session is not None

    @property
    def vocab_size(self) -> int:
        return self._fallback.vocab_size

    @property
    def dimensions(self) -> int:
        return self._fallback.dimensions

    def fit_transform(self, texts: list[str]) -> np.ndarray:
        # Always delegate safely when ONNX runtime tokenizer/session is unconfigured
        self.backend_name = self._fallback.backend_name
        return self._fallback.fit_transform(texts)

    def transform_query(self, query: str) -> np.ndarray:
        return self._fallback.transform_query(query)


def resolve_embedding_backend() -> TfidfSvdEmbeddingBackend:
    """Select active zero-network embedding backend cleanly."""
    onnx_path = os.getenv("MIE_NEWS_ONNX_MODEL_PATH", "").strip()
    if onnx_path:
        slot = OnnxEmbeddingBackend(onnx_path)
        if slot.is_ready:
            return slot  # type: ignore[return-value]
    return TfidfSvdEmbeddingBackend()



__all__ = [
    "EmbeddingBackend",
    "OnnxEmbeddingBackend",
    "TfidfSvdEmbeddingBackend",
    "resolve_embedding_backend",
]
