"""ChromaClient.has_collection against a real (throw-away) Chroma store.

chromadb 1.x lists Collection objects rather than names, so checking a name
against that list answered False for every collection. That silently skipped
every "does it exist? then delete / reuse it" branch: reindexing a knowledge
base kept the old vectors, deleting a file left its collection behind.
"""

import uuid

import pytest


@pytest.fixture()
def chroma(webui_main):
    from open_webui.retrieval.vector.dbs.chroma import ChromaClient
    from open_webui.retrieval.vector.factory import VECTOR_DB_CLIENT

    if not isinstance(VECTOR_DB_CLIENT, ChromaClient):
        pytest.skip("the vector database under test is not Chroma")
    return VECTOR_DB_CLIENT


def test_has_collection_follows_the_life_of_a_collection(chroma):
    name = f"test-{uuid.uuid4().hex}"
    other = f"test-{uuid.uuid4().hex}"

    assert chroma.has_collection(name) is False

    chroma.insert(
        name,
        [{"id": "1", "text": "hello", "vector": [0.1, 0.2, 0.3], "metadata": {"k": "v"}}],
    )
    chroma.insert(
        other,
        [{"id": "1", "text": "other", "vector": [0.1, 0.2, 0.3], "metadata": {"k": "v"}}],
    )
    assert chroma.has_collection(name) is True
    assert chroma.has_collection(other) is True
    assert chroma.has_collection(f"{name}-missing") is False

    chroma.delete_collection(name)
    assert chroma.has_collection(name) is False
    # Only the one that was deleted is gone
    assert chroma.has_collection(other) is True

    chroma.delete_collection(other)


def test_reindexing_replaces_the_vectors_of_a_collection(chroma):
    """The pattern the routers rely on: drop the collection if it exists, then
    fill it again. With has_collection always False the old vectors stayed."""
    name = f"test-{uuid.uuid4().hex}"

    def fill(texts):
        if chroma.has_collection(name):
            chroma.delete_collection(name)
        chroma.insert(
            name,
            [
                {"id": uuid.uuid4().hex, "text": text, "vector": [0.1, 0.2, 0.3], "metadata": {"n": index}}
                for index, text in enumerate(texts)
            ],
        )

    fill(["first version, part 1", "first version, part 2"])
    fill(["second version"])

    stored = chroma.get(name)
    assert stored.documents[0] == ["second version"]

    chroma.delete_collection(name)
