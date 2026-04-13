# aps-docs-ingest — APS Docs Ingestion Pipeline

Reads scraped APS markdown docs, chunks by headings, embeds locally with `bge-base-en-v1.5`, and uploads to Cloudflare Vectorize for the `aps-docs-mcp` Worker.

## Prerequisites

- **Python 3.10+** with [uv](https://docs.astral.sh/uv/) (or pip)
- **Node.js 18+** with `npx` (for `wrangler` CLI)
- **Cloudflare account** authenticated via `npx wrangler login`
- **md-docs/** — symlink or directory containing scraped `.md` files

## Setup

```bash
cd aps-docs-ingest
uv venv && source .venv/bin/activate
uv pip install -r requirements.txt
```

## Usage

### Generate vectors only (no upload)

```bash
python ingest.py --test              # 5 shards per topic (quick check)
python ingest.py --test --dry-run    # Just list topics and counts
python ingest.py --limit 10          # 10 shards per topic
python ingest.py --full              # All shards -> vectors.ndjson
```

### Generate + upload to Vectorize

```bash
python ingest.py --full --upload
```

This runs the full pipeline end-to-end:

1. Read and chunk all markdown files
2. Embed locally with `BAAI/bge-base-en-v1.5` (768 dimensions)
3. Write `vectors.ndjson`
4. **Delete** the existing Vectorize index
5. **Recreate** the index (768 dims, cosine)
6. **Create metadata indexes** (e.g. `source:string`)
7. **Wait** for metadata indexes to be confirmed
8. **Insert** vectors from the NDJSON file
9. **Wait** for indexing to complete

### All options

| Flag | Default | Description |
|------|---------|-------------|
| `--test` | — | First 5 shards per topic |
| `--full` | — | All shards |
| `--limit N` | — | First N shards per topic |
| `--dry-run` | off | List topics only, skip processing |
| `--upload` | off | Upload to Vectorize after generating NDJSON |
| `--index-name` | `aps-docs` | Vectorize index name |
| `--md-dir` | `./md-docs` | Path to markdown source files |
| `--config` | `./scrape-config.json` | Scrape config with TOC URL |
| `--output` | `./vectors.ndjson` | NDJSON output path |

## Metadata Index Ordering

Cloudflare Vectorize requires metadata indexes to be created **before** vectors are inserted. Vectors inserted before a metadata index exists will **not** be filterable — even after re-upserting.

The `--upload` flag handles this automatically. If uploading manually:

```bash
npx wrangler vectorize delete aps-docs --force
npx wrangler vectorize create aps-docs --dimensions=768 --metric=cosine
npx wrangler vectorize create-metadata-index aps-docs --property-name=source --type=string
sleep 30
npx wrangler vectorize insert aps-docs --file=vectors.ndjson
```

## Output Format

`vectors.ndjson` — one JSON object per line:

```json
{
  "id": "webhooks_v1011",
  "values": [0.023, -0.041, ...],
  "metadata": {
    "source": "webhooks_v1",
    "filename": "webhooks_v1011.md",
    "title": "Creating a Webhook and Listening to Events",
    "breadcrumb": "Webhooks API > How-to Guide > ...",
    "snippet": "This walkthrough explains how to create a Webhook...",
    "toc_path": "forge-webhooks-...-633622/webhooks/v1/tutorials/...",
    "chunk_index": 0,
    "total_chunks": 1,
    "word_count": 598,
    "document": "# Creating a Webhook..."
  }
}
```

## Performance

Three-phase pipeline with GPU auto-detection (MPS on Apple Silicon, CUDA on NVIDIA).

**Benchmark** — 3,828 files, 4,808 vectors, Apple M1 Pro:

| | CPU | MPS GPU |
|---|---|---|
| **Total time** | ~470s | **172s** |
| **Encoding** | ~450s | **168s** |
| **Read + chunk** | interleaved | **2.1s** |
| **Throughput** | ~10 vec/sec | **28 vec/sec** |

## Vectorize Limits

- **10 KiB** max metadata per vector (the `document` field is auto-trimmed)
- **768** dimensions (bge-base-en-v1.5, cosine similarity)
- First **64 bytes** of string metadata values are indexed for filtering
