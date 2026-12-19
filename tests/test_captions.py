from __future__ import annotations

import pytest

from app import video_processor as vp
from app.video_processor import parse_vtt_to_cues

# Same structure as a real YouTube auto-caption file: every line scrolls up and is repeated in the next cue.
ROLLING_VTT = """WEBVTT
Kind: captions
Language: en

00:00:04.000 --> 00:00:06.230 align:start position:0%
 
&gt;&gt; The<00:00:04.160><c> Joe</c><00:00:04.480><c> Rogan</c><00:00:05.200><c> Experience.</c>

00:00:06.230 --> 00:00:06.240 align:start position:0%
&gt;&gt; The Joe Rogan Experience.
 

00:00:06.240 --> 00:00:08.390 align:start position:0%
&gt;&gt; The Joe Rogan Experience.
When<00:00:06.560><c> you</c><00:00:06.720><c> allow</c><00:00:07.200><c> your</c><00:00:07.680><c> boss</c><00:00:08.160><c> to</c>

00:00:08.390 --> 00:00:08.400 align:start position:0%
When you allow your boss to
 

00:00:08.400 --> 00:00:12.000 align:start position:0%
When you allow your boss to
win

00:00:12.000 --> 00:00:14.000 align:start position:0%
win
[laughter]<00:00:12.500><c> [&nbsp;__&nbsp;]</c><00:00:12.900><c> happens.</c>
"""


@pytest.fixture
def rolling(tmp_path):
    p = tmp_path / "v.en-orig.vtt"
    p.write_text(ROLLING_VTT, encoding="utf-8")
    return parse_vtt_to_cues(p)


def test_rolling_captions_contain_each_word_once(rolling):
    assert " ".join(c.text for c in rolling) == "The Joe Rogan Experience. When you allow your boss to win **** happens."


def test_words_keep_their_spoken_time(rolling):
    words = {w.text: w.start for w in vp.timed_words(rolling)}
    assert words["The"] == 4.0 and words["Rogan"] == 4.48 and words["allow"] == 6.72 and words["win"] == 8.4


def test_long_pause_after_a_line_is_not_counted_as_speech(rolling):
    win = next(w for w in vp.timed_words(rolling) if w.text == "win")
    assert win.end < 10  # the cue stays on screen until 12.0


def test_manual_subtitles_without_word_times_still_parse(tmp_path):
    p = tmp_path / "v.en.vtt"
    p.write_text("WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nHello there\n\n00:00:03.000 --> 00:00:05.000\nHow are you?\n", encoding="utf-8")
    cues = parse_vtt_to_cues(p)
    assert [(c.start, c.end, c.text) for c in cues] == [(1.0, 3.0, "Hello there"), (3.0, 5.0, "How are you?")]
    assert [round(w.start, 2) for w in vp.timed_words(cues)] == [1.0, 2.0, 3.0, 3.67, 4.33]
