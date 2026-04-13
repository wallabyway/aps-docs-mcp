import { createMcpHandler } from "agents/mcp";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { z } from "zod";
import glossary from "./glossary-kb.md";

interface Env {
  AI: Ai;
  VECTORIZE: VectorizeIndex;
}

const HTML_BASE = "https://developer.doc.autodesk.com/bPlouYTd/";

function headingAnchors(content: string, baseUrl: string): string[] {
  if (!baseUrl) return [];
  const links: string[] = [];
  for (const line of content.split("\n")) {
    const m = line.match(/^(#{2,3})\s+(.+)/);
    if (m) {
      const text = m[2].trim();
      let slug = text.toLowerCase().replace(/[^a-z0-9\s-]/g, "");
      slug = slug.replace(/\s+/g, "-").replace(/^-+|-+$/g, "");
      links.push(`  - [${text}](${baseUrl}#${slug})`);
    }
  }
  return links;
}

function createServer(env: Env) {
  const server = new McpServer({ name: "APS Docs", version: "1.0.0" });

  server.tool(
    "get_aps_glossary",
    "Return APS acronyms like [CAD Civil Revit Build IFC RFI ACC BIM360 SSA APS AEC AECDM DX Auth 3LO 2LO]. " +
      "Call this once before searching to understand APS-specific language.",
    {},
    async () => ({
      content: [{ type: "text" as const, text: glossary }],
    }),
  );

  server.tool(
    "search_aps_docs",
    "Semantic search over APS documentation. Returns ranked results with relevance scores " +
      "(0-1, cosine similarity) and lightweight metadata (title, snippet, breadcrumb) -- not " +
      "full document text. Results are probabilistic; lower-ranked results may still be relevant. " +
      "Use get_aps_doc with returned IDs to fetch full content for the most relevant hits. " +
      "For APS terminology and acronyms, call get_aps_glossary first.",
    {
      query: z.string().describe("Search query"),
      n_results: z.number().min(1).max(20).default(5).describe("Number of results (1-20)"),
      source_filter: z.string().optional().describe("Filter by source ID"),
    },
    async ({ query, n_results, source_filter }) => {
      const embResult = await env.AI.run("@cf/baai/bge-base-en-v1.5", {
        text: [query],
      });
      const vector = embResult.data[0];

      const queryOpts: VectorizeQueryOptions = {
        topK: n_results,
        returnMetadata: "all",
      };
      if (source_filter) {
        queryOpts.filter = { source: source_filter };
      }

      const matches = await env.VECTORIZE.query(vector, queryOpts);

      if (matches.matches.length === 0) {
        return { content: [{ type: "text" as const, text: "No results found." }] };
      }

      let output = `Found ${matches.matches.length} results for: ${query}\n\n`;
      for (const m of matches.matches) {
        const meta = (m.metadata ?? {}) as Record<string, string | number>;
        const relevance = m.score != null ? Math.round(m.score * 1000) / 1000 : 0;
        output += `- **[${m.id}]** (relevance: ${relevance})\n`;
        output += `  Title: ${meta.title || meta.filename || ""}\n`;
        if (meta.snippet) output += `  Snippet: ${meta.snippet}\n`;
        if (meta.breadcrumb) output += `  Path: ${meta.breadcrumb}\n`;
        if (meta.url) output += `  Link: ${meta.url}\n`;
        output += `  Source: ${meta.source || ""} | Words: ${meta.word_count || 0}\n\n`;
      }

      return { content: [{ type: "text" as const, text: output }] };
    },
  );

  server.tool(
    "get_aps_doc",
    "Retrieve full document text for one or more chunk IDs returned by search_aps_docs.",
    {
      doc_ids: z.array(z.string()).describe("Chunk IDs from search results"),
    },
    async ({ doc_ids }) => {
      if (doc_ids.length === 0) {
        return { content: [{ type: "text" as const, text: "No document IDs provided." }] };
      }

      const vectors = await env.VECTORIZE.getByIds(doc_ids);

      if (vectors.length === 0) {
        return {
          content: [{ type: "text" as const, text: "No documents found for the provided IDs." }],
        };
      }

      let output = "";
      for (const v of vectors) {
        const meta = (v.metadata ?? {}) as Record<string, string | number>;
        const url = (meta.url as string) || "";
        const content = (meta.document as string) || "";

        output += `--- [${v.id}] ${meta.title || ""} (source: ${meta.source || ""}) ---\n`;
        if (url) {
          output += `Page: ${url}\n`;
          const anchors = headingAnchors(content, url);
          if (anchors.length > 0) output += "Sections:\n" + anchors.join("\n") + "\n";
        }
        output += "\n" + content + "\n\n";
      }

      return { content: [{ type: "text" as const, text: output }] };
    },
  );

  const searchApsCommunity = async (
    query: string,
    typeFilter: string,
    length: number,
  ): Promise<{ content: Array<{ type: "text"; text: string }> }> => {
    const gql = `{
      search(query: ${JSON.stringify(query)},
        indexes: ["adsk_enterprisesearch_forge"],
        length: ${length},
        offset: 0,
        andFilters: ["metas.type:${typeFilter}"]
      ) {
        nbHits
        hits { title content url type author { displayName } updated }
      }
    }`;

    const resp = await fetch("https://aps.autodesk.com/search/proxy", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: gql }),
    });

    if (!resp.ok) {
      return { content: [{ type: "text", text: `Search failed: HTTP ${resp.status}` }] };
    }

    const json = (await resp.json()) as {
      data?: {
        search?: {
          nbHits?: number;
          hits?: Array<{
            title?: string;
            content?: string;
            url?: string;
            type?: string;
            author?: { displayName?: string };
            updated?: string;
          }>;
        };
      };
    };
    const hits = json.data?.search?.hits ?? [];

    if (hits.length === 0) {
      return { content: [{ type: "text", text: "No results found." }] };
    }

    const strip = (html: string) => html.replace(/<[^>]*>/g, "");
    let output = `Found ${json.data?.search?.nbHits ?? hits.length} results for: ${query}\n\n`;
    for (const hit of hits) {
      output += `- **${strip(hit.title ?? "")}**\n`;
      if (hit.content) output += `  ${strip(hit.content).slice(0, 200)}\n`;
      if (hit.url) output += `  Link: ${hit.url}\n`;
      if (hit.author?.displayName) output += `  Author: ${hit.author.displayName}\n`;
      output += "\n";
    }

    return { content: [{ type: "text", text: output }] };
  };

  server.tool(
    "search_aps_blog",
    "Search APS blog posts on aps.autodesk.com. " +
      "Returns titles, summaries, URLs, and authors. " +
      "Useful for tutorials, announcements, and release notes about APS APIs.",
    {
      query: z.string().describe("Search query"),
      length: z.number().min(1).max(20).default(5).describe("Number of results"),
    },
    async ({ query, length }) => searchApsCommunity(query, "Blogs", length),
  );

  server.tool(
    "search_aps_stackoverflow",
    "Search Stack Overflow questions and answers about APS on aps.autodesk.com. " +
      "Returns titles, summaries, URLs, and authors. " +
      "Useful for troubleshooting, code examples, and community solutions.",
    {
      query: z.string().describe("Search query"),
      length: z.number().min(1).max(20).default(5).describe("Number of results"),
    },
    async ({ query, length }) => searchApsCommunity(query, "Questions", length),
  );

  return server;
}

export default {
  fetch: async (request: Request, env: Env, ctx: ExecutionContext) => {
    const server = createServer(env);
    return createMcpHandler(server)(request, env, ctx);
  },
} satisfies ExportedHandler<Env>;
