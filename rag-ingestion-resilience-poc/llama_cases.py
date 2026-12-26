"""Integration scenarios against actual LlamaIndex; no API keys or models."""
from harness import Case, Check


def deps():
    from llama_index.core.embeddings.mock_embed_model import MockEmbedding
    from llama_index.core.ingestion import DocstoreStrategy, IngestionPipeline
    from llama_index.core.node_parser import SentenceSplitter
    from llama_index.core.schema import Document, TransformComponent
    from llama_index.core.storage.docstore import SimpleDocumentStore
    from llama_index.core.vector_stores import SimpleVectorStore

    class InjectedFailure(RuntimeError):
        pass

    class FailTransform(TransformComponent):
        def __call__(self, nodes, **kwargs):
            raise InjectedFailure("synthetic fault")

    return (MockEmbedding, DocstoreStrategy, IngestionPipeline, SentenceSplitter,
            Document, SimpleDocumentStore, SimpleVectorStore, FailTransform,
            InjectedFailure)


def failed_update():
    (Embed, Strategy, Pipeline, Splitter, Doc, Docstore, Vectorstore, Fault,
     InjectedFailure) = deps()
    docs, vectors = Docstore(), Vectorstore()
    def pipeline(transformations):
        return Pipeline(transformations=transformations, docstore=docs,
                        vector_store=vectors, docstore_strategy=Strategy.UPSERTS)
    pipeline([Splitter(), Embed(embed_dim=8)]).run(
        documents=[Doc(text="Synthetic revision one: approved policy.", id_="probe")])
    initial = set(vectors.data.embedding_dict)
    if not initial:
        raise RuntimeError("control did not index")
    try:
        pipeline([Fault()]).run(
            documents=[Doc(text="Synthetic revision two: pending policy.", id_="probe")])
    except InjectedFailure:
        pass
    else:
        raise RuntimeError("fault did not fire")
    after = set(vectors.data.embedding_dict)
    return [Check("previous vector IDs survive", len(initial), len(initial & after)),
            Check("unexpected new vector IDs", 0, len(after - initial))]


def retry():
    (_, Strategy, Pipeline, _, Doc, Docstore, _, Fault, InjectedFailure) = deps()
    store = Docstore()
    doc = Doc(text="Synthetic first ingestion.", id_="probe")
    def pipeline(transforms):
        return Pipeline(transformations=transforms, docstore=store,
                        docstore_strategy=Strategy.DUPLICATES_ONLY)
    try:
        pipeline([Fault()]).run(documents=[doc])
    except InjectedFailure:
        pass
    else:
        raise RuntimeError("fault did not fire")
    hash_present = int(store.get_document_hash(doc.id_) is not None)
    count = len(pipeline([]).run(documents=[doc]))
    repeated = len(pipeline([]).run(documents=[doc]))
    return [Check("hash written after failed run", 0, hash_present),
            Check("healthy retry processes document", 1, count),
            Check("duplicate retry skipped", 0, repeated)]


def cases():
    return [Case("llamaindex-failed-update", failed_update),
            Case("llamaindex-failed-first-ingestion-retry", retry)]
