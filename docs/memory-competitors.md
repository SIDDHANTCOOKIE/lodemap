# Supermemory and Mem0: open-source status, how they work, and where they are weak (2026-10-21)

**Labels:** [SR] self-reported · [IM] independently measured · [UV] unverified · [src] read from source code

## Open-source status (the user's rule: OSS versions only)

### Supermemory
**The engine is not open source.**
- **What the MIT repo contains:** SDKs, UI, plugins, and an MCP Cloudflare Worker.
- **The self-host server is closed.** The docs say it is "built from a separate, non-public codebase". It is free under a "lite license" capped at 10,000 documents [SR].
- **The self-host version is weaker than the cloud:**
  - Memory extraction uses your own LLM, not their proprietary learner-1 model.
  - No MCP and no connectors.
  - Telemetry is on by default.
  - The v0.0.9 server runs only on darwin and linux (native Windows is stuck on 0.0.8).
  - Users report out-of-memory crashes (#1826).
- **The Claude Code plugin against a self-host server:** only the hooks work (SessionStart profile, per-prompt recall, Stop capture). On self-hosted servers, recall returns empty results (#106, open).

### Mem0
**The library is open source (Apache-2.0, `pip install mem0ai`).** It runs locally with Ollama for the LLM and embeddings, plus Qdrant, Chroma or FAISS as the vector store.
- **Benchmark numbers don't apply to OSS.** The headline results (LoCoMo 92.5, LongMemEval 94.4 [SR]) come from the managed platform's "proprietary optimizations", which are not in the OSS package.
- **No official local integration for Claude Code:**
  - The official MCP server and Claude Code plugin are cloud-only.
  - The OpenMemory local MCP is deprecated.
  - A PR adding self-host hooks was closed unmerged on 2026-09-11.
- **Best fully-local option:** the community project `elvismdev/mem0-mcp-selfhosted` (MIT), running Qdrant + Ollama (`bge-m3` embeddings, `qwen3:14b` at about 7–8 GB VRAM [UV]).

## How Supermemory works for coding
- **It does not index code.** There is no AST, no symbols and no code embeddings.
  - `/supermemory:index` is a prompt that makes Claude explore the repo and save a few summary memories.
  - Everything else is semantic recall of past conversation turns.
- **SessionStart:** injects up to 10 profile bullets [src].
- **Per prompt:** injects up to 5 recall bullets of 300 characters each, about 375 tokens, at a fixed 0.55 similarity floor [src].
  - #131: 92% of prompts that needed no memory still got about 4 injected memories [UV].
  - Raising the floor was declined as "intended".
- **Stop:** sends the transcript delta to their server [src]. Secrets are redacted by regex only (#122, #135).

## Benchmark claims
- **LongMemEval-S [SR]:** the numbers drift between reports.
  - 81.6% QA (gpt-4o) → "95% Recall@15" → "97% Recall@20 with aggregation". The metric changed along the way.
  - The "99% ASMR" result was later called a parody.
- **LoCoMo [IM, by competitor Graphify]:** 49.7% QA when self-hosted.
  - Ingest cost $15.67, against $1.40 for Graphify.
- **Coding, SWE-ContextBench [IM, academic, n=99]:**

  | Setup | Resolved |
  |---|---|
  | No memory | 26.26% |
  | Mem0 | 24.24% |
  | Supermemory | 30.30% |

- **SMFS file agent [SR]:** 53.8% fewer tokens on personal and document corpora, not code. The paper is internally inconsistent about n (440 vs 220).

## Weaknesses to beat
1. Not code-aware.
2. Closed or cloud engine.
3. Privacy: full transcripts are sent.
4. Recall noise on almost every prompt.
5. Silent fail-open on latency spikes: hooks have 3–4 s budgets (#134).
6. Asynchronous memory that is stale right after writing.
7. Cost surprises: duplicate re-billing used up a free month in one day (#130).
8. Setup friction.
9. Benchmark credibility.

## Sources
- github.com/supermemoryai/claude-supermemory (source, plus issues #106, #111, #119, #122, #130, #131, #134, #135, #146)
- supermemory.ai/docs/self-hosting/*
- github.com/supermemoryai/supermemory/releases and issue #1826
- supermemory.ai/research/longmembench/
- supermemory.ai/pricing
- arxiv.org/html/2602.08316v3
- github.com/Graphify-Labs/graphify/blob/v8/BENCHMARKS.md
- github.com/mem0ai/mem0 (#5413, PR #6761)
- github.com/elvismdev/mem0-mcp-selfhosted
- docs.mem0.ai/open-source/overview
