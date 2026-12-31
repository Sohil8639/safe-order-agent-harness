from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class PolicyChunk:
    source: str
    section: str
    text: str

    @property
    def citation(self) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", self.section.lower()).strip("-") or "general"
        return f"{self.source}#{slug}"


BOILERPLATE_TOKENS = {"refund", "policy", "policies", "order", "orders", "overview"}


def _tokenize(value: str) -> set[str]:
    return {tok for tok in re.findall(r"[a-z0-9]+", value.lower()) if len(tok) > 1}


def load_policy_chunks(data_dir: Path = Path("data")) -> list[PolicyChunk]:
    chunks: list[PolicyChunk] = []
    if not data_dir.exists():
        return chunks

    for md_file in sorted(data_dir.glob("*.md")):
        current_section = "Overview"
        buffer: list[str] = []

        for line in md_file.read_text(encoding="utf-8").splitlines():
            heading = re.match(r"^#{1,3}\s+(.+)$", line.strip())
            if heading:
                body = "\n".join(buffer).strip()
                if body:
                    chunks.append(PolicyChunk(md_file.name, current_section, body))
                current_section = heading.group(1).strip()
                buffer = []
            else:
                buffer.append(line)

        body = "\n".join(buffer).strip()
        if body:
            chunks.append(PolicyChunk(md_file.name, current_section, body))

    return chunks


def retrieve_policy(
    query: str,
    data_dir: Path = Path("data"),
    top_k: int = 3,
    min_score: float = 0.15,
) -> dict[str, Any]:
    chunks = load_policy_chunks(data_dir)
    all_query_tokens = _tokenize(query)
    specific_query_tokens = all_query_tokens - BOILERPLATE_TOKENS
    query_tokens = specific_query_tokens or all_query_tokens
    if not chunks or not query_tokens:
        return {
            "query": query,
            "grounded": False,
            "citations": [],
            "chunks": [],
            "fallback_reason": "No policy chunks indexed or empty query.",
        }

    scored: list[tuple[float, PolicyChunk]] = []
    for chunk in chunks:
        chunk_tokens = _tokenize(f"{chunk.section} {chunk.text}")
        if not chunk_tokens:
            continue
        chunk_specific_tokens = chunk_tokens - BOILERPLATE_TOKENS
        overlap = len(query_tokens & chunk_specific_tokens)
        score = overlap / max(len(query_tokens), 1)
        if score > 0:
            scored.append((score, chunk))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    kept = [(score, chunk) for score, chunk in scored[:top_k] if score >= min_score]

    if not kept:
        return {
            "query": query,
            "grounded": False,
            "citations": [],
            "chunks": [],
            "fallback_reason": f"No policy chunk met threshold {min_score} for '{query}'.",
        }

    return {
        "query": query,
        "grounded": True,
        "citations": [chunk.citation for _, chunk in kept],
        "chunks": [
            {
                "citation": chunk.citation,
                "source": chunk.source,
                "section": chunk.section,
                "score": round(score, 3),
                "text": chunk.text,
            }
            for score, chunk in kept
        ],
    }