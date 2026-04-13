# APS Docs MCP — Architecture & Plan

## What This Is

A monorepo that gives AI coding assistants (Cursor, Claude Code, Kimi) deep semantic
search over the entire Autodesk Platform Services (APS) documentation corpus — 25+ API
families, ~4,800 document chunks, all searchable by meaning rather than keywords.

### Repository Structure

```
aps-docs-mcp/                          ← GitHub repo root
├── plan.md                            ← this file
├── .gitignore
├── aps-docs-mcp/                      ← Cloudflare Worker (TypeScript)
│   ├── src/
│   │   ├── index.ts                   ← MCP server + tool definitions
│   │   └── glossary-kb.md             ← APS terminology KB
│   ├── wrangler.toml
│   ├── package.json
│   └── tsconfig.json
└── aps-docs-ingest/                   ← ingestion pipeline (Python)
    ├── ingest.py                      ← chunk, embed, upload
    ├── scrape-config.json             ← source list + TOC/HTML base URLs
    └── requirements.txt
```

### System Overview

```
┌─────────────────────────────────────────────────────────────────┐
│  aps-docs-ingest (Python, local)                                │
│                                                                 │
│  Autodesk SPA ──► static HTML ──► markdown ──► chunks ──► NDJSON│
│  TOC JSON ──────► breadcrumbs                   ▼               │
│  glossary-kb ──► term-aware chunking       embeddings           │
│                                              (bge-base)         │
│                                                 │               │
│                    wrangler vectorize insert ────┘               │
└───────────────────────────────┬─────────────────────────────────┘
                                │
                    Cloudflare Vectorize (aps-docs index)
                                │
┌───────────────────────────────┴─────────────────────────────────┐
│  aps-docs-mcp (TypeScript, Cloudflare Worker)                   │
│                                                                 │
│  Layer 1: get_aps_glossary         → static terminology KB      │
│  Layer 2: search_aps_docs          → embed query + Vectorize    │
│  Layer 3: get_aps_doc              → fetch full chunks by ID    │
│  Layer 4: search_aps_blog          → live APS blog post search  │
│  Layer 5: search_aps_stackoverflow → live APS Q&A search        │
│                                                                 │
│  AI tools call these via MCP (streamable HTTP)                  │
└─────────────────────────────────────────────────────────────────┘
```

---

## Migration from the Previous Stack

The original implementation used a significantly more complex stack:

| Concern | Before | After (Cloudflare) |
|---|---|---|
| **Vector DB** | ChromaDB Cloud (REST API, tenant/db/collection hierarchy, custom auth headers) | Cloudflare Vectorize (single index, native Worker binding) |
| **Embeddings** | Nomic API (`nomic-embed-text-v1.5`, 1024-dim, external HTTP call per query) | Workers AI (`@cf/baai/bge-base-en-v1.5`, 768-dim, zero-latency binding) |
| **Hosting** | Daytona sandbox (container-based, ~2s cold start, 10min idle shutdown, filesystem state) | Cloudflare Worker (V8 isolate, ~5ms cold start, always-on, zero infrastructure) |
| **Runtime** | Python FastMCP → later planned TypeScript on Node.js 20 Alpine | TypeScript on Cloudflare Workers (V8 native) |
| **Auth/Config** | 6 env vars (ChromaDB tenant, db, collection, API key + Nomic API key + Daytona key) | 0 env vars — AI and Vectorize are bound in `wrangler.toml` |
| **External API calls per search** | 2 (Nomic embed + ChromaDB query) | 0 external — both AI and Vectorize are in-Worker bindings |
| **Monthly cost** | ~$0.09 compute + ChromaDB plan + Nomic plan | Free tier (Workers AI free, Vectorize free tier) |

The Cloudflare migration eliminated three external service dependencies (Daytona, ChromaDB,
Nomic), removed all API keys from the query path, and reduced cold start from ~2 seconds to
~5 milliseconds. The entire query-side system now runs inside a single Cloudflare Worker with
no outbound API calls (except the optional blog search tool, which hits APS's public
GraphQL endpoint).

---

## aps-docs-ingest (Ingestion Pipeline)

### Why Python for ingestion

The ingestor runs locally as a batch job (not on Cloudflare). Python is the right choice
here because `sentence-transformers` provides GPU-accelerated embedding on Apple Silicon (MPS)
and NVIDIA (CUDA), and the ecosystem for HTML-to-markdown conversion is mature. This code
runs once when docs are updated, not on every query.

### The SPA Problem

APS documentation lives at `aps.autodesk.com`, which is a JavaScript SPA — a client-side
rendered React app. You cannot just `curl` a page and get content. The docs team also
publishes static HTML versions behind a CDN at `developer.doc.autodesk.com/bPlouYTd/`, and
the glossary KB (`glossary-kb.md`) documents the URL structure and mapping between the two.

The static HTML path structure is:
```
https://developer.doc.autodesk.com/bPlouYTd/{repo-slug}/{api-name}/{version}/{path}/{page}.html
```

The repo-slug has a numeric build suffix (e.g., `forge-webhooks-webhooks-api-documentation-master-633622`)
that changes between doc builds. The scraper uses TOC JSON files (described below) to discover
all current page paths without guessing.

### How the TOC JSON drives crawling

Each APS API publishes a Table of Contents JSON at:
```
https://developer.doc.config.autodesk.com/bPlouYTd/{source}.json
```

For example, `webhooks_v1.json` contains a tree like:
```json
{
  "display_name": "Webhooks API",
  "children": [
    {
      "display_name": "How-to Guide",
      "children": [
        {
          "display_name": "Creating a Webhook",
          "source": "forge-webhooks-…-633622/webhooks/v1/tutorials/create-webhook.html"
        }
      ]
    }
  ]
}
```

The ingestor walks this tree recursively for two purposes:

1. **Crawl discovery** — the `source` field in leaf nodes gives the exact static HTML path
   for every page in that API family. This is how the scraper knows which pages exist without
   crawling links or guessing URLs.

2. **Breadcrumb metadata** — as the tree is walked, display names are accumulated into a
   breadcrumb string (e.g., `Webhooks API > How-to Guide > Creating a Webhook`). This
   breadcrumb is stored as vector metadata and surfaces in search results, giving the LLM
   consumer a navigation hint similar to how a GraphRAG system would provide structural context.

The `scrape-config.json` file lists all 25 source IDs and the base URLs:
```json
{
  "sources": ["webhooks_v1", "model-derivative_v2", "acc_v1", ...],
  "json_fetch_url": "https://developer.doc.config.autodesk.com/bPlouYTd/",
  "html_url": "https://developer.doc.autodesk.com/bPlouYTd/"
}
```

### The glossary's role in ingestion

The glossary KB (`glossary-kb.md`) serves double duty:

- **At query time** — the MCP server exposes it as a tool so the LLM understands APS jargon
  (ACC, BIM 360, 2LO, SSA, etc.) before formulating search queries.
- **At ingestion design time** — it documents the URL structure (CDN paths, TOC JSON format,
  static-to-portal URL mapping rules) that informed how the scraper and ingestor were built.
  The mapping rules in the glossary explain how to convert between static CDN URLs and
  the SPA portal URLs, ensuring search results link to human-browsable pages.

### Ingestion pipeline (3 phases)

The ingestor (`ingest.py`) runs in three sequential phases to maximize GPU utilization:

**Phase 1 — Read & Chunk** (~2s for 3,828 files)
- Groups `.md` files by topic (e.g., all `webhooks_v1*.md` files together)
- Fetches TOC JSON for each topic to build breadcrumb/toc_path mappings
- Reads all files in parallel (threaded I/O, 8 workers)
- Chunks by h2/h3 headings, respecting a 2,000-word / 9KB byte limit per chunk
- Oversized chunks are split further by paragraph boundaries
- Builds metadata: source, title, breadcrumb, snippet, toc_path, word_count, full document text

**Phase 2 — Embed** (~168s on M1 Pro MPS, ~450s CPU)
- Loads `BAAI/bge-base-en-v1.5` locally via sentence-transformers
- Auto-detects MPS (Apple Silicon) / CUDA (NVIDIA) / CPU
- Encodes all chunk texts in a single batch call (batch_size=128)
- Produces 768-dimension normalized vectors

**Phase 3 — Write & Upload** (~2s write, ~2min upload)
- Writes NDJSON (`vectors.ndjson`) — one `{id, values, metadata}` per line
- Optionally uploads to Cloudflare Vectorize via `wrangler vectorize insert`
- The upload path recreates the index, creates metadata indexes (e.g., `source:string`
  for filtering), waits for confirmation, then inserts vectors

The same embedding model (`bge-base-en-v1.5`) is used at both ingestion time (locally via
sentence-transformers) and query time (remotely via Workers AI). This ensures vector space
consistency — queries and documents live in the same embedding space.

### Output

~4,800 vectors stored in Cloudflare Vectorize (`aps-docs` index, 768 dimensions, cosine
similarity). Each vector carries metadata: `source`, `title`, `breadcrumb`, `snippet`,
`toc_path`, `word_count`, and the full `document` text (up to 9KB, within Vectorize's 10KiB
metadata limit).

---

## aps-docs-mcp (MCP Server)

### Why TypeScript on Cloudflare Workers

Cloudflare Workers run on V8 isolates — the same JavaScript engine as Chrome. TypeScript
compiles to JavaScript and runs natively, with:

- **~5ms cold start** (V8 isolate creation, not a container or VM boot)
- **Zero external API calls** for search (AI binding and Vectorize binding are in-process)
- **First-class platform support** — all CF bindings (AI, Vectorize, KV, D1, etc.) are
  designed for JS/TS workers

Python on Cloudflare Workers runs through Pyodide (CPython compiled to WebAssembly), which
carries 100–500ms cold start overhead from WASM module instantiation, plus ongoing interpreter
overhead on warm requests. For an MCP server that needs to respond in real-time to coding
assistants, the 10–100x cold start difference matters.

The ingestor stays in Python because it runs locally as a batch job where startup time is
irrelevant and the sentence-transformers GPU ecosystem is Python-only.

### The 5-tool architecture

The MCP server exposes five tools, designed as layers that an LLM consumer calls in sequence:

**Tool 1: `get_aps_glossary`** — terminology primer
- Returns the static glossary KB as text
- No external calls, no latency (bundled as a markdown import)
- The tool description lists key acronyms so the LLM knows *when* to call it
- Called once per conversation to prime the LLM's understanding of APS terminology
  before it formulates search queries

**Tool 2: `search_aps_docs`** — semantic search (the core tool)
- Takes a natural-language query, optional result count (1–20), optional source filter
- Embeds the query via Workers AI (`@cf/baai/bge-base-en-v1.5`) — in-process, no HTTP call
- Queries Cloudflare Vectorize with the embedding vector — in-process binding
- Returns ranked results with: chunk ID, relevance score (cosine similarity),
  title, snippet, breadcrumb path, URL, source, word count
- Does NOT return full document text — keeps responses lightweight so the LLM can
  decide which results are worth fetching in full

**Tool 3: `get_aps_doc`** — full document retrieval
- Takes an array of chunk IDs (from search results)
- Fetches full vectors by ID from Vectorize (`getByIds`)
- Returns the complete document text with resolved URLs and heading anchor links
- The heading anchors are extracted from h2/h3 in the markdown and turned into
  deep-link URLs, giving the LLM section-level citation ability

**Tool 4: `search_aps_blog`** — blog post search
- Queries the APS community search endpoint (public GraphQL proxy at `aps.autodesk.com`)
- Hardcoded to the `Blogs` content type
- Returns titles, summaries, URLs, authors
- Useful for tutorials, announcements, and release notes

**Tool 5: `search_aps_stackoverflow`** — Q&A search
- Same underlying search endpoint as `search_aps_blog` (shared helper function)
- Hardcoded to the `Questions` content type
- Returns titles, summaries, URLs, authors
- Useful for troubleshooting, code examples, and community solutions

Tools 4 and 5 are the only tools that make external HTTP calls. They share a single
`searchApsCommunity` helper that handles GraphQL query construction, fetch, response
parsing, and formatting — the only difference is the type filter string passed in.

### Why the layered approach

The search → retrieve separation is intentional. Semantic search returns lightweight metadata
for many results (cheap, fast). The LLM reads the metadata, decides which 1–3 results look
most relevant, and calls `get_aps_doc` only for those. This mirrors how a GraphRAG system
would provide structural hints first and drill down on demand, but without the complexity
of a graph database — the breadcrumb metadata from TOC walking provides the structural context.

The glossary-first pattern solves a specific problem: APS documentation is dense with acronyms
(ACC, BIM 360, DM, MD, SSA, 2LO, 3LO) that a general-purpose LLM would not understand or
would confuse with unrelated concepts. Priming with the glossary ensures search queries use
the correct terminology.

### Deployment

```
Worker:     aps-docs-mcp
Endpoint:   https://aps-docs-mcp.<subdomain>.workers.dev/mcp
Transport:  Streamable HTTP (MCP protocol)
Bindings:   AI (Workers AI), VECTORIZE (aps-docs index)
```

No environment variables, no secrets, no API keys needed at runtime.

---

## How the Two Components Relate

Both live in a single monorepo (`aps-docs-mcp`) but are independent components with
different languages and runtimes:

```
aps-docs-ingest/                       aps-docs-mcp/
────────────────                       ─────────────
Runs: locally, on demand               Runs: Cloudflare edge, always on
Language: Python                        Language: TypeScript
Purpose: populate the vector DB         Purpose: query the vector DB

     scrape → chunk → embed                   embed query
            ↓                                      ↓
     vectors.ndjson                          Vectorize query
            ↓                                      ↓
     wrangler vectorize insert              return results
            ↓                                      ↑
     Cloudflare Vectorize ──────────────────────────┘
        (aps-docs index)
```

They share:
- **The same embedding model** — `BAAI/bge-base-en-v1.5` (768-dim) used at both ingest
  and query time to ensure vector space alignment
- **The same Vectorize index** — `aps-docs`, written by the ingestor, read by the Worker
- **The same glossary** — `glossary-kb.md` lives in the MCP server and documents the URL
  structure that the ingestor was designed around
- **The same metadata schema** — source, title, breadcrumb, snippet, document, toc_path,
  word_count, chunk_index, total_chunks

They are decoupled:
- The ingestor has no knowledge of the MCP protocol or tool definitions
- The MCP server has no knowledge of how documents were scraped or chunked
- Either can be updated independently — the Vectorize index is the contract between them
- The ingestor could be replaced with any pipeline that produces the same NDJSON schema
- The MCP server could add new tools without touching the ingestor

---

## Current Status

- [x] Ingestor: full pipeline working (scrape → chunk → embed → NDJSON → Vectorize upload)
- [x] MCP server: deployed and serving all 5 tools on Cloudflare Workers
- [x] ~4,800 vectors indexed across 25 API families
- [x] Tested with Cursor, Claude Code, and Kimi Code
- [x] Migrated off Daytona/ChromaDB/Nomic — all three services decommissioned
- [x] Consolidated into single monorepo (`aps-docs-mcp`)
