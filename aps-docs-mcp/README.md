# aps-docs-mcp — APS Docs MCP Server (Cloudflare Worker)

A remote MCP server deployed on Cloudflare Workers that provides semantic search over Autodesk Platform Services (APS) documentation. Powered by Cloudflare Vectorize and Workers AI.

## Tools

| Tool | Description |
|------|-------------|
| `get_aps_glossary` | Returns APS acronyms and terminology. Call once before searching. |
| `search_aps_docs` | Semantic search over APS docs. Returns ranked results with metadata. |
| `get_aps_doc` | Retrieve full document text for chunk IDs returned by search. |
| `search_aps_blog` | Search APS blog posts for tutorials, announcements, and release notes. |
| `search_aps_stackoverflow` | Search APS Stack Overflow Q&A for troubleshooting and code examples. |

## Quick Start — Use the Hosted Sample

A sample MCP server is already running on Cloudflare. Just point your AI tool at it:

### Cursor

Add to `.cursor/mcp.json` (project-level) or `~/.cursor/mcp.json` (global):

```json
{
  "mcpServers": {
    "aps-docs": {
      "type": "streamableHttp",
      "url": "https://aps-docs-mcp.rfbc47gs4p.workers.dev/mcp"
    }
  }
}
```

Restart Cursor after saving.

### Claude Code

```bash
claude mcp add --transport http aps-docs https://aps-docs-mcp.rfbc47gs4p.workers.dev/mcp
```

### Kimi Code

```bash
kimi mcp add --transport http aps-docs https://aps-docs-mcp.rfbc47gs4p.workers.dev/mcp
```

## Build & Deploy Your Own

This folder lives inside a monorepo. To clone just the MCP server:

```bash
git clone --filter=blob:none --sparse https://github.com/wallabyway/aps-docs-mcp.git
cd aps-docs-mcp
git sparse-checkout set aps-docs-mcp
cd aps-docs-mcp
npm install
```

Log in to Cloudflare (one-time), then run locally or deploy:

```bash
npx wrangler login          # one-time auth
npx wrangler dev             # local dev server at http://localhost:8787/mcp
npx wrangler deploy          # deploy to Cloudflare Workers
```

To point Cursor at your local dev server, add a second entry to `.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "aps-docs-dev": {
      "type": "streamableHttp",
      "url": "http://localhost:8787/mcp"
    }
  }
}
```

## Architecture

- **Runtime**: Cloudflare Workers (V8 isolate, ~5ms cold start)
- **Embedding**: `@cf/baai/bge-base-en-v1.5` via Workers AI (768 dimensions)
- **Vector store**: Cloudflare Vectorize (`aps-docs` index)
- **MCP transport**: Streamable HTTP via `createMcpHandler` from `agents/mcp`
- **Framework**: `@modelcontextprotocol/sdk` + Zod for tool schemas
