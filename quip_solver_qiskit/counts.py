"""Counts from a Sampler result."""

from __future__ import annotations

from typing import Any


def to_counts(pub_result: Any) -> dict[str, int]:
    """Merged-register counts of one ``SamplerPubResult``.

    Qiskit bit order: the rightmost character is bit 0 of the first classical
    register, and the last register is leftmost.
    """
    counts = pub_result.join_data().get_counts()
    return {str(key): int(value) for key, value in counts.items()}
