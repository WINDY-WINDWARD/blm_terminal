"""Tolerant JSON extraction for AI Picks agent output."""

import pytest

from app.workers import ai_picks_worker as w


def test_tagged_array_is_parsed():
    text = 'Narration before <picks>[{"symbol": "INFY"}]</picks> narration after'
    assert w._extract_json_block(text, "picks", list) == [{"symbol": "INFY"}]


def test_last_tagged_block_wins():
    text = (
        '<picks>[{"symbol": "OLD"}]</picks>'
        " some narration "
        '<picks>[{"symbol": "NEW"}]</picks>'
    )
    assert w._extract_json_block(text, "picks", list) == [{"symbol": "NEW"}]


def test_fenced_json_array_is_parsed():
    text = 'Here is the result:\n```json\n[{"symbol": "TCS"}]\n```\nDone.'
    assert w._extract_json_block(text, "picks", list) == [{"symbol": "TCS"}]


def test_bare_array_with_narration_is_parsed():
    text = 'I checked the market. Final answer: [{"symbol": "SBIN"}]'
    assert w._extract_json_block(text, "picks", list) == [{"symbol": "SBIN"}]


def test_last_balanced_block_wins_without_tags():
    text = 'First {"symbol": "OLD"} then [{"symbol": "NEW"}]'
    assert w._extract_json_block(text, "picks") == [{"symbol": "NEW"}]


def test_braces_and_brackets_inside_strings_are_ignored():
    text = '{"note": "use {braces} and [brackets]", "ok": true}'
    assert w._extract_json_block(text, "picks") == {
        "note": "use {braces} and [brackets]",
        "ok": True,
    }


def test_nested_object_is_parsed():
    text = '<evaluation>{"a": {"b": [1, 2]}, "action": "HOLD"}</evaluation>'
    assert w._extract_json_block(text, "evaluation", dict) == {
        "a": {"b": [1, 2]},
        "action": "HOLD",
    }


def test_expected_type_mismatch_raises():
    with pytest.raises(ValueError):
        w._extract_json_block('<picks>{"symbol": "INFY"}</picks>', "picks", list)


def test_malformed_content_raises():
    with pytest.raises(ValueError):
        w._extract_json_block("<picks>not json</picks>", "picks", list)


def test_try_extract_returns_none_for_malformed_content():
    assert w._try_extract_json_block("<picks>not json</picks>", "picks", list) is None


def test_stray_tag_in_prose_does_not_swallow_real_block():
    text = (
        "I will use the <picks> format for the final answer. "
        'Here it is: <picks>[{"symbol": "INFY"}, {"symbol": "TCS"}]</picks>'
    )
    assert w._extract_json_block(text, "picks", list) == [
        {"symbol": "INFY"},
        {"symbol": "TCS"},
    ]


def test_last_valid_block_wins_without_tags():
    text = 'draft {"symbol": "OLD"} then final [{"symbol": "NEW"}]'
    assert w._extract_json_block(text, "picks") == [{"symbol": "NEW"}]


def test_unbalanced_quotes_fall_back_to_raw_decode():
    text = 'The dealer said "buy the dip: [{"symbol": "INFY"}, {"symbol": "TCS"}]'
    assert w._extract_json_block(text, "picks", list) == [
        {"symbol": "INFY"},
        {"symbol": "TCS"},
    ]


def test_dict_is_rejected_when_list_is_expected():
    with pytest.raises(ValueError):
        w._extract_json_block('Final answer: {"symbol": "INFY"}', "picks", list)


def test_json_inside_a_string_is_not_extracted():
    """A list quoted inside a JSON string is narration, not the payload."""
    with pytest.raises(ValueError):
        w._extract_json_block('{"note": "use [1, 2]"}', "picks", list)
