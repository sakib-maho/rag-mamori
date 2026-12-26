# Roadmap

This is a list of intentions, not promises.

## Before the first release

- Run the CI workflow on GitHub. It has only been checked locally, and x86-64 Linux is untested.
- Follow up on [LlamaIndex #25164](https://github.com/run-llama/llama_index/issues/25164). See the [notes](upstream/llamaindex-25164.md).
- Turn on private vulnerability reporting, which [SECURITY.md](../SECURITY.md) relies on.

## Worth adding next

- A contract for a process that is killed outright, with a document store that survives a restart.
  Cancellation is covered today. A hard kill is not.
- LangChain with Qdrant. `langchain-qdrant` 1.2.0 requires `qdrant-client` below 1.16, which conflicts
  with the version pinned here.
- A way to verify systems that make a deletion wait for a running ingest.
- One more vector database, once somebody needs it.

## Not planned

Dashboards, hosted services, LLM answer evaluation, production scanning, and load testing.
