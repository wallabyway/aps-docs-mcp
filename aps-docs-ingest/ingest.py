#!/usr/bin/env python3
"""
APS docs ingestion for Cloudflare Vectorize.

Reads markdown shards, chunks by headings, embeds locally with bge-base-en-v1.5,
and writes NDJSON for `wrangler vectorize insert`.

Usage:
  python ingest.py --test              # First 5 shards per topic
  python ingest.py --full              # All shards
  python ingest.py --full --upload     # All shards + upload to Vectorize
  python ingest.py --limit 10          # First 10 per topic

Requirements:
  pip install sentence-transformers httpx
"""
import argparse
import io
import json
import time

from chunk import (
    build_metadata,
    chunk_by_headings,
    fetch_toc_data,
    group_files,
    read_files_parallel,
)
from upload import upload_to_vectorize

ENCODE_BATCH_SIZE = 128


def log(msg: str):
    print(msg, flush=True)


def load_config(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ---------- Embedding ----------

def _detect_device() -> str:
    """Pick the best available device: mps (Apple Silicon), cuda, or cpu."""
    try:
        import torch
        if torch.backends.mps.is_available():
            return "mps"
        if torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    return "cpu"


def load_model():
    from sentence_transformers import SentenceTransformer
    device = _detect_device()
    log(f"Loading bge-base-en-v1.5 embedding model on {device}...")
    model = SentenceTransformer("BAAI/bge-base-en-v1.5", device=device)
    log(f"  Model loaded ({device}).")
    return model


def encode_texts(model, texts: list[str]) -> list[list[float]]:
    """Encode all texts at once; sentence-transformers handles internal batching."""
    vecs = model.encode(
        texts,
        normalize_embeddings=True,
        batch_size=ENCODE_BATCH_SIZE,
        show_progress_bar=True,
    )
    return vecs.tolist()


# ---------- Pipeline ----------

def run_ingest(
    md_dir: str,
    config: dict,
    output_file: str,
    limit: int | None,
    dry_run: bool,
):
    groups = group_files(md_dir)
    total_files = sum(len(v) for v in groups.values())

    log(f"\n{'='*60}")
    log(f"APS Docs -> Cloudflare Vectorize NDJSON")
    log(f"{'='*60}")
    log(f"Directory:    {md_dir}")
    log(f"Topics:       {len(groups)}")
    log(f"Total files:  {total_files}")
    log(f"Limit/topic:  {limit or 'all'}")
    log(f"Output:       {output_file}")
    log(f"{'='*60}\n")

    if dry_run:
        for topic in sorted(groups):
            n = len(groups[topic][:limit] if limit else groups[topic])
            log(f"  {topic}: {n} files")
        log("\n[DRY RUN] No processing performed.")
        return

    model = load_model()
    json_fetch_url = config.get("json_fetch_url", "")
    toc_cache: dict[str, dict[int, dict]] = {}

    # --- Phase 1: Read all files & build chunks ---
    log("Phase 1: Reading files and chunking...")
    phase1_start = time.time()

    all_ids: list[str] = []
    all_texts: list[str] = []
    all_metas: list[dict] = []
    errors = 0

    for topic_idx, topic in enumerate(sorted(groups), 1):
        file_list = groups[topic][:limit] if limit else groups[topic]
        log(f"  [{topic_idx}/{len(groups)}] {topic} ({len(file_list)} files)")

        if topic not in toc_cache:
            toc_cache[topic] = fetch_toc_data(topic, json_fetch_url)
        toc_map = toc_cache[topic]

        file_contents = read_files_parallel(md_dir, file_list)

        for filename, shard_num in file_list:
            try:
                content = file_contents[filename]
                toc_entry = toc_map.get(shard_num, {})
                breadcrumb = toc_entry.get("breadcrumb", topic)
                toc_path = toc_entry.get("toc_path", "")
                chunks = chunk_by_headings(content)

                for ci, chunk_text in enumerate(chunks):
                    doc_id = filename.replace(".md", "")
                    if len(chunks) > 1:
                        doc_id = f"{doc_id}_c{ci}"

                    meta = build_metadata(
                        content=chunk_text,
                        source=topic,
                        filename=filename,
                        chunk_index=ci,
                        total_chunks=len(chunks),
                        breadcrumb=breadcrumb,
                        toc_path=toc_path,
                    )

                    all_ids.append(doc_id)
                    all_texts.append(chunk_text)
                    all_metas.append(meta)

            except Exception as e:
                log(f"    ERROR {filename}: {e}")
                errors += 1

    phase1_time = time.time() - phase1_start
    log(f"  Chunking done: {len(all_texts)} vectors from {total_files} files ({phase1_time:.1f}s)\n")

    # --- Phase 2: Encode all texts at once ---
    log(f"Phase 2: Encoding {len(all_texts)} texts (batch_size={ENCODE_BATCH_SIZE})...")
    phase2_start = time.time()
    all_embeddings = encode_texts(model, all_texts)
    phase2_time = time.time() - phase2_start
    log(f"  Encoding done ({phase2_time:.1f}s, {len(all_texts) / max(phase2_time, 0.1):.0f} vec/sec)\n")

    # --- Phase 3: Write NDJSON ---
    log("Phase 3: Writing NDJSON...")
    phase3_start = time.time()
    buf = io.StringIO()
    for vid, emb, vmeta in zip(all_ids, all_embeddings, all_metas):
        row = {"id": vid, "values": emb, "metadata": vmeta}
        buf.write(json.dumps(row))
        buf.write("\n")

    with open(output_file, "w", encoding="utf-8") as out:
        out.write(buf.getvalue())

    phase3_time = time.time() - phase3_start
    written = len(all_ids)

    total_time = phase1_time + phase2_time + phase3_time
    log(f"  Write done ({phase3_time:.1f}s)\n")
    log(f"{'='*60}")
    log(f"Done! {written} vectors written to {output_file}")
    log(f"Errors: {errors} | Time: {total_time:.0f}s | Rate: {written / max(total_time, 1):.1f} vec/sec")
    log(f"  Phase 1 (read+chunk): {phase1_time:.1f}s")
    log(f"  Phase 2 (encode):     {phase2_time:.1f}s")
    log(f"  Phase 3 (write):      {phase3_time:.1f}s")
    log(f"{'='*60}")


def main():
    parser = argparse.ArgumentParser(description="APS docs -> Vectorize NDJSON")

    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--test", action="store_true", help="First 5 shards per topic")
    mode.add_argument("--full", action="store_true", help="All shards")
    mode.add_argument("--limit", type=int, help="First N shards per topic")

    parser.add_argument("--md-dir", default="./md-docs")
    parser.add_argument("--config", default="./scrape-config.json")
    parser.add_argument("--output", default="./vectors.ndjson")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--upload", action="store_true",
                        help="Upload to Vectorize after generating NDJSON")
    parser.add_argument("--index-name", default="aps-docs",
                        help="Vectorize index name (default: aps-docs)")

    args = parser.parse_args()
    lim = 5 if args.test else (None if args.full else args.limit)
    config = load_config(args.config)

    run_ingest(
        md_dir=args.md_dir,
        config=config,
        output_file=args.output,
        limit=lim,
        dry_run=args.dry_run,
    )

    if args.upload and not args.dry_run:
        upload_to_vectorize(args.output, args.index_name)


if __name__ == "__main__":
    main()
