"""
Text processing: TOC fetching, file grouping, chunking, and metadata extraction.
"""
import json
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

MAX_WORDS = 2000
MAX_DOC_BYTES = 9000  # Vectorize 10 KiB metadata limit minus ~1 KiB for other fields


# ---------- TOC: breadcrumbs + toc_path ----------

def fetch_toc_data(source: str, json_fetch_url: str) -> dict[int, dict]:
    """Fetch TOC JSON and build shard_num -> {breadcrumb, toc_path} mapping."""
    clean = source.replace(".json", "")
    url = f"{json_fetch_url.rstrip('/')}/{clean}.json"

    try:
        r = httpx.get(url, timeout=30, follow_redirects=True)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        print(f"  Warning: Could not fetch TOC for {clean}: {e}", flush=True)
        return {}

    result: dict[int, dict] = {}
    counter = [0]

    def walk(node: dict, path: list[str]):
        name = node.get("display_name", node.get("api_name", ""))
        current_path = path + [name] if name else path

        if node.get("source"):
            counter[0] += 1
            result[counter[0]] = {
                "breadcrumb": " > ".join(current_path),
                "toc_path": node["source"],
            }

        for child in node.get("children", []):
            walk(child, current_path)

    walk(data, [])
    return result


# ---------- File grouping ----------

def extract_topic(filename: str) -> tuple[str, int]:
    name = filename.replace(".md", "")
    m = re.match(r"^(.+_v\d+\.\d+\.\d+)(\d{3,})$", name)
    if m:
        return m.group(1), int(m.group(2))
    m = re.match(r"^(.+_v\d)(\d{3,})$", name)
    if m:
        return m.group(1), int(m.group(2))
    return name, 0


def group_files(md_dir: str) -> dict[str, list[tuple[str, int]]]:
    groups: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for fp in Path(md_dir).glob("*.md"):
        topic, shard = extract_topic(fp.name)
        groups[topic].append((fp.name, shard))
    for topic in groups:
        groups[topic].sort(key=lambda x: x[1])
    return dict(groups)


# ---------- Chunking ----------

def _byte_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _split_by_paragraphs(text: str, max_bytes: int = MAX_DOC_BYTES) -> list[str]:
    if _byte_len(text) <= max_bytes:
        return [text]
    chunks, current = [], ""
    for para in text.split("\n\n"):
        candidate = current + ("\n\n" if current else "") + para
        if _byte_len(candidate) <= max_bytes:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = para if _byte_len(para) <= max_bytes else para[:max_bytes]
    if current:
        chunks.append(current)
    return chunks or [text[:max_bytes]]


def chunk_by_headings(content: str, max_words: int = MAX_WORDS) -> list[str]:
    if len(content.split()) <= max_words and _byte_len(content) <= MAX_DOC_BYTES:
        return [content]

    sections = re.split(r"(?=^#{2,3}\s)", content, flags=re.MULTILINE)
    chunks: list[str] = []
    current = ""

    for section in sections:
        combined = current + ("\n\n" if current else "") + section
        if len(combined.split()) <= max_words and _byte_len(combined) <= MAX_DOC_BYTES:
            current = combined
        else:
            if current.strip():
                chunks.extend(_split_by_paragraphs(current.strip()))
            current = section

    if current.strip():
        chunks.extend(_split_by_paragraphs(current.strip()))

    return chunks or [content[:MAX_DOC_BYTES]]


# ---------- Metadata ----------

def extract_title(content: str) -> str:
    for line in content.split("\n"):
        if line.startswith("# "):
            return line.lstrip("# ").strip()
    return ""


def extract_snippet(content: str) -> str:
    for line in content.split("\n"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if re.match(r"^[!\[|*-]", line) and len(line) < 40:
            continue
        sentence = line.split(". ")[0]
        if len(sentence) > 200:
            sentence = sentence[:200] + "..."
        return sentence + ("." if not sentence.endswith(".") else "")
    return ""


def build_metadata(
    content: str,
    source: str,
    filename: str,
    chunk_index: int,
    total_chunks: int,
    breadcrumb: str,
    toc_path: str,
) -> dict:
    title = extract_title(content)
    if chunk_index > 0 and not title:
        title = f"{source} (chunk {chunk_index})"
    meta = {
        "source": source,
        "filename": filename,
        "title": title,
        "breadcrumb": breadcrumb,
        "snippet": extract_snippet(content) if chunk_index == 0 else "",
        "toc_path": toc_path,
        "chunk_index": chunk_index,
        "total_chunks": total_chunks,
        "word_count": len(content.split()),
        "document": content,
    }
    MAX_META_BYTES = 10240
    while len(json.dumps(meta).encode()) > MAX_META_BYTES:
        meta["document"] = meta["document"][:-200].rstrip()
    return meta


# ---------- Parallel file reading ----------

def _read_file(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def read_files_parallel(md_dir: str, file_list: list[tuple[str, int]]) -> dict[str, str]:
    """Read all markdown files in parallel using threads."""
    md_path = Path(md_dir)
    paths = {fn: md_path / fn for fn, _ in file_list}
    results: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {fn: pool.submit(_read_file, p) for fn, p in paths.items()}
        for fn, fut in futures.items():
            results[fn] = fut.result()
    return results
