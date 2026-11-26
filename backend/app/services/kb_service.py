import hashlib
import json
import re
from threading import Lock

import chromadb
from chromadb.api.models.Collection import Collection
from chromadb.utils import embedding_functions

from app.config import BASE_DIR

KB_DIR = BASE_DIR / "data" / "kb"
CHROMA_DIR = BASE_DIR / "data" / "chroma"
EMBEDDING_MODEL_NAME = "BAAI/bge-small-zh-v1.5"
CHUNK_SIZE = 400
CHUNK_OVERLAP = 60
INDEX_VERSION = "markdown-v1"

_collection = None
_collection_signature = None
_embedding_fn = None
_index_lock = Lock()


def get_embedding_fn():
    """复用向量模型，避免每次检索都重新加载。"""
    global _embedding_fn
    if _embedding_fn is None:
        _embedding_fn = embedding_functions.SentenceTransformerEmbeddingFunction(
            model_name=EMBEDDING_MODEL_NAME
        )
    return _embedding_fn


def _split_text(text: str, size: int) -> list[str]:
    """优先在段落、换行或句末切分，并保留边界附近的上下文。"""
    chunks = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            for separator in ("\n\n", "\n", "。", "！", "？", "；", " "):
                boundary = text.rfind(separator, start + size // 2, end)
                if boundary != -1:
                    end = boundary + len(separator)
                    break
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end == len(text):
            break
        start = max(start + 1, end - CHUNK_OVERLAP)
    return chunks


def split_markdown(text: str) -> list[tuple[str, str]]:
    """保留标题路径，每个片段（含标题）最多 CHUNK_SIZE 个字符。"""
    sections = []
    headings = []
    position = 0
    for match in re.finditer(r"(?m)^(#{1,6})[ \t]+(.+)$", text):
        body = text[position:match.start()].strip()
        if body:
            sections.append((" / ".join(title for _, title in headings), body))
        level = len(match.group(1))
        headings = [(depth, title) for depth, title in headings if depth < level]
        headings.append((level, match.group(2).strip()))
        position = match.end()
    body = text[position:].strip()
    if body:
        sections.append((" / ".join(title for _, title in headings), body))

    chunks = []
    for section, body in sections:
        prefix = f"{section[:100]}\n\n" if section else ""
        for part in _split_text(body, CHUNK_SIZE - len(prefix)):
            chunks.append((prefix + part, section))
    return chunks


def get_collcetion() -> Collection:
    """按内容指纹构建分块索引，完整入库后才切换到新集合。"""
    global _collection, _collection_signature
    with _index_lock:
        KB_DIR.mkdir(parents=True, exist_ok=True)
        CHROMA_DIR.mkdir(parents=True, exist_ok=True)
        documents = [
            (path.name, path.read_text(encoding="utf-8").strip())
            for path in sorted(KB_DIR.glob("*.md"))
        ]
        signature = hashlib.sha256(
            json.dumps(
                [INDEX_VERSION, EMBEDDING_MODEL_NAME, CHUNK_SIZE, CHUNK_OVERLAP, documents],
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()
        if _collection is not None and _collection_signature == signature:
            return _collection

        client = chromadb.PersistentClient(path=str(CHROMA_DIR))
        # 使用内容版本隔离构建过程。失败可重试，多进程可复用同一版本。
        col = client.get_or_create_collection(
            name=f"lab_kb_chunks_{signature[:32]}",
            embedding_function=get_embedding_fn(),
        )
        ids, texts, metadatas = [], [], []
        for source, text in documents:
            for index, (chunk, section) in enumerate(split_markdown(text)):
                chunk_id = hashlib.sha256(
                    f"{source}\0{index}\0{chunk}".encode("utf-8")
                ).hexdigest()
                ids.append(chunk_id)
                texts.append(chunk)
                metadatas.append({
                    "source": source,
                    "section": section,
                    "chunk_index": index,
                    "index_version": INDEX_VERSION,
                })

        existing_ids = set(col.get(include=[])["ids"])
        missing = [i for i, chunk_id in enumerate(ids) if chunk_id not in existing_ids]
        for start in range(0, len(missing), 64):
            batch = missing[start:start + 64]
            col.upsert(
                ids=[ids[i] for i in batch],
                documents=[texts[i] for i in batch],
                metadatas=[metadatas[i] for i in batch],
            )
        _collection = col
        _collection_signature = signature
        return col


def warmup():
    col = get_collcetion()
    if col.count():
        col.query(query_texts=["预热"], n_results=1)


def search(query: str) -> str:
    col = get_collcetion()
    if not col.count():
        return ""
    result = col.query(query_texts=[query], n_results=min(8, col.count()))
    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]

    parts = []
    seen = set()
    for document, metadata, distance in zip(documents, metadatas, distances):
        # 沿用原来的距离评分阈值，该分数不代表答案正确率。
        if 1 / (1 + distance) < 0.5 or document in seen:
            continue
        seen.add(document)
        source = metadata.get("source", "")
        index = metadata.get("chunk_index", 0) + 1
        parts.append(f"[{source} 第{index}片段]\n{document}")
        if len(parts) == 3:
            break
    return "\n\n".join(parts)
