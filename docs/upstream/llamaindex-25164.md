# LlamaIndex #25164: duplicate chunks when a retry follows a docstore failure

Reported on 26 December 2026 as [run-llama/llama_index#25164](https://github.com/run-llama/llama_index/issues/25164).
The issue holds the script, root cause, affected versions and workaround. This page records what was
checked before reporting it, and what was learned about a fix. **No pull request has been submitted.**

## Affected versions

| `llama-index-core` | Result | Evidence |
|---|---|---|
| 0.14.0, 0.14.1 | not affected | script run on the PyPI package |
| 0.14.12, 0.14.18, 0.14.23, 0.14.26 | **affected** | script run on the PyPI package |
| `main` at 84453fa | **affected** | script run on the source |

Other versions were not run. The git tag `v0.14.1` does not match the package on PyPI, so tags alone
are not enough to judge the versions in between.

## Reports checked for duplicates

| Item | Why it is different |
|---|---|
| [#22638](https://github.com/run-llama/llama_index/issues/22638) | The hash is stored before the transformations, with `duplicates_only` |
| [#22639](https://github.com/run-llama/llama_index/issues/22639) | The old vectors are deleted before the transformations |
| [#22640](https://github.com/run-llama/llama_index/pull/22640), open | Fixes the two above. A document without a hash still has no delete scheduled. Judged from the diff, the branch was not run |
| [#24799](https://github.com/run-llama/llama_index/issues/24799) and [#24800](https://github.com/run-llama/llama_index/pull/24800) | Duplicates through pre-chunked `nodes=`, without a failure |

## Fix investigation

[ingestion-upserts-retry.patch](ingestion-upserts-retry.patch) applies to `main` at 84453fa. It adds
regression tests and a candidate fix. It was run only against `tests/ingestion/test_pipeline.py`.

| Code | New regression tests (sync and async) | Chunks of one document split across runs | Existing tests |
|---|---|---|---|
| Unmodified | fail, as expected | pass | 2 fail |
| Always delete when no hash is stored | pass | **fail, chunks are lost** | the same 2 fail |
| Delete only for whole documents (the patch) | pass | pass | the same 2 fail |

The two existing failures, `test_run_pipeline_with_ref_doc_id` and its async version, also happen
without any change.

**The patch is not ready to submit.** `QdrantVectorStore.delete` raises a 404 when the collection does
not exist yet, so a first ingest into Qdrant would fail. A safe order would be:

1. Agree on the approach with the maintainers in the issue.
2. Make `delete` on a missing collection harmless in the Qdrant integration, and check other stores.
3. Submit the core change with the regression tests.
