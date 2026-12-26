# Findings

Observed on 26 December 2026 on macOS, and the same on x86-64 Linux in CI. The tests in
`tests/test_integrations.py`, `tests/test_phase2_integrations.py` and `tests/test_qdrant.py` assert
these results, so a change upstream shows up as a failing test.

| Component | Version |
|---|---|
| `llama-index-core` | 0.14.26. In-memory results were also checked on 0.14.23 |
| `langchain-core` | 1.9.6 |
| `llama-index-vector-stores-qdrant` | 0.11.0 |
| `qdrant-client` and Qdrant server | 1.21.0 |

## Real database: LlamaIndex pipeline writing to Qdrant

| Strategy | Fault at | `failed-replacement` | `failed-initial-ingestion` | `delete-during-indexing` | `interrupted-update` | `out-of-order-update` |
|---|---|---|---|---|---|---|
| `upserts` | `embed` | violation | pass | violation | violation | violation |
| `upserts` | `partial-write` | violation | violation | violation | violation | violation |
| `upserts` | `commit` | violation | violation | violation | violation | violation |
| `duplicates_only` | `embed` | no replacement | violation | violation | no replacement | no replacement |
| `duplicates_only` | `partial-write` | no replacement | violation | violation | no replacement | no replacement |
| `duplicates_only` | `commit` | no replacement | pass | violation | no replacement | no replacement |

"No replacement" is reported as incomplete: this strategy does not replace changed documents.

These results describe the LlamaIndex pipeline and the way the adapter composes deletion. **None of
them is a Qdrant defect.** Qdrant stored and deleted what it was asked to. It has no transaction that
covers the vectors and a separate document store.

## In-memory libraries

| Adapter | Fault at | `failed-replacement` | `failed-initial-ingestion` | `delete-during-indexing` | `interrupted-update` | `out-of-order-update` |
|---|---|---|---|---|---|---|
| LlamaIndex, `upserts` | `embed` | violation | pass | violation | violation | violation |
| LlamaIndex, `upserts` | `commit` | violation | violation | violation | violation | violation |
| LlamaIndex, `duplicates_only` | `embed` | no replacement | violation | violation | no replacement | no replacement |
| LlamaIndex, `duplicates_only` | `commit` | no replacement | pass | violation | no replacement | no replacement |
| LangChain | `embed` | pass | pass | violation | pass | violation |
| LangChain | `commit` | pass | pass | violation | pass | violation |
| LangChain, `batch-size=1` | second `embed` or `partial-write` | violation | pass | violation | violation | violation |

The in-memory LlamaIndex store adds all chunks in one step, so it has no `partial-write` boundary.
LangChain has one only with `batch-size=1`.

## Defects

### Already reported upstream

Both issues were open when checked, as was a proposed fix,
[#22640](https://github.com/run-llama/llama_index/pull/22640), which had been marked stale.

- **[#22639](https://github.com/run-llama/llama_index/issues/22639)**: with `upserts`, the pipeline
  deletes the old vectors before transformations run. If embedding fails, the document is gone from
  the index until a retry succeeds.
- **[#22638](https://github.com/run-llama/llama_index/issues/22638)**: with `duplicates_only`, the
  document hash is stored before transformations run. If embedding fails, retries skip the document.

The [proof of concept](../rag-ingestion-resilience-poc/README.md) found both first.

### Reported from this project: duplicate chunks after a docstore failure

Filed as [#25164](https://github.com/run-llama/llama_index/issues/25164). With `upserts`, if the docstore write fails after the vector write, a retry adds the same chunks
again. The new pipeline object finds no hash for the document, and default node ids are random. The
duplicates stay, because later runs skip the document. Qdrant showed the same result, including when
the failure came between two write batches.

- **Affected, script run on published wheels:** 0.14.12, 0.14.18, 0.14.23 and 0.14.26.
- **Not affected, script run:** 0.14.0 and 0.14.1.
- **Not run:** every other version.

With `duplicates_only`, a failure between two batches has a different result: the document stays
partly indexed, because its hash is already stored and every retry skips it. This has the same cause
as #22638.

Run the [standalone script](../repros/llamaindex_docstore_failure_duplicates.py), which does not use
RAG Mamori. [Notes on the report](upstream/llamaindex-25164.md) cover related issues and an attempt at a
fix.

## Behaviour your application must handle

I found no documented guarantee against the following in either library, so these are not listed as
library defects.

- **Deletion during indexing (both).** Indexing does not check again whether the document still
  exists before it writes, so a deletion that lands in between is undone. The adapters compose the
  deletion from public calls. With LlamaIndex at `commit`, the vectors are removed but the document
  hash is written afterwards. Only the manifest check catches this.
- **Out-of-order updates (both).** If an update to revision 2 is still running when revision 3 is
  indexed, and then finishes, chunks of revision 2 stay next to revision 3. Submitting revision 3
  again repaired the index in every case tested.
- **Interrupted updates (LlamaIndex).** Cancelling an update loses the previous revision, for the same
  reason as #22639.
- **Updates larger than one batch (LangChain).** Incremental cleanup removes old chunks after each
  batch. If a later batch fails or is cancelled, the old revision is gone and only part of the new one
  is indexed until a retry succeeds. An update that fits in one batch is not affected.

The LangChain results for out-of-order and multi-batch updates were also reproduced with scripts
that use only `langchain-core`.

## Reading the `commit` results

- LlamaIndex fails `failed-replacement` at `commit` because the old revision is gone. At that point
  the new revision is already in the index, so users are not left without an answer. Whether that is
  acceptable is a policy question.
- LangChain keeps both revisions in the index until the retry. Its documentation says users may see
  duplicated content during indexing, so this is advisory unless you use `--strict-isolation`.

## Reproduce

```sh
python -m pip install '.[llamaindex,langchain,qdrant]' -c constraints/qdrant.txt
mamori run --adapter llamaindex --scenario all --boundary commit
mamori run --adapter langchain --scenario all
mamori run --adapter langchain --scenario all --option batch-size=1 --boundary partial-write --occurrence 2
mamori run --adapter qdrant --scenario all --boundary partial-write
mamori run --adapter qdrant --option strategy=duplicates_only --scenario failed-initial-ingestion
python repros/llamaindex_docstore_failure_duplicates.py
```

For the older LlamaIndex release, use a new environment and `-c constraints/llamaindex-0.14.23.txt`
with only the `llamaindex` extra.
