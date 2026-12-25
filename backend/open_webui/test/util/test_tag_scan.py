"""Incremental tag search must agree with searching the whole text.

The streaming handler looks for reasoning / solution / code-interpreter tags
on every chunk. TagScanner only looks at what arrived since the last chunk;
these tests replay streams chunk by chunk and compare every answer with a
plain search over the full text.
"""

import random
import re

import pytest

from open_webui.utils.tag_scan import TagScanner, start_tag_pattern

REASONING_TAGS = [
    ("<think>", "</think>"),
    ("<thinking>", "</thinking>"),
    ("<reason>", "</reason>"),
    ("<|begin_of_thought|>", "<|end_of_thought|>"),
    ("◁think▷", "◁/think▷"),
]


def naive_find_start_tag(text, tags):
    """What the handler did before: search the whole text for each tag in turn."""
    for start_tag, end_tag in tags:
        match = re.search(start_tag_pattern(start_tag), text)
        if match:
            return match, start_tag, end_tag
    return None


def describe(found):
    if found is None:
        return None
    match, start_tag, end_tag = found
    return (match.start(), match.end(), match.group(0), start_tag, end_tag)


def replay(chunks, tags, key="item"):
    """Feed chunks to a scanner, checking each step against the naive search.
    Returns what was found, and at which chunk."""
    scanner = TagScanner()
    text = ""
    for index, chunk in enumerate(chunks):
        text += chunk
        expected = describe(naive_find_start_tag(text, tags))
        actual = describe(scanner.find_start_tag(key, text, tags))
        assert actual == expected, f"after {text!r}"
        if actual is not None:
            return actual, index
    return None, len(chunks)


@pytest.mark.parametrize(
    "chunks",
    [
        ["<think>"],
        ["<", "think", ">"],
        ["hello <thi", "nk>reasoning"],
        ["text <think", ' type="x"', ">", "more"],
        ["a < b and c ", "<think>"],
        # A '<' inside the attributes is not where the tag starts
        ["<think a", " <b", ">"],
        ["<think aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa <y", ">"],
        # A line break right after the tag name still counts as its whitespace
        ["<think\n", ">"],
        ["<think\n", "x", ">"],
        ["x><think\n", "attr>"],
        # ... but a tag cannot run on past a second line break
        ["<think\n", "\n", ">"],
        ["<think a\n", ">", "<think>"],
        ["<thinker>", " <think>"],
        ["<|begin_of_", "thought|>"],
        ["◁thi", "nk▷"],
        ["no tags here", " at all", "\nnone"],
        ["<think", ">", "<think>"],
    ],
)
def test_matches_naive_search_on_split_tags(chunks):
    replay(chunks, REASONING_TAGS)


def test_finds_a_tag_split_one_character_at_a_time():
    found, _ = replay(list('intro text <think type="deep">'), REASONING_TAGS)
    assert found is not None
    assert found[2] == '<think type="deep">'
    assert found[3] == "<think>"


def test_tag_listed_first_wins_like_the_naive_search():
    # <a> comes first in the text, but <b> is listed first and both are present
    tags = [("<b>", "</b>"), ("<a>", "</a>")]
    found, _ = replay(["<a> then <b>"], tags)
    assert found[3] == "<b>"


def test_random_streams_match_naive_search():
    rng = random.Random(20261130)
    # Heavy on the characters that decide where a tag can start or end
    fragments = [
        "<", ">", "\n", " ", "<think", "<think>", "<think ", "think", "<thinking",
        "<reason", "<|begin_of_thought|>", "<|begin_of_", "thought|>", "◁think▷",
        "◁thi", "nk▷", "a", "b", "=", '"', "x y", "</think>", "<b", "\t",
    ]
    hits = 0
    for _ in range(4000):
        chunks = [
            "".join(rng.choice(fragments) for _ in range(rng.randint(1, 4)))
            for _ in range(rng.randint(1, 14))
        ]
        found, _ = replay(chunks, REASONING_TAGS)
        hits += found is not None
    # The generator has to produce both outcomes for the comparison to mean much
    assert 400 < hits < 3900


def test_end_tag_matches_naive_search_on_random_streams():
    rng = random.Random(7)
    fragments = ["<", "/", "think", ">", "</think>", "</thi", "nk>", "a", " ", "\n", "</"]
    hits = 0
    for _ in range(3000):
        scanner = TagScanner()
        text = ""
        for _ in range(rng.randint(1, 14)):
            text += "".join(rng.choice(fragments) for _ in range(rng.randint(1, 3)))
            expected = "</think>" in text
            assert scanner.has_end_tag("item", text, "</think>") == expected, text
            if expected:
                hits += 1
                break
    assert 300 < hits < 2900


def test_rewritten_text_is_searched_from_the_start():
    scanner = TagScanner()
    assert scanner.find_start_tag("item", "a long piece of text without tags", REASONING_TAGS) is None

    # Same key, different text that is longer than what was searched before
    rewritten = "<think> now the item holds something else entirely, and more"
    found = scanner.find_start_tag("item", rewritten, REASONING_TAGS)
    assert describe(found) == describe(naive_find_start_tag(rewritten, REASONING_TAGS))
    assert found is not None

    # ... and shorter
    scanner = TagScanner()
    assert scanner.find_start_tag("item", "x" * 50, REASONING_TAGS) is None
    assert scanner.find_start_tag("item", "<think>", REASONING_TAGS) is not None


def test_keys_do_not_share_state():
    scanner = TagScanner()
    assert scanner.find_start_tag(("a", "reasoning"), "x" * 40, REASONING_TAGS) is None
    # Another item whose tag sits where the first one had already been searched
    assert scanner.find_start_tag(("b", "reasoning"), "<think>" + "y" * 40, REASONING_TAGS)
    # No key: nothing is remembered, every call searches everything
    assert scanner.find_start_tag(None, "x" * 40, REASONING_TAGS) is None
    assert scanner.find_start_tag(None, "<think>" + "x" * 40, REASONING_TAGS)


def test_only_new_text_is_searched():
    """The point of the scanner: a long reply must not be searched again and
    again from its first character."""
    searched = []

    class RecordingPattern:
        def __init__(self, pattern):
            self.pattern = pattern

        def search(self, text, pos=0):
            searched.append(len(text) - pos)
            return self.pattern.search(text, pos)

    import open_webui.utils.tag_scan as tag_scan

    original = tag_scan._compiled_start_tag
    tag_scan._compiled_start_tag = lambda start_tag: RecordingPattern(original(start_tag))
    try:
        scanner = TagScanner()
        text = ""
        chunk = "some words, a < b comparison and a line break\n"
        for _ in range(400):
            text += chunk
            assert scanner.find_start_tag("item", text, REASONING_TAGS) is None
    finally:
        tag_scan._compiled_start_tag = original

    assert len(text) > 15000
    # After the first chunk, each search covers about one chunk, not the whole text
    assert max(searched[len(REASONING_TAGS) :]) < 3 * len(chunk)
