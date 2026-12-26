# RAG ingestion resilience — proof of concept

[日本語](README.ja.md)

## Background

Document ingestion can appear successful while indexed content is incomplete,
or an unsuccessful update can make previously searchable content disappear.
The motivation is to help teams operating knowledge assistants verify update,
retry and deletion behavior before deploying changes. This is particularly
relevant to internal Japanese-language knowledge bases containing frequently
revised policy documents, manuals and procedures. All examples here use
synthetic documents; no employer or customer data is included.

The tentative project is a reusable Python scenario runner for testing failure
recovery and index lifecycle guarantees in isolated RAG environments. It
complements static retrieval quality evaluation and source/index audits.
This is a local validation prototype, not a released or production-ready tool.

## Run

Python 3.12 was used for verification. The local model has no external
dependencies. Run from this directory:

```sh
python -m unittest -v
python harness.py control
python harness.py mutants
```

The control should exit 0; the deliberately faulty models should exit 1.
To reproduce against actual LlamaIndex in a disposable virtual environment:

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-0.14.23.txt
python harness.py llamaindex
python -m pip install -r requirements-0.14.26.txt
python harness.py llamaindex
```

The frozen dependency sets describe the tested Linux environment; for another
platform, if a frozen dependency is unavailable, use a fresh environment and
install `llama-index-core==0.14.23` or `==0.14.26` directly, recording resolved
versions. No LLM service, API key, live database or cloud account is required.
Only mock embeddings and LlamaIndex's in-memory stores are used.

Exit codes: 0 all checks pass, 1 observed invariant violation, 2 incomplete
verification (including unexpected exceptions). Reports contain only test names,
counts and error class names. The fixture is designed for synthetic data only.

## Results

| Scenario | Control model | Fault-injected model | Actual LlamaIndex 0.14.23 / 0.14.26 |
|---|---|---|---|
| Previously indexed version survives failed update | Pass | Violation | Violation / violation |
| Failed first ingestion remains retryable | Pass | Violation | Violation / violation |
| Delete during a pending index write | Pass | Violation | Not tested |

Four harness unit tests passed. JSON reports in this archive are actual runs,
not example output. In both upstream versions 1 old vector ID was expected to
survive the failed update, 0 did. In both versions the failed initial ingestion
left a hash recorded and its healthy retry returned 0 nodes instead of 1.

The SQLite deletion model represents a stale write after deletion, yielding
orphan index entries which consume the top-k budget before filtering.
It is a deterministic sequential interleaving, not a real concurrent Dify run.
The reference model is only a positive control for these schedules, not a
complete implementation of a distributed ingestion service.

## Evidence and scope

- LlamaIndex [#22639](https://github.com/run-llama/llama_index/issues/22639)
  and [#22638](https://github.com/run-llama/llama_index/issues/22638):
  independently reproduced behavior described by existing reports; both were
  open when checked. The test scenarios are inspired by those reports.
- Dify [#44363](https://github.com/langgenius/dify/issues/44363):
  reported an in-flight deletion causing orphaned entries and fewer retrieval
  results; the issue is closed. The SQLite model tests that failure class only.
- RAGFlow [#9109](https://github.com/infiniflow/ragflow/issues/9109):
  reported deleted content remaining searchable. Not reproduced here.

Related work: [RAG Preflight](https://pypi.org/project/rag-ingestion-preflight/)
checks extraction coverage and guards planned updates;
[rag-core](https://kaanarici.github.io/rag-core/docs/sync) offers ingestion and
reconciliation primitives; the research paper
[When Knowledge Changes](https://arxiv.org/abs/2607.26843) explores
metamorphic RAG testing under corpus changes. The latter is especially close
and merits a full comparison before public release. We did not execute these
alternatives. A lack of an exact match in a search does not establish novelty.

Next validation gate: implement reusable adapter and fault-hook interfaces,
with a real second backend and deterministic asynchronous barriers. Demonstrate
that the same scenario can run against different implementations, with
independently observed inventory and retrieval. Test a healthy implementation
as well as real faulty versions. Add upstream regression tests or contribute
to existing tooling if broader reuse cannot be demonstrated.

Do not run destructive scenarios on production data. No repository, package,
issue, comment, pull request or release was created by this prototype.
