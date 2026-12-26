# Architecture

```
cli ── registry ── adapter factory
 │
runner ── scenarios   builds the schedule from a ScenarioSpec
 │   ├── redaction    masks credentials before anything reaches a report
 │   ├── safety       refuses targets not created for this run
 │   ├── faults       fails or pauses an operation at a boundary
 │   ├── adapters     protocols that a system under test implements
 │   └── oracle       compares raw observations with the source documents
 │
models ── reports     JSON and JUnit XML
```

## One scenario, step by step

1. The runner creates a temporary directory and a random collection name, and opens the adapter.
2. It checks the target, proof of ownership if the adapter offers it, the capabilities and the
   fault boundary, and requires the index to be empty. A failure here stops the scenario before anything is written.
3. It executes the schedule. A baseline check must pass before the fault is injected, otherwise the
   setup is broken and the result is incomplete.
4. After each phase the oracle inspects the index, the search results and, where the contract needs
   them, the system's own bookkeeping and availability signal.
5. Hooks are released, the adapter is closed and the directory is removed. This also happens on
   errors, deadlines, Ctrl-C and SIGTERM.

## Faults

A fault names an operation, a boundary, an action (`fail` or `pause`) and which hit triggers it.
The operation label is stored in a context variable, so tasks started by the library inherit it and
a concurrent delete cannot trigger a fault meant for the ingest.

A pause is an `asyncio.Event`. The runner waits until the ingest reports that it has reached the
boundary, runs the delete, then releases the ingest. No test depends on a sleep. The only timer is
the deadline, which uses the event loop's monotonic clock and can only produce an incomplete result.

`interrupted-update` cancels the paused ingest instead of releasing it. If the ingest ignores the
cancellation and reports success, the result is incomplete. This models a cancelled task, not a killed
process. `out-of-order-update` pauses revision 2, indexes revision 3, then releases revision 2.

| Boundary | LlamaIndex | LlamaIndex with Qdrant | LangChain |
|---|---|---|---|
| `embed` | Inside the embedding model's async batch call | Same | Inside `aembed_documents` |
| `partial-write` | Not available, all chunks are added in one step | After the server acknowledges an upsert, while more are pending | With `batch-size=1`, after a batch, while more are pending |
| `commit` | First docstore write after `async_add` | Same | First `aupdate` that carries `group_ids` |

`partial-write` never fires after the last batch, because the write is then complete. An adapter
that cannot stop between batches does not declare it, and the result is `unsupported-boundary`.

Adapters instrument by subclassing upstream classes and delegating. Nothing is monkeypatched.

## Oracle

The adapter returns chunk identifiers and text. It does not say which revision a chunk belongs to.
The oracle finds the one source document whose text contains the chunk, so it does not depend on
the library's metadata or on how the text was split. A chunk that matches no document, or more than
one, makes the result incomplete.

"Complete" means the stored chunks cover the whole source text. "Duplicate" means the same text is
stored more than once for the same revision.

## Capabilities

`discover()` counts a capability only when the adapter declares it and implements its protocol.

| Contract | Needs |
|---|---|
| All | `inventory`, `retrieve` and the chosen fault boundary |
| `failed-replacement`, `interrupted-update`, `out-of-order-update` | `replace`, plus `availability` under `explicit-unavailability` |
| `delete-during-indexing` | `delete`, `manifest` |

## Qdrant

```
LlamaIndex IngestionPipeline ── QdrantVectorStore ── qdrant-client ──┐
                                                                    ├── Qdrant in Docker
oracle ── inventory over plain HTTP, exact count as a cross-check ───┘
```

- **Image.** Version 1.21.0, pinned by digest. It is never pulled automatically.
- **Isolation.** Each `mamori run` scenario gets its own container with a random name, API key and
  loopback port, and a collection with a random name. Data is kept in memory.
- **Independent readback.** The inventory does not use LlamaIndex or `qdrant-client`. It reads every
  point and compares the number with an exact count. A mismatch makes the result incomplete.
- **Batches.** Chunks are written one per request so that a short document has several writes.
- **Cleanup.** The collection is dropped and checked, then the container is removed and checked. If
  the process is killed, the container stops by itself after 15 minutes.

The LlamaIndex document store stays in memory, so persistence across restarts is not tested.

## Ownership and isolation

An adapter may implement `verify_ownership()`, which asks the target itself whether it was created
for this run. The runner calls it before the first write and before every delete. For Qdrant this
means that the container carries this run's label, its published port is the one in use, the server
accepts this run's key, and it refuses requests without a key.

| `isolation` in the report | Meaning |
|---|---|
| `verified` | The adapter's ownership check passed |
| `declared` | Only the adapter's description was checked |
| `refused` | The target was rejected |
| `mixed`, `unknown` | Scenarios differed, or the adapter could not be opened |

`verified` is only as good as the adapter's check. See [SECURITY.md](../SECURITY.md).

## Policies

`keep-previous` (default) requires the old revision to stay complete and searchable after a failed
update. `explicit-unavailability` also accepts a system that takes the document offline and says so.
The person running the test chooses the policy. It is not a statement about what a vendor promises.

Chunks left behind by a failed operation are reported as advisory. `--strict-isolation` makes them
a violation.

## Results

A check is `pass`, `violation` or `incomplete`. Any mandatory incomplete check or incomplete reason
makes the scenario incomplete, but violations already found stay in the report.

| Incomplete reason | Meaning |
|---|---|
| `unsafe-target`, `existing-data-refused`, `ownership-not-proven` | The target may not be isolated |
| `unsupported-capability`, `unsupported-boundary` | The adapter cannot run this contract |
| `baseline-not-established` | The system did not work before the fault |
| `fault-not-fired` | The planned fault never happened |
| `failure-not-surfaced` | The fault fired but the operation reported success |
| `interruption-not-effective` | The ingest was cancelled but reported success |
| `unexpected-error` | Something else raised. Only the class name is recorded |
| `deadline-exceeded`, `cleanup-failed` | The run did not finish cleanly |

A retry that raises is `unexpected-error`, because the runner cannot tell a broken system from a
broken adapter.

## Reports and replay

JSON reports have a `schema_version` (currently `1.0`). They contain no timestamps or random
identifiers, so repeating a run with the same versions gives an identical file. Each result holds
its spec, the full schedule, fault receipts and operation outcomes.

`mamori replay` rebuilds each schedule from its spec, refuses the report if the result differs from
the recorded schedule, runs it, and prints dependency changes and whether the outcome changed. The
exit code describes the new run. A report cannot make replay import code: a custom adapter must be
named again with `--adapter`.
