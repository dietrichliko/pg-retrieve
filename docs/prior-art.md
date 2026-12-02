# Prior art

What the projects named in CLAUDE.md actually do, verified against their repositories
on 2026-11-16. This records design decisions worth copying or rejecting; the spec in
`docs/spec.md` is authoritative.

## qmd (tobi/qmd)

MIT, TypeScript, SQLite with FTS5 and sqlite-vec, local GGUF models through
node-llama-cpp. Active and widely used.

Pipeline:

- **Chunking.** About 900 tokens with 15% overlap, counted as characters (900 × 3 =
  2,700) in the DELPHI indexes, not with the tokenizer (spec 12.11). Break points are scored, preferring
  headings, code fences, horizontal rules and paragraph boundaries. Never breaks inside
  a code block. Optional tree-sitter chunking for source code (not needed here).
- **Query expansion.** A fine-tuned 1.7B model emits typed sub-queries: `lex` goes to
  BM25, `vec` and `hyde` go to vector search. The original query is also sent to both
  legs, with double weight in fusion.
- **Fusion.** Reciprocal Rank Fusion with k=60, plus a small bonus for top-ranked hits.
  The top 30 candidates go on to reranking.
- **Rerank.** Qwen3-Reranker-0.6B cross-encoder using yes/no logprobs. The final score
  blends retrieval rank and reranker score with position-aware weights, so the top
  retrieval hits keep more influence than the tail.
- **Metadata filters.** Frontmatter under `qmd.metadata`, queried with a typed JSON
  expression tree. Discovery commands list keys and value counts.
- **MCP tools.** `query` (typed sub-queries, filters, limit, score threshold, rerank
  toggle), `get` (by path or docid, with line ranges), `multi_get`, `status`,
  `metadata`. Transports: stdio and HTTP (`/mcp`, `/query`, `/metadata`, `/health`).
  The HTTP transport validates `Origin` and `Host` against DNS rebinding.
- **Models.** embeddinggemma-300M for embeddings, qwen3-reranker-0.6b, and a fine-tuned
  query-expansion model. An OpenAI-compatible remote embedding endpoint is supported.

What pg-retrieve takes from it: the chunker parameters, typed `lex`/`vec` queries,
RRF with k=60 and the original query in both legs, the rerank toggle per request, and
the `get` with line ranges. What it drops: `hyde` sub-queries (cost on a gateway LLM),
the cross-encoder (no such endpoint), and SQLite.

## picoqmd (altSeneca/picoqmd)

Go reimplementation of qmd for small machines. Same models and pipeline. Brute-force
vector search, no chunking yet, small community. Useful only as confirmation that the
qmd pipeline shape is portable.

## ehc-io/qmd

A fork of tobi/qmd with the same architecture and MCP tools (`qmd_search`,
`qmd_vector_search`, `qmd_deep_search`, `qmd_get`, `qmd_multi_get`, `qmd_status`).
Nothing additional to learn.

## lazyqmd

A terminal UI over the qmd MCP daemon. It confirms the collection model and the HTTP
daemon mode, nothing more.

## hybrid-rag and pg-hybrid-search

Not yet verified against their repositories. Add findings here when checked.

## Agentic hybrid RAG for muon-collider literature (arXiv:2606.10381)

R. Jiang et al., "Agentic hybrid RAG for evidence-grounded muon collider analysis",
JINST 21 (2026) P11041, doi:10.1088/1748-0221/21/11/P11041. Code (MIT):
github.com/AItutorialjrb/RAG_muon_JINST; corpus, indexes and benchmarks:
huggingface.co/datasets/Ruobingjiang/AI_muon_collider_RAG. Paper and code read
2026-12-02 (code at commit e2cce2e).

Python prototype over 219 papers (5,813 chunks), everything in memory:

- Chunks of 2,500 characters with 250 overlap; no headings, no page provenance.
- BM25 with `rank_bm25` and a regex tokenizer, no normalisation; all-MiniLM-L6-v2
  (384 dimensions) in a flat FAISS index.
- Weighted RRF, k 60, dense 0.9 and lexical 0.1, chosen by a sweep.
- "Agentic" expansion: query type and domain tags, subqueries searched with the hybrid
  retriever and merged by RRF. The top 5 of the original query are protected; subquery
  results compete for the remaining places, ordered by a lexical-overlap blend or a
  cross-encoder.
- Answers and judging by GPT-OSS-120B.

Reported: hybrid barely beats dense (MRR 0.84 against 0.81, BM25 alone 0.35); the
agentic step raises key-point coverage of answers from 55% to 79% (40 questions); the
best retriever did not give the best answers.

The code differs from the paper: the paper describes LLM prompts for decomposition, the
code uses keyword rules with hand-written subqueries per topic, and takes the query type
from the benchmark annotation when present. The agentic gains may not transfer.

Taken over: per-leg weights in fusion and protection of the original query's top hits
(`docs/spec.md` 13.6), both off by default until the evaluation decides. Their 0.9/0.1
balance says little about ours, given their unnormalised BM25 over long chunks.
