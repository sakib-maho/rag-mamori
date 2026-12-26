# Changelog

This project follows [Semantic Versioning](https://semver.org/). Report schema versions are separate
from package versions.

## 0.1.0 (26 December 2026)

First public version, an alpha release.

### Real vector database and hardening

- Qdrant adapter that runs the LlamaIndex pipeline against a real server in a disposable container,
  pinned by digest, with inventory read independently over HTTP.
- `partial-write` boundary, for failures between two acknowledged batches.
- Contracts `interrupted-update` and `out-of-order-update`. They are opt-in: use `--scenario all`.
- `verify_ownership()` for adapters, checked before the first write and before every delete, and an
  `isolation` field in reports. The report schema stays at 1.0 because fields were only added.
- Credential redaction for options, notes, versions and error names. Internal errors and background
  task errors print only a class name.
- LangChain option `batch-size`.
- The reference adapter orders concurrent updates by when they started.
- Standalone script for duplicate chunks after a docstore failure, reported as
  [LlamaIndex #25164](https://github.com/run-llama/llama_index/issues/25164).
- Benchmarks that keep synthetic, in-memory and real database results apart.
- Every adapter is tested on Python 3.11, 3.12 and 3.13, on Linux (x86-64) and macOS (arm64).

### Core

- Three lifecycle contracts: failed replacement, failed first ingest with retries, and deletion
  during indexing.
- Fault controller that fails or pauses an operation at the `embed` or `commit` boundary.
- Oracle that identifies revisions from chunk text and checks the index and search separately.
- `keep-previous` and `explicit-unavailability` policies.
- Reference adapter with four switchable defects, and adapters for LlamaIndex and LangChain.
- `mamori demo`, `run` and `replay`, with JSON (schema 1.0) and JUnit XML reports.
- Synthetic Japanese policy documents.
