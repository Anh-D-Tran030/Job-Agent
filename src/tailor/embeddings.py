"""Claim-to-requirement matching via text-embedding-3-small embeddings."""
from __future__ import annotations

import os
from typing import Any

import openai


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    mag_a = sum(x * x for x in a) ** 0.5
    mag_b = sum(x * x for x in b) ** 0.5
    if mag_a == 0 or mag_b == 0:
        return 0.0
    return dot / (mag_a * mag_b)


class EmbeddingClient:
    def __init__(self, api_key: str | None = None) -> None:
        key = api_key or os.environ.get("OPENAI_API_KEY")
        if not key:
            raise EnvironmentError(
                "OPENAI_API_KEY environment variable is not set. "
                "Required for claim-to-requirement embedding matching."
            )
        self._client = openai.OpenAI(api_key=key)
        self._model = "text-embedding-3-small"

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embed a list of texts. Returns list of float vectors."""
        response = self._client.embeddings.create(
            model=self._model,
            input=texts,
        )
        return [item.embedding for item in response.data]

    def find_best_claim(
        self,
        requirements: list[str],
        claims: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Return the claim with the highest cosine similarity to any requirement.

        Args:
            requirements: list of requirement strings (from JD extraction)
            claims: list of profile.yaml claim dicts

        Returns:
            The single best-matched claim dict, or None if claims is empty.
        """
        if not claims:
            return None

        combined_req = " ".join(requirements)
        claim_texts = [
            f"{c.get('verb', '')} {c.get('object', '')} {c.get('context', '')}".strip()
            for c in claims
        ]

        all_texts = [combined_req] + claim_texts
        vectors = self.embed(all_texts)

        req_vec = vectors[0]
        claim_vecs = vectors[1:]

        best_idx = 0
        best_score = -1.0
        for i, vec in enumerate(claim_vecs):
            score = _cosine(req_vec, vec)
            if score > best_score:
                best_score = score
                best_idx = i

        return claims[best_idx]
