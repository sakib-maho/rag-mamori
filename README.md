# RAG Mamori (RAG守り)

[日本語](https://github.com/sakib-maho/rag-mamori/blob/main/README.ja.md)

RAG Mamori tests what happens to your documents when RAG ingestion goes wrong. It makes an
ingestion step fail or pause at an exact point, then checks the index to see whether the right
revision is there, whether anything was duplicated, and whether deleted content is really gone.

It is a test tool that runs on synthetic documents in throwaway environments. It is not a chatbot,
an ingestion framework, an LLM evaluator or a production monitor.

**Status:** 0.1.0 is an alpha release. The API and report format may change. It is tested with Python
3.11, 3.12 and 3.13 on Linux (x86-64) and macOS (arm64), not on Windows. Read the
[limitations](#limitations) before you rely on it.

## Try it

Python 3.11 or later. The core has no dependencies.

```sh
python -m pip install rag-mamori
mamori demo --profile healthy   # exit 0
mamori demo --profile faulty    # exit 1
```

The demo uses a small built-in system. The faulty profile has deliberate defects, so you can see what
a finding looks like. This is part of its output:

```text
VIOLATION  delete-during-indexing: A document deleted during indexing stays deleted
    violation  after-resume:commuting-allowance-draft physical/no-orphaned-chunks: expected 0, observed 3
    violation  after-resume:commuting-allowance-draft retrieval/deleted-document-not-served: expected 0, observed 3
result: violation (exit 1)
```

The document was deleted, but three of its chunks are still stored and still found by search. Runs are
repeatable: the same versions give the same report, and `mamori replay` checks that.

Run the same contracts against real libraries. No API key or network access is needed.

```sh
python -m pip install 'rag-mamori[llamaindex,langchain]'
mamori run --adapter llamaindex --json report.json --junit junit.xml
mamori run --adapter langchain
mamori replay report.json
```

Run them against a real [Qdrant](https://qdrant.tech/) server. This needs a local Docker daemon. The
server runs in a container created for the test and removed afterwards. You cannot point it at an
existing server.

```sh
python -m pip install 'rag-mamori[qdrant]'
docker pull "$(python -c 'from mamori.integrations.qdrant_server import IMAGE; print(IMAGE)')"
mamori run --adapter qdrant --scenario all --boundary partial-write
```

To install the exact library versions that were tested, add `-c` with a constraints file. The file below
is for Python 3.12 and 3.13. For 3.11, use `python-3.11.txt`.

```sh
python -m pip install 'rag-mamori[llamaindex,langchain,qdrant]' \
  -c https://raw.githubusercontent.com/sakib-maho/rag-mamori/v0.1.0/constraints/qdrant.txt
```

| Exit code | Meaning |
|---|---|
| 0 | Every mandatory check passed |
| 1 | At least one confirmed violation |
| 2 | Something mandatory could not be verified. This takes precedence over 1 |

## Background and motivation

I work professionally on RAG systems. In that work, answer quality gets most of the testing
attention, while ingestion is often treated as finished once the job succeeds. I wanted a small,
repeatable way to ask a different question: if this update fails halfway, what will users be able
to find?

It began as a [proof of concept](https://github.com/sakib-maho/rag-mamori/blob/main/rag-ingestion-resilience-poc/README.md) that reproduced two reported
LlamaIndex bugs with injected failures. That worked, so I turned it into a tool that can test other
pipelines and a real vector database.

The name comes from the Japanese word *mamori* (守り), which means protection.

Public bug reports show the question is worth asking:

- An update that fails during embedding can remove the revision that was already searchable
  ([LlamaIndex #22639](https://github.com/run-llama/llama_index/issues/22639)).
- A first ingest that fails can be remembered as done, so every retry skips the document
  ([LlamaIndex #22638](https://github.com/run-llama/llama_index/issues/22638)).
- A document deleted while it is being indexed can leave entries behind
  ([Dify #44363](https://github.com/langgenius/dify/issues/44363)).
- Users have also reported duplicate chunks after a retry
  ([Dify #31951](https://github.com/langgenius/dify/issues/31951)) and deleted files that still
  appear in search ([RAGFlow #9109](https://github.com/infiniflow/ragflow/issues/9109)).

This project is based only on public reports and synthetic data. It contains no employer or
customer information and does not describe any incident at a company I have worked for.

## The contracts

| Contract | What happens | What must be true |
|---|---|---|
| `failed-replacement` | Revision 2 fails during ingest, then is retried | Revision 1 stays available, or the system reports that it is unavailable, depending on the policy you choose. After recovery only revision 2 exists |
| `failed-initial-ingestion` | The first ingest fails, then is retried several times | The document is indexed once and completely, with no duplicate chunks |
| `delete-during-indexing` | Ingest is paused, the document is deleted, ingest resumes | No chunks, search results or bookkeeping entry for that document remain |
| `interrupted-update` | An update is cancelled halfway, then retried | Same as `failed-replacement` |
| `out-of-order-update` | An older update finishes after a newer one | Only the newer revision remains |

The first three run by default. Use `--scenario all` for all five.

Faults can be injected at three points, chosen with `--boundary`:

- `embed`: before new vectors exist
- `partial-write`: after some of the document's vectors are written, but not all
- `commit`: after the index write, before the system records the document as done

Checks on the physical index and checks on search results are reported separately. An empty search
result never counts as proof of deletion.

## What it found in the tested versions

Default settings, faults at `embed`. These are observations of specific versions in this harness.

| Contract | Reference, healthy | LlamaIndex core 0.14.26, in memory | LlamaIndex core 0.14.26 with Qdrant 1.21.0 | LangChain core 1.9.6, in memory |
|---|---|---|---|---|
| `failed-replacement` | pass | violation (#22639) | violation (#22639) | pass |
| `failed-initial-ingestion` | pass | pass | pass | pass |
| `delete-during-indexing` | pass | violation | violation | violation |
| `interrupted-update` | pass | violation | violation | pass |
| `out-of-order-update` | pass | violation | violation | violation |

The Qdrant column shows how the LlamaIndex pipeline behaves with a real database. It does not show a
defect in Qdrant.

- **Duplicate chunks after a retry.** With LlamaIndex, if the docstore write fails after the vectors
  are written, a retry stores the same chunks twice. I found no earlier report of this and filed
  [LlamaIndex #25164](https://github.com/run-llama/llama_index/issues/25164). A
  [standalone script](https://github.com/sakib-maho/rag-mamori/blob/main/repros/llamaindex_docstore_failure_duplicates.py) reproduces it without RAG Mamori.
- **Skipped documents.** With the `duplicates_only` strategy, a failed first ingest is never retried
  properly (#22638).
- **Deletion and out-of-order updates.** I found no documented guarantee for these in either library.
  A violation means "your application must coordinate this itself", not "this library has a bug".

All results, including the other boundaries, are in [docs/findings.md](https://github.com/sakib-maho/rag-mamori/blob/main/docs/findings.md).

## What each adapter supports

| | Reference | LlamaIndex | LangChain | Qdrant |
|---|---|---|---|---|
| Storage | SQLite file | In memory | In memory | Real server in Docker |
| `embed`, `commit` faults | yes | yes | yes | yes |
| `partial-write` fault | yes | no | with `--option batch-size=1` | yes |
| Replace a document | yes | `upserts` only | yes | `upserts` only |
| Delete, and check bookkeeping | yes | yes | yes | yes |
| Reports that a document is unavailable | yes | no | no | no |
| Ownership verified with the target | no | no | no | yes |
| Tested on Python 3.11, 3.12 and 3.13 | yes | yes | yes | yes |
| Tested on Linux (x86-64) | yes | yes | yes | yes |
| Tested on macOS (arm64) | yes | yes | yes | yes |

On macOS the integrations were tested with Python 3.12 and 3.13, and the core with all three versions.
Windows is untested. Anything an adapter does not support is reported as incomplete.

## Cost of a run

A scenario takes about 1 to 5 ms with the in-memory and reference adapters, and 100 to 130 ms with
Qdrant once its container is running. These numbers describe the test tool, not the speed of the
libraries or the database. See [docs/benchmarks.md](https://github.com/sakib-maho/rag-mamori/blob/main/docs/benchmarks.md).

## Why this matters for Japanese enterprise knowledge systems

Internal assistants in Japan often answer from company rules (社内規程), manuals and notices that
are revised on a schedule and replaced as whole documents. In that setting, stale content gives a
plausible wrong answer. If the commuting allowance limit moved from 20,000 to 30,000 yen, an
assistant that still finds the old rule quotes the wrong amount. If an unpublished draft was
uploaded by mistake and deleted, it must not stay searchable.

The built-in documents model these cases in Japanese: an obsolete commuting allowance rule, its
revision, and an unpublished draft. The company and every amount are fictional.

## Alternatives

I read the public documentation of these projects in December 2026 and did not run them.

| Project | What it is for | How this differs |
|---|---|---|
| [RAG Preflight](https://pypi.org/project/rag-ingestion-preflight/) | Checks extraction coverage and plans safe re-ingestion before your application writes | Mamori breaks a running ingest and inspects the index afterwards. The two complement each other |
| [When Knowledge Changes](https://arxiv.org/abs/2607.26843) ([code](https://github.com/dbr7/RAG-metamorphic-mutation)) | Mutates the corpus and checks whether RAG answers stay consistent | Mamori does not use an LLM or judge answers. It checks stored chunks after operational failures |
| [muteval](https://pypi.org/project/muteval/) | Mutation testing for LLM evaluation suites | Tests the evals, not the ingestion lifecycle |
| [rag-core](https://kaanarici.github.io/rag-core/docs/sync) | An ingestion engine with idempotent ingest and reconciliation primitives | A system that could be tested, not a test tool |

If you need extraction checks, use RAG Preflight. If you need to know whether answers survive
corpus changes, use the metamorphic testing work. A few searches of GitHub, PyPI and the web did
not turn up a tool with this exact scope. That is not proof that none exists.

## Test your own pipeline

Write an adapter that implements a few small protocols, and call
`await env.faults.reach(Boundary.EMBED)` at the point where embedding is requested.
[examples/custom_adapter.py](https://github.com/sakib-maho/rag-mamori/blob/main/examples/custom_adapter.py) is a complete example, and
[examples/github-actions.yml](https://github.com/sakib-maho/rag-mamori/blob/main/examples/github-actions.yml) shows a CI job.

```sh
mamori run --adapter my_package.my_adapter:factory
```

Declare only what your system supports. Anything a contract needs and cannot observe is reported as
incomplete, never as a pass.

If your adapter talks to a server, register its credentials with `env.secrets.add(value)` so that they
are removed from reports, and implement `verify_ownership()` to prove that the target was created for
the test. [examples/qdrant_shared_server.py](https://github.com/sakib-maho/rag-mamori/blob/main/examples/qdrant_shared_server.py) shows how to run many
scenarios against one Qdrant container.

## Limitations

- Qdrant is the only real database tested, as a single server with the LlamaIndex async pipeline and
  an in-memory document store. Results do not carry over to other databases, the sync APIs, Qdrant
  clusters or a persistent document store.
- LangChain with Qdrant is not supported yet, because of a version conflict.
- `interrupted-update` cancels a task. It does not kill the process.
- Dify and RAGFlow are cited as motivation. They have not been tested.
- A system that makes deletion wait for a running ingest cannot finish the deletion contract. It
  reaches the deadline and is reported as incomplete.
- One operation is paused at a time. This is not a general concurrency explorer.
- The deadline cannot interrupt an adapter that blocks the event loop.
- Adapters are trusted code. Only in-process, temporary-file and loopback targets are accepted, but an
  adapter can describe its target incorrectly. [SECURITY.md](https://github.com/sakib-maho/rag-mamori/blob/main/SECURITY.md) lists what this cannot
  guarantee.
- Passing means these schedules passed. It is not proof of correctness.

## More

[Architecture](https://github.com/sakib-maho/rag-mamori/blob/main/docs/architecture.md) · [Findings](https://github.com/sakib-maho/rag-mamori/blob/main/docs/findings.md) ·
[Benchmarks](https://github.com/sakib-maho/rag-mamori/blob/main/docs/benchmarks.md) · [Roadmap](https://github.com/sakib-maho/rag-mamori/blob/main/docs/roadmap.md) · [Security](https://github.com/sakib-maho/rag-mamori/blob/main/SECURITY.md) ·
[Contributing](https://github.com/sakib-maho/rag-mamori/blob/main/CONTRIBUTING.md) · [Changelog](https://github.com/sakib-maho/rag-mamori/blob/main/CHANGELOG.md)

MIT License. Copyright (c) 2026 Md Robiul Islam Sakib.
