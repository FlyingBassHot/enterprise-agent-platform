"""Reranker wire protocols shared by the retrieval adapter and the role probe.

Provider gateways disagree on the rerank dialect. OpenAI/Jina-compatible hosts
take ``{model, query, documents, top_n}`` and answer with a top-level
``results`` list; DashScope (Alibaba Model Studio) takes
``{model, input: {query, documents}, parameters: {top_n}}`` on the native
service path and answers with ``output.results``.

Keeping the shaping here means ``RoleReranker`` and ``RagRoleService.probe``
cannot drift apart: a role that probes green also reranks at query time.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

RERANK_STYLE_OPENAI = "openai"
RERANK_STYLE_DASHSCOPE = "dashscope"

DASHSCOPE_RERANK_PATH = "/api/v1/services/rerank/text-rerank/text-rerank"
_DASHSCOPE_ALIASES = {"dashscope", "dashscope_native", "aliyun", "aliyun_native", "native"}


def normalize_rerank_style(raw: Any) -> str:
    """Map a configured style onto a supported dialect (unknown -> openai)."""

    style = str(raw or RERANK_STYLE_OPENAI).strip().lower()
    if style in _DASHSCOPE_ALIASES:
        return RERANK_STYLE_DASHSCOPE
    return RERANK_STYLE_OPENAI


def rerank_url(base_url: str, endpoint: str, style: str) -> str:
    """Resolve the rerank URL.

    An absolute ``endpoint`` wins. DashScope's native rerank service lives at
    the gateway origin root, not under the OpenAI-compatible ``/v1`` prefix, so
    relative native paths are joined to the scheme+host of ``base_url``.
    """

    target = (endpoint or "").strip()
    if not target:
        target = DASHSCOPE_RERANK_PATH if style == RERANK_STYLE_DASHSCOPE else "/rerank"
    if target.startswith(("http://", "https://")):
        return target
    root = base_url.rstrip("/")
    if style == RERANK_STYLE_DASHSCOPE:
        parts = urlsplit(root)
        if parts.scheme and parts.netloc:
            root = f"{parts.scheme}://{parts.netloc}"
    return f"{root}/{target.lstrip('/')}"


def build_rerank_payload(
    *,
    style: str,
    model: str,
    query: str,
    documents: Sequence[str],
    top_n: int,
) -> dict[str, Any]:
    if style == RERANK_STYLE_DASHSCOPE:
        return {
            "model": model,
            "input": {"query": query, "documents": list(documents)},
            "parameters": {"top_n": top_n, "return_documents": False},
        }
    return {
        "model": model,
        "query": query,
        "documents": list(documents),
        "top_n": top_n,
    }


def extract_rerank_results(style: str, payload: Any) -> list[Any] | None:
    """Return the ranked items list, or ``None`` when the payload is not rerank."""

    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return None
    if style == RERANK_STYLE_DASHSCOPE:
        output = payload.get("output")
        results = output.get("results") if isinstance(output, dict) else None
    else:
        results = payload.get("results", payload)
    return results if isinstance(results, list) else None


__all__ = [
    "DASHSCOPE_RERANK_PATH",
    "RERANK_STYLE_DASHSCOPE",
    "RERANK_STYLE_OPENAI",
    "build_rerank_payload",
    "extract_rerank_results",
    "normalize_rerank_style",
    "rerank_url",
]
