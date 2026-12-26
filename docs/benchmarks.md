# Benchmarks

These numbers show what RAG Mamori costs to run, for example in CI. **They do not show how fast
LlamaIndex, LangChain or Qdrant ingest documents.** The corpus is a few sentences, and the time goes
into injected faults and checking the index.

The three groups measure different things and must not be ranked against each other.

| Group | What runs | I/O |
|---|---|---|
| Synthetic | The reference adapter, a SQLite test fixture | Temporary file |
| In-memory library | Real LlamaIndex or LangChain code with in-memory stores | None |
| Real database | Real LlamaIndex code and a real Qdrant server in Docker | HTTP over loopback |

## Time per scenario

Median in milliseconds, 95th percentile in brackets, 30 runs each, faults at `embed`.

| Contract | Synthetic: reference | In-memory: LlamaIndex | In-memory: LangChain | Real database: Qdrant |
|---|---|---|---|---|
| `failed-replacement` | 4.3 (4.6) | 3.2 (3.4) | 1.4 (1.6) | 110.9 (147.0) |
| `failed-initial-ingestion` | 4.0 (5.6) | 2.7 (2.8) | 1.2 (1.4) | 100.6 (108.7) |
| `delete-during-indexing` | 3.2 (4.9) | 2.1 (2.3) | 1.0 (1.1) | 130.2 (150.7) |
| `interrupted-update` | 4.5 (4.9) | 3.7 (4.3) | 1.7 (2.0) | 113.6 (164.3) |
| `out-of-order-update` | 3.7 (4.0) | 3.4 (3.6) | 1.3 (1.5) | 111.8 (127.1) |

The Qdrant times use a server that is already running. `mamori run --adapter qdrant` starts a new
server for each scenario, which adds a median of 198 ms to start it and 194 ms to remove it.

## Memory

| | Synthetic: reference | In-memory: LlamaIndex | In-memory: LangChain | Real database: Qdrant |
|---|---|---|---|---|
| Peak resident memory of the Python process | 36.3 MiB | 161.8 MiB | 78.9 MiB | 234.1 MiB |
| Before the first scenario | 35.4 MiB | 109.0 MiB | 77.1 MiB | 147.8 MiB |
| Database server | none | none | none | 309.4 MiB |

Most of the Python memory is imported libraries. Each adapter ran in its own process. The server value
is one `docker stats` reading.

## Environment

Apple M3 with 24 GB of memory, macOS (Darwin 27.2.0), Python 3.12.13, Docker 28.3.3 with 8 CPUs and
about 8 GB. This is one laptop on one day. Docker on macOS runs in a virtual machine, so expect
different numbers on Linux. The raw data is in
[2026-12-26-macos-arm64.json](../benchmarks/results/2026-12-26-macos-arm64.json).

## Run them yourself

```sh
python -m pip install '.[llamaindex,langchain,qdrant]' -c constraints/qdrant.txt
python benchmarks/run.py --output my-machine.json
python benchmarks/run.py --group synthetic   # no extras or Docker needed
```
