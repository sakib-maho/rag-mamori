# Roadmap

This is a list of intentions, not promises.

## Before the first release

- Follow up on [LlamaIndex #25164](https://github.com/run-llama/llama_index/issues/25164). See the [notes](upstream/llamaindex-25164.md).
- Turn on private vulnerability reporting, which [SECURITY.md](../SECURITY.md) relies on. GitHub only
  offers it for public repositories, so do this right after changing the visibility.

## Worth adding next

- A contract for a process that is killed outright, with a document store that survives a restart.
  Cancellation is covered today. A hard kill is not.
- LangChain with Qdrant. `langchain-qdrant` 1.2.0 requires `qdrant-client` below 1.16, which conflicts
  with the version pinned here.
- A way to verify systems that make a deletion wait for a running ingest.
- One more vector database, once somebody needs it.

## Not planned

Dashboards, hosted services, LLM answer evaluation, production scanning, and load testing.
