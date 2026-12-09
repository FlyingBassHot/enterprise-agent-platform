"""Unified knowledge/memory retrieval and vector-index infrastructure.

Public entry points live in ``app.modules.knowledge.retrieval`` (stable import
surface for the knowledge service) and ``app.modules.retrieval.service``.
"""

from app.modules.retrieval.models import IndexGeneration, RetrievalMetric

__all__ = ["IndexGeneration", "RetrievalMetric"]
