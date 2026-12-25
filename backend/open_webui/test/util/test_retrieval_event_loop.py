"""Knowledge search must not hold the event loop.

Everything a worker serves shares one event loop, including every other
user's streaming reply. A vector search takes a while, so it has to run off
the loop; these tests run a search next to a coroutine that only needs a turn
every few milliseconds and check that it keeps getting them.
"""

import asyncio
import time
from types import SimpleNamespace

SEARCH_SECONDS = 0.2


async def run_beside_a_ticker(coroutine):
    """Await ``coroutine`` while counting how often another task gets to run."""
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    task = asyncio.create_task(ticker())
    started = time.perf_counter()
    try:
        result = await coroutine
    finally:
        elapsed = time.perf_counter() - started
        task.cancel()
    return result, ticks, elapsed


async def fake_embedding_function(queries, prefix=None):
    return [[0.0] for _ in queries]


def test_vector_search_leaves_the_event_loop_free(webui_main, monkeypatch):
    import open_webui.retrieval.utils as retrieval

    calls = []

    def slow_query_doc(collection_name, query_embedding, k, user=None):
        calls.append(collection_name)
        time.sleep(SEARCH_SECONDS)
        return SimpleNamespace(
            model_dump=lambda: {
                "ids": [[f"{collection_name}-1"]],
                "documents": [[f"text from {collection_name}"]],
                "metadatas": [[{"source": collection_name}]],
                "distances": [[0.5]],
            }
        )

    monkeypatch.setattr(retrieval, "query_doc", slow_query_doc)

    result, ticks, elapsed = asyncio.run(
        run_beside_a_ticker(
            retrieval.query_collection(
                ["kb-a", "kb-b", "kb-c"], ["q1", "q2"], fake_embedding_function, k=5
            )
        )
    )

    # Every collection was searched for every query, and the results merged
    assert sorted(calls) == ["kb-a", "kb-a", "kb-b", "kb-b", "kb-c", "kb-c"]
    assert sorted(result["documents"][0]) == [
        "text from kb-a",
        "text from kb-b",
        "text from kb-c",
    ]

    # Blocking on the searches gave the other task no turn at all
    assert ticks >= 5, f"the event loop was held for the search ({ticks} ticks)"
    # ... and the searches still ran side by side, not one after another
    assert elapsed < SEARCH_SECONDS * len(calls) / 2


def test_one_failing_collection_does_not_lose_the_others(webui_main, monkeypatch):
    import open_webui.retrieval.utils as retrieval

    def query_doc(collection_name, query_embedding, k, user=None):
        if collection_name == "broken":
            raise RuntimeError("collection is gone")
        return SimpleNamespace(
            model_dump=lambda: {
                "ids": [["1"]],
                "documents": [["still here"]],
                "metadatas": [[{"source": collection_name}]],
                "distances": [[0.9]],
            }
        )

    monkeypatch.setattr(retrieval, "query_doc", query_doc)

    result = asyncio.run(
        retrieval.query_collection(["broken", "ok"], ["q"], fake_embedding_function, k=5)
    )
    assert result["documents"] == [["still here"]]


def test_hybrid_search_reads_collections_off_the_event_loop(webui_main, monkeypatch):
    import open_webui.retrieval.utils as retrieval

    fetched = []

    class SlowVectorDB:
        def get(self, collection_name):
            fetched.append(collection_name)
            time.sleep(SEARCH_SECONDS)
            if collection_name == "broken":
                raise RuntimeError("collection is gone")
            return SimpleNamespace(
                documents=[[f"text from {collection_name}"]],
                metadatas=[[{"source": collection_name}]],
            )

    searched = []

    async def fake_hybrid_search(collection_name, collection_result, query, **kwargs):
        searched.append((collection_name, query))
        return {
            "distances": [[0.7]],
            "documents": [collection_result.documents[0]],
            "metadatas": [collection_result.metadatas[0]],
        }

    monkeypatch.setattr(retrieval, "VECTOR_DB_CLIENT", SlowVectorDB())
    monkeypatch.setattr(retrieval, "query_doc_with_hybrid_search", fake_hybrid_search)

    result, ticks, elapsed = asyncio.run(
        run_beside_a_ticker(
            retrieval.query_collection_with_hybrid_search(
                # The same collection named twice is still read once
                ["kb-a", "kb-b", "broken", "kb-a"],
                ["q1", "q2"],
                fake_embedding_function,
                k=5,
                reranking_function=None,
                k_reranker=5,
                r=0.0,
                hybrid_bm25_weight=0.5,
            )
        )
    )

    assert sorted(fetched) == ["broken", "kb-a", "kb-b"]
    # A collection that could not be read is skipped, the rest are searched
    assert {name for name, _ in searched} == {"kb-a", "kb-b"}
    assert sorted(result["documents"][0]) == ["text from kb-a", "text from kb-b"]

    assert ticks >= 5, f"the event loop was held while reading ({ticks} ticks)"
    assert elapsed < SEARCH_SECONDS * len(fetched)
