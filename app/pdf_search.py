"""保險條款 PDF 文字擷取、切塊與中文關鍵字搜尋。

搜尋採中文 bigram + 英數詞彙計分，不需外部向量資料庫，
適合兩份條款 PDF 的規模。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_CHUNK_SIZE = 600
_CHUNK_OVERLAP = 100
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_WORD_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class Chunk:
    """一段條款文字，附來源檔名與頁碼（1 起算）。"""

    source: str
    page: int
    text: str


def _split_text(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = start + _CHUNK_SIZE
        chunks.append(text[start:end])
        if end >= len(text):
            break
        start = end - _CHUNK_OVERLAP
    return chunks


def extract_chunks(pdf_dir: Path) -> list[Chunk]:
    """讀取 pdf_dir 下所有 PDF 並切塊；無 PDF 或讀取失敗時回傳空清單。"""
    if not pdf_dir.is_dir():
        return []
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover - 部署環境應已安裝
        logger.warning("pypdf 未安裝，無法擷取條款 PDF")
        return []

    chunks: list[Chunk] = []
    for pdf_path in sorted(pdf_dir.glob("*.pdf")):
        try:
            reader = PdfReader(str(pdf_path))
            for page_number, page in enumerate(reader.pages, start=1):
                page_text = page.extract_text() or ""
                for piece in _split_text(page_text):
                    chunks.append(
                        Chunk(source=pdf_path.name, page=page_number, text=piece)
                    )
        except Exception as exc:  # noqa: BLE001 - 單檔失敗不影響其他檔案
            logger.warning(
                "讀取 PDF 失敗 %s：%s", pdf_path.name, type(exc).__name__
            )
    return chunks


def tokenize(text: str) -> set[str]:
    """產生搜尋 token：中文 bigram（單字時用單字）與小寫英數詞彙。"""
    tokens: set[str] = set()
    for run in _CJK_RE.findall(text):
        if len(run) == 1:
            tokens.add(run)
        else:
            tokens.update(run[i : i + 2] for i in range(len(run) - 1))
    tokens.update(_WORD_RE.findall(text.lower()))
    return tokens


def score_chunk(query: str, chunk: Chunk) -> float:
    query_tokens = tokenize(query)
    if not query_tokens:
        return 0.0
    chunk_tokens = tokenize(chunk.text)
    overlap = len(query_tokens & chunk_tokens)
    score = overlap / len(query_tokens)
    # 完整查詢字串直接出現時給予加分，優先呈現精確命中段落
    if query.strip() and query.strip() in chunk.text:
        score += 1.0
    return score


def search(
    query: str, chunks: list[Chunk], top_k: int = 3
) -> list[tuple[Chunk, float]]:
    scored = [(chunk, score_chunk(query, chunk)) for chunk in chunks]
    scored = [(chunk, s) for chunk, s in scored if s > 0]
    scored.sort(key=lambda item: item[1], reverse=True)
    return scored[:top_k]


def format_results(query: str, results: list[tuple[Chunk, float]]) -> str:
    if not results:
        return (
            f"在條款中找不到與「{query}」相關的段落。\n"
            "可以換個關鍵字試試，例如：住院、手術、理賠、等待期間、除外責任。"
        )
    lines = [f"與「{query}」相關的條款段落："]
    for index, (chunk, _score) in enumerate(results, start=1):
        excerpt = chunk.text.strip()
        if len(excerpt) > 300:
            excerpt = excerpt[:300] + "…"
        lines.append(
            f"\n{index}. 【{chunk.source} 第 {chunk.page} 頁】\n{excerpt}"
        )
    lines.append("\n※ 以上為條款原文節錄，實際保障以保單條款與保險公司核定為準。")
    return "\n".join(lines)
