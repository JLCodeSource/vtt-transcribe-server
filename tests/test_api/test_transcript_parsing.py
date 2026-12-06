"""``_parse_transcript_segments`` turns formatted transcript text back into segments, in time linear in its input."""

import time
from typing import Any

import pytest

from vtt_server.routes.transcription import _parse_transcript_segments

# Far longer than any real line; a pattern that backtracks quadratically on it would take many seconds.
WORST_CASE = 50_000
BUDGET_SECONDS = 1.0


def test_a_line_with_a_speaker_gives_speaker_times_and_text() -> None:
    assert _parse_transcript_segments("[Alice] [00:01:02 - 01:02:03] Hello there") == [
        {"speaker": "Alice", "start": 62, "end": 3723, "text": "Hello there"}
    ]


def test_a_line_without_a_speaker_gives_times_and_text_only() -> None:
    assert _parse_transcript_segments("[00:00:05 - 00:00:09] Hi") == [{"start": 5, "end": 9, "text": "Hi"}]


def test_spacing_around_the_brackets_and_dash_is_tolerated_and_the_text_is_trimmed() -> None:
    line = "[Bob]   [00:00:01   -   00:00:02]    spaced   out  "
    assert _parse_transcript_segments(line) == [{"speaker": "Bob", "start": 1, "end": 2, "text": "spaced   out"}]


def test_a_timestamp_with_no_gap_before_the_text_still_parses() -> None:
    assert _parse_transcript_segments("[00:00:01 - 00:00:02]text") == [{"start": 1, "end": 2, "text": "text"}]


def test_lines_without_text_or_in_another_shape_are_skipped() -> None:
    transcript = "\n".join(
        [
            "",
            "plain sentence",
            "[00:00:01 - 00:00:02]",
            "[Alice] [00:00:01 - 00:00:02]",
            "[00:00:1 - 00:00:02] short digits",
            "[00:00:01 - 00:00:02] kept",
        ]
    )
    assert _parse_transcript_segments(transcript) == [{"start": 1, "end": 2, "text": "kept"}]


def test_a_speaker_may_contain_spaces_and_the_text_may_contain_brackets() -> None:
    line = "[Dr. Who] [00:00:01 - 00:00:02] see [00:00:03 - 00:00:04] [x]"
    assert _parse_transcript_segments(line) == [
        {"speaker": "Dr. Who", "start": 1, "end": 2, "text": "see [00:00:03 - 00:00:04] [x]"}
    ]


@pytest.mark.parametrize(
    "line",
    [
        "[" + "a" * WORST_CASE,
        "[" + "a" * WORST_CASE + "]" + " " * WORST_CASE,
        "[a]" + " " * WORST_CASE + "[00:00:00",
        "[a][00:00:00" + " " * WORST_CASE + "x",
        "[00:00:00" + " " * WORST_CASE + "-" + " " * WORST_CASE + "x",
        "[00:00:00 - 00:00:00]" + " " * WORST_CASE + "\x0b",
        "[a][00:00:00 - 00:00:00]" + " \x0b" * WORST_CASE,
        "[" + "][" * WORST_CASE,
    ],
    ids=[
        "open-bracket",
        "long-speaker",
        "gap-before-time",
        "gap-in-time",
        "gaps-around-dash",
        "long-gap",
        "mixed-gap",
        "brackets",
    ],
)
def test_a_hostile_line_is_parsed_in_well_under_a_second(line: str) -> None:
    start = time.perf_counter()
    result: list[dict[str, Any]] = _parse_transcript_segments(line)
    assert time.perf_counter() - start < BUDGET_SECONDS
    assert isinstance(result, list)
