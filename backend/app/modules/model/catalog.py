"""Built-in catalog for known Qwen and DeepSeek model families.

Values come from public provider documentation and are deliberately
conservative when a family ships several variants:

- Qwen3.5: 262,144 native context, 65,536 max output, native vision
  (Alibaba Cloud Model Studio model card, 2026-12-07).
- Qwen3: 32,768 pretraining context; vLLM defaults to 40,960 position
  embeddings including output reserve (Qwen vLLM deployment guide).
- Qwen2.5: 131,072 context, 8,192 generation (Qwen2.5 model cards).
- Qwen2.5-VL: 131,072 context, image input.
- DeepSeek V4 / deepseek-flash: 1,000,000 context (DeepSeek API pricing).
- DeepSeek V3 / chat: 65,536 context, 8,192 output (DeepSeek API docs).
- DeepSeek R1: 65,536 context, reasoning output; legacy R1 function calling
  was not supported, so tools stay off and can be enabled manually.

Local vLLM deployments may report a different ``max_model_len``; the probe
result overrides the catalog context window unless the user set one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    id: str
    label: str
    patterns: tuple[str, ...]
    context_window: int
    max_tokens: int
    reserve_tokens: int
    supports_tools: bool = True
    supports_streaming: bool = True
    supports_json: bool = True
    supports_reasoning: bool = False
    supports_vision: bool = False
    reasoning_field: str = "reasoning_content"
    thinking_format: str = "none"
    source: str = "catalog"

    def capabilities(self) -> dict[str, object]:
        return {
            "context_window": self.context_window,
            "reserve_tokens": self.reserve_tokens,
            "supports_tools": self.supports_tools,
            "supports_streaming": self.supports_streaming,
            "supports_json": self.supports_json,
            "supports_reasoning": self.supports_reasoning,
            "supports_vision": self.supports_vision,
            "reasoning_field": self.reasoning_field,
            "thinking_format": self.thinking_format,
        }


# Order matters: vendor families before generic "qwen"/"deepseek" fallbacks.
CATALOG: tuple[CatalogEntry, ...] = (
    CatalogEntry(
        id="deepseek-v4",
        label="DeepSeek V4 / Flash",
        patterns=(
            r"(^|[/_\-. ])deepseek[-_ ]?v4(\.\d+)?",
            r"(^|[/_\-. ])deepseek[-_ ]?flash",
        ),
        context_window=1_000_000,
        max_tokens=8192,
        reserve_tokens=32768,
        supports_reasoning=True,
        supports_vision=True,
        thinking_format="reasoning_content",
    ),
    CatalogEntry(
        id="deepseek-r1",
        label="DeepSeek R1",
        patterns=(r"(^|[/_\-. ])deepseek[-_ ]?r1(\.\d+)?",),
        context_window=65536,
        max_tokens=8192,
        reserve_tokens=16384,
        supports_tools=False,
        supports_reasoning=True,
        thinking_format="reasoning_content",
    ),
    CatalogEntry(
        id="deepseek-v3",
        label="DeepSeek V3 / Chat",
        patterns=(
            r"(^|[/_\-. ])deepseek[-_ ]?v3(\.\d+)?",
            r"(^|[/_\-. ])deepseek[-_ ]?chat",
            r"(^|[/_\-. ])deepseek[-_ ]?reasoner",
        ),
        context_window=65536,
        max_tokens=8192,
        reserve_tokens=16384,
        supports_reasoning=True,
        thinking_format="reasoning_content",
    ),
    CatalogEntry(
        id="deepseek",
        label="DeepSeek",
        patterns=(r"(^|[/_\-. ])deepseek",),
        context_window=65536,
        max_tokens=8192,
        reserve_tokens=16384,
        supports_reasoning=True,
        thinking_format="reasoning_content",
    ),
    CatalogEntry(
        id="qwen3.6",
        label="Qwen3.6 / Flash",
        patterns=(r"(^|[/_\-. ])qwen[-_ ]?3[._-]?6",),
        context_window=65536,
        max_tokens=8192,
        reserve_tokens=16384,
        supports_reasoning=True,
        supports_vision=True,
        thinking_format="reasoning_content",
    ),
    CatalogEntry(
        id="qwen3.5",
        label="Qwen3.5",
        patterns=(r"(^|[/_\-. ])qwen[-_ ]?3[._-]?5",),
        context_window=262144,
        max_tokens=8192,
        reserve_tokens=16384,
        supports_reasoning=True,
        supports_vision=True,
        thinking_format="reasoning_content",
    ),
    CatalogEntry(
        id="qwen3-vl",
        label="Qwen3-VL",
        patterns=(r"(^|[/_\-. ])qwen[-_ ]?3[-_ ]?vl",),
        context_window=131072,
        max_tokens=8192,
        reserve_tokens=16384,
        supports_reasoning=True,
        supports_vision=True,
        thinking_format="reasoning_content",
    ),
    CatalogEntry(
        id="qwen3",
        label="Qwen3",
        patterns=(
            r"(^|[/_\-. ])qwen[-_ ]?3(?!\.5)",
            r"(^|[/_\-. ])qwen[-_ ]?3[-_ ]?\d",
        ),
        context_window=32768,
        max_tokens=8192,
        reserve_tokens=4096,
        supports_reasoning=True,
        thinking_format="reasoning_content",
    ),
    CatalogEntry(
        id="qwen2.5-vl",
        label="Qwen2.5-VL",
        patterns=(r"(^|[/_\-. ])qwen[-_ ]?2[._-]?5[-_ ]?vl",),
        context_window=131072,
        max_tokens=8192,
        reserve_tokens=16384,
        supports_vision=True,
    ),
    CatalogEntry(
        id="qwen2.5",
        label="Qwen2.5",
        patterns=(r"(^|[/_\-. ])qwen[-_ ]?2[._-]?5",),
        context_window=131072,
        max_tokens=8192,
        reserve_tokens=16384,
    ),
    CatalogEntry(
        id="qwen-vl",
        label="Qwen-VL",
        patterns=(r"(^|[/_\-. ])qwen[-_ ]?(?:2(?!\.5)|1\.5)?[-_ ]?vl",),
        context_window=32768,
        max_tokens=8192,
        reserve_tokens=4096,
        supports_vision=True,
    ),
    CatalogEntry(
        id="qwen",
        label="Qwen",
        patterns=(r"(^|[/_\-. ])qwen",),
        context_window=32768,
        max_tokens=8192,
        reserve_tokens=4096,
    ),
)


def find_catalog_entry(model_name: str) -> CatalogEntry | None:
    """Return the most specific catalog entry for a provider model id."""

    name = (model_name or "").strip().lower()
    if not name:
        return None
    for entry in CATALOG:
        for pattern in entry.patterns:
            if re.search(pattern, name):
                return entry
    return None
