"""Lightweight local face/speaker embedding recognition (household members vs. new guests)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from memory.store import MemoryStore, cosine_similarity


def normalize_vector(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(float(x) * float(x) for x in vec))
    if norm <= 0.0:
        return [0.0 for _ in vec]
    return [float(x) / norm for x in vec]


def lightweight_embedding(data: bytes, dims: int = 16) -> list[float]:
    """Deterministic local byte-histogram fallback embedding when ONNX models aren't loaded."""
    if not data or dims <= 0:
        return [0.0] * max(1, dims)
    buckets = [0.0] * dims
    step = max(1, len(data) // 2048)
    for i in range(0, len(data), step):
        b = data[i]
        buckets[(b * dims) // 256] += 1.0
    return normalize_vector(buckets)


@dataclass
class RecognitionResult:
    known: bool
    name: str
    role: str  # "household" | "guest"
    confidence: float
    profile: dict[str, Any] | None = None


class IdentityRecognizer:
    """Matches local face or speaker embeddings against SQLite user profiles."""

    def __init__(self, store: MemoryStore, *, threshold: float = 0.78) -> None:
        self.store = store
        self.threshold = float(threshold)

    def enroll(
        self,
        name: str,
        embedding: list[float],
        *,
        role: str = "household",
        notes: str = "",
        preferences: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        norm = normalize_vector(embedding)
        return self.store.upsert_user_profile(
            name,
            role=role,
            notes=notes,
            preferences=preferences,
            embedding=norm,
        )

    def identify(self, embedding: list[float]) -> RecognitionResult:
        probe = normalize_vector(embedding)
        best_score = -1.0
        best_profile: dict[str, Any] | None = None

        for prof in self.store.list_user_profiles():
            emb = prof.get("embedding")
            if not isinstance(emb, list) or not emb:
                continue
            score = cosine_similarity(probe, emb)
            if score > best_score:
                best_score = score
                best_profile = prof

        if best_profile is not None and best_score >= self.threshold:
            return RecognitionResult(
                known=True,
                name=best_profile["name"],
                role=best_profile["role"],
                confidence=round(best_score, 4),
                profile=best_profile,
            )

        return RecognitionResult(
            known=False,
            name="guest",
            role="guest",
            confidence=round(max(0.0, best_score), 4),
            profile=None,
        )
