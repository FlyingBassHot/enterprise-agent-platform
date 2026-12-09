from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ChunkDraft:
    content: str
    char_count: int
    chunk_index: int
    metadata: dict[str, Any] = field(default_factory=dict)
    token_count: int = 0


def estimate_tokens(text: str) -> int:
    """Conservative token estimate without a tokenizer dependency.

    CJK characters are counted individually; other text at four characters per
    token. Over-estimating is safe for context budgeting and never affects the
    character-based chunk size contract.
    """

    if not text:
        return 0
    cjk = sum(1 for char in text if "\u3400" <= char <= "\u9fff" or "\uf900" <= char <= "\ufaff")
    other = max(0, len(text) - cjk)
    return max(1, cjk + (other + 3) // 4)


def _avoid_code_fence(text: str, start: int, end: int) -> int:
    """Move a cut that lands inside a fenced code block back to its opening."""

    if text.count("```", start, end) % 2 == 0:
        return end
    opening = text.rfind("```", start, end)
    if opening <= start:
        return end
    line_start = text.rfind("\n", start, opening) + 1
    return line_start if line_start > start else end


_SECTION_TITLE_KEYS = ("title", "heading", "section")


def _with_section_title(metadata: dict[str, Any]) -> dict[str, Any]:
    enriched = dict(metadata)
    if enriched.get("section_title"):
        return enriched
    for key in _SECTION_TITLE_KEYS:
        value = enriched.get(key)
        if isinstance(value, str) and value.strip():
            enriched["section_title"] = value.strip()
            break
    return enriched


def _is_table_line(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and ("|" in stripped or "\t" in stripped)


def _avoid_table_split(text: str, start: int, end: int) -> int:
    """Move a cut out of a table row so ``|``/tabular lines stay intact."""
    length = len(text)
    if end <= start or end >= length or text[end - 1] == "\n":
        return end
    line_start = text.rfind("\n", start, end) + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = length
    if not _is_table_line(text[line_start:line_end]):
        return end

    block_start = line_start
    while block_start > start:
        previous_end = block_start - 1
        previous_start = text.rfind("\n", start, previous_end) + 1
        if not _is_table_line(text[previous_start:previous_end]):
            break
        block_start = previous_start

    block_end = line_end
    while block_end < length:
        next_start = block_end + 1
        next_end = text.find("\n", next_start)
        if next_end == -1:
            next_end = length
        if not _is_table_line(text[next_start:next_end]):
            break
        block_end = next_end

    if block_start > start:
        return block_start
    return block_end


def _preferred_cut(text: str, start: int, end: int) -> int:
    """Find the last paragraph/newline boundary near ``end``; falls back to ``end``."""
    window_start = max(start + 1, end - max(80, (end - start) // 4))
    for separator in ("\n\n", "\n", ". ", "。", "! ", "? "):
        position = text.rfind(separator, window_start, end)
        if position > start:
            return position
    return end


def chunk_text(
    text: str,
    *,
    chunk_size: int,
    chunk_overlap: int,
    metadata: dict[str, Any] | None = None,
    start_index: int = 0,
    max_chunks: int | None = None,
) -> list[ChunkDraft]:
    """Split text into overlapping character chunks, preferring paragraph boundaries."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    size = max(1, int(chunk_size))
    overlap = max(0, min(int(chunk_overlap), size - 1))
    base_metadata = _with_section_title(dict(metadata or {}))
    drafts: list[ChunkDraft] = []
    start = 0
    index = start_index
    length = len(cleaned)
    while start < length:
        if max_chunks is not None and len(drafts) >= max_chunks:
            break
        end = min(start + size, length)
        if end < length:
            end = _preferred_cut(cleaned, start, end)
            end = _avoid_code_fence(cleaned, start, end)
            end = _avoid_table_split(cleaned, start, end)
        piece = cleaned[start:end].strip()
        if piece:
            tokens = estimate_tokens(piece)
            chunk_metadata = {
                **base_metadata,
                "chunk_index": index,
                "token_count": tokens,
                "source_start": start,
                "source_end": end,
            }
            drafts.append(
                ChunkDraft(
                    content=piece,
                    char_count=len(piece),
                    chunk_index=index,
                    metadata=chunk_metadata,
                    token_count=tokens,
                )
            )
            index += 1
        if end >= length:
            break
        next_start = end - overlap
        if next_start <= start:
            next_start = end
        start = next_start
    return drafts


def chunk_sections(
    sections: list[tuple[str, dict[str, Any]]],
    *,
    chunk_size: int,
    chunk_overlap: int,
    max_chunks: int | None = None,
) -> list[ChunkDraft]:
    """Chunk parsed sections, preserving page/section metadata and a global chunk index."""
    drafts: list[ChunkDraft] = []
    for text, metadata in sections:
        if max_chunks is not None and len(drafts) >= max_chunks:
            break
        remaining = None if max_chunks is None else max_chunks - len(drafts)
        drafts.extend(
            chunk_text(
                text,
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
                metadata=metadata,
                start_index=len(drafts),
                max_chunks=remaining,
            )
        )
    return drafts
