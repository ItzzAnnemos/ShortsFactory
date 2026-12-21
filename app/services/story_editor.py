"""Second AI pass: judge candidate clips like a viewer about to scroll, then shape the good ones.

The first pass finds moments. This pass reads what is actually said, sentence by sentence,
picks the best first and last line, rejects clips nobody would finish, and writes the
on-screen headline. It only chooses between real sentences, so it cannot invent a timestamp.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from google.genai import types
from pydantic import BaseModel, Field, ValidationError

from app import gemini_analyzer
from app.services.clip_quality import sentence_ends
from app.shorts.captions import norm
from app.shorts.music import MOODS
from app.video_processor import SubtitleCue, timed_words
from app.video_types import ORDINARY, VideoType

CONTEXT_SECONDS = 30.0  # transcript shown before and after each candidate
SILENT_ACTION_SECONDS = 4.0  # a gap in the talking worth mentioning to the story check
MAX_EMOJIS = 3


class EmojiMoment(BaseModel):
    word: str = Field(description="One word exactly as it is spoken in the chosen sentences.")
    emoji: str = Field(description="A single emoji that pictures that word or feeling.")


class WordFix(BaseModel):
    heard: str = Field(description="One misheard word exactly as it appears in the transcript.")
    correct: str = Field(description="What was really said.")


class EditedClip(BaseModel):
    id: int
    first_sentence: int = Field(description="Number of the sentence the clip opens with.")
    opens_with: str = Field(default="", description="The first 3 words of the clip, copied exactly from first_sentence.")
    last_sentence: int = Field(description="Number of the sentence the clip ends with.")
    keep_watching: int = Field(description="0-100: chance a stranger keeps watching after 3 seconds.")
    story: int = Field(description="0-100: how complete and satisfying it is (setup, tension, payoff).")
    post: bool = Field(description="True only if you would post this on your own channel.")
    verdict: str = Field(description="One plain sentence: why people will or will not finish it.")
    hook_text: str = Field(description="On-screen headline for the first 3 seconds, at most 7 words.")
    title: str = Field(description="Post title, at most 60 characters.")
    social_caption: str = Field(description="Post caption with 3-5 relevant hashtags.")
    emphasis: List[str] = Field(description="3-8 spoken words that carry the meaning.")
    emojis: List[EmojiMoment] = Field(description="0-3 moments for an emoji.")
    fixes: List[WordFix] = Field(default_factory=list, description="Obvious speech-to-text mistakes in the chosen sentences.")
    mood: str = Field(description="Music mood: " + ", ".join(MOODS))


class EditPlan(BaseModel):
    clips: List[EditedClip]


def sentences(cues: Sequence[SubtitleCue]) -> List[SubtitleCue]:
    words = timed_words(cues)
    out: List[SubtitleCue] = []
    current: List[SubtitleCue] = []
    for w, finished in zip(words, sentence_ends(words)):
        current.append(w)
        if finished:
            out.append(SubtitleCue(current[0].start, current[-1].end, " ".join(x.text for x in current), [(x.start, x.text) for x in current]))
            current = []
    return out


def build_prompt(title: str, clips: Sequence[Dict[str, Any]], lines: Sequence[SubtitleCue], min_duration: float,
                 max_duration: float, campaign_context: str = "", heatmap: Optional[Sequence[Dict[str, float]]] = None,
                 kind: VideoType = ORDINARY) -> str:
    blocks = []
    for i, clip in enumerate(clips):
        a, b = clip["start_seconds"], clip["end_seconds"]
        shown: List[str] = []
        previous_end = None
        for n, s in enumerate(lines):
            if s.end <= a - CONTEXT_SECONDS or s.start >= b + CONTEXT_SECONDS:
                continue
            if previous_end is not None and s.start - previous_end >= SILENT_ACTION_SECONDS:
                shown.append(f"   ({s.start - previous_end:.0f} s without talking)")
            previous_end = s.end
            shown.append(f"{n}{'*' if s.end > a + 0.2 and s.start < b - 0.2 else ' '} [{s.start:.1f}s] {s.text}")
        replays = max((float(p["value"]) for p in heatmap or [] if 0 < p["start_time"] < b and p["end_time"] > a), default=0.0)
        popular = f" (viewers replayed {replays * 100:.0f}%)" if replays else ""
        seen = " ".join(str(clip.get("reasoning") or "").split()) if kind.describe_picture else ""
        on_screen = f"What someone who watched it says: {seen}\n" if seen else ""
        blocks.append(f"### Candidate {i}: {clip.get('title', '')}{popular}\n{on_screen}" + "\n".join(shown))
    campaign = f"\nThese clips are for a paid campaign. Reject any clip that does not fit this brief:\n{campaign_context}\n" if campaign_context.strip() else ""
    type_rules = "".join(f"\n   {rule}" for rule in kind.story_rules)
    return f"""You edit short vertical videos that strangers watch to the end. The source is "{title}".
Below are candidate clips as numbered sentences. A * marks the sentences currently in the clip; the others are there so you can move its start or end.
{campaign}
For every candidate:
1. Choose `first_sentence`: the line that makes a stranger stop scrolling. It must work with zero context: a bold claim, a surprising fact, a sharp question, or the start of a story. Never open on small talk, "so", "yeah", "and", a name nobody knows, or a reference to something said earlier.
   `opens_with`: copy the exact first 3 words the viewer should hear. Skip fillers and false starts: for "Um and I, heartbreak is like death" use "heartbreak is like".
2. Choose `last_sentence`: right after the payoff (punchline, answer, lesson or twist). Cut everything that follows it. Never stop before the point is made.
3. The clip must last {min_duration:.0f}-{max_duration:.0f} seconds. Shorter is better when the story is complete.
4. Score `keep_watching` and `story` strictly. Most podcast moments deserve 40-70. Above 85 means you would bet money on it.
5. Set `post` to false if it needs outside context, has no payoff, rambles, the speaker stumbles over the key line, or is only interesting to existing fans. Rejecting most candidates is fine.
   You only see the words, not the picture. Few words or "without talking" can mean that something is happening on screen (a race, a stunt, a reaction). "Viewers replayed" compares with the most replayed moment of the video (100%). Keep a highly replayed action moment even when the words alone look thin, include the action and its result, and never call it silent or empty.{type_rules}
6. `hook_text`: make the viewer need the answer. It must ADD something to the first spoken line, never repeat or paraphrase it, because both are seen together. Name the stakes, the surprise or the question the clip answers. Good: "Why your brain won't let them go", "The mistake that keeps people stuck". Weak: "You cannot change another person" (just repeats the speaker), "The giant among us" (vague). Be specific and true to what is said. Do not invent facts or quotes, put words in anyone's mouth, or use hype such as "you won't believe". No emoji, no hashtags.
   No swear words in `hook_text`, `title` or `social_caption`, not even with asterisks: platforms show such posts to fewer people.
7. `title` and `social_caption` must describe what really happens in the clip.
8. `emphasis` and emoji `word` must be single words spoken in the chosen sentences. Use an emoji only where it adds something; none is fine for serious topics.
9. `fixes`: the transcript is automatic. List only words that are clearly misheard or misspelled (names, units, numbers), one word each. Never change the meaning or the grammar.
10. `mood` is one of: {", ".join(MOODS)}. Match the feeling of the clip.

Return one entry per candidate, with `id` set to the candidate number.

{chr(10).join(blocks)}
"""


RETRY_DELAYS = (3, 8, 15, 30, 60, 90)  # this check makes the biggest difference, so it is worth waiting for


def request_plan(api_key: str, model: str, prompt: str) -> EditPlan:
    config = types.GenerateContentConfig(response_mime_type="application/json", response_schema=EditPlan, temperature=0.3)
    response = gemini_analyzer._generate_with_retry(gemini_analyzer.make_client(api_key), model, prompt, config, delays=RETRY_DELAYS)
    data = gemini_analyzer._extract_json(response.text or "")
    good: List[EditedClip] = []
    for item in (data.get("clips") if isinstance(data, dict) else data) or []:
        try:
            good.append(EditedClip.model_validate(item))
        except ValidationError:
            continue  # one malformed entry must not lose the others
    if not good:
        raise ValueError("The story check returned nothing usable.")
    return EditPlan(clips=good)


def apply_plan(clips: Sequence[Dict[str, Any]], plan: EditPlan, lines: Sequence[SubtitleCue], min_duration: float,
               max_duration: float) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Apply the edits. Returns (clips worth posting, notes about rejected ones)."""
    edits = {e.id: e for e in plan.clips}
    kept: List[Dict[str, Any]] = []
    rejected: List[Tuple[float, Dict[str, Any], str]] = []
    for i, clip in enumerate(clips):
        e = edits.get(i)
        if e is None:
            kept.append(clip)
            continue
        if 0 <= e.first_sentence <= e.last_sentence < len(lines):
            start, end = _opening_time(lines[e.first_sentence], e.opens_with), lines[e.last_sentence].end
            same_moment = start < clip["end_seconds"] and end > clip["start_seconds"]
            if same_moment and min_duration - 0.5 <= end - start <= max_duration + 0.5:
                clip["start_seconds"], clip["end_seconds"] = round(start, 2), round(end, 2)
        score = round(0.6 * _percent(e.keep_watching) + 0.4 * _percent(e.story))
        clip["title"] = e.title.strip()[:100] or clip["title"]
        clip["social_caption"] = e.social_caption.strip() or clip.get("social_caption", "")
        clip["reasoning"] = e.verdict.strip() or clip.get("reasoning", "")
        clip["virality_score"] = score
        clip["edit"] = {
            "hook_text": e.hook_text.strip()[:70],
            "emphasis": [w[:30] for w in e.emphasis][:8],
            "emojis": [m.model_dump() for m in e.emojis][:MAX_EMOJIS],
            "fixes": [f.model_dump() for f in e.fixes if len(f.heard.split()) == 1 and 0 < len(f.correct.strip()) <= 25][:8],
            "mood": e.mood if e.mood in MOODS else "calm",
        }
        if e.post:
            kept.append(clip)
        else:
            rejected.append((score, clip, f"'{clip['title']}': {clip['reasoning']}"))
    rejected.sort(key=lambda r: r[0], reverse=True)
    if not kept and rejected:  # always leave the person something to judge for themselves
        kept.append(rejected.pop(0)[1])
    return kept, [note for _, _, note in rejected]


_FILLER_OPENERS = {"um", "uh", "so", "and", "but", "well", "like", "yeah", "okay", "or", "because", "then", "right"}


def _opening_time(sentence: SubtitleCue, opens_with: str) -> float:
    """When the clip should start: at the chosen words, or else after leading filler words."""
    words = sentence.words
    spoken = [norm(w) for _, w in words]
    heard = [i for i, w in enumerate(spoken) if w not in ("um", "uh")]  # the quoted words may leave these out
    wanted = [w for w in map(norm, opens_with.split()) if w and w not in ("um", "uh")]
    index = next((heard[k] for k in range(len(heard)) if wanted and [spoken[i] for i in heard[k:k + len(wanted)]] == wanted), None)
    if index is None or index > len(words) / 2:
        index = next((i for i, w in enumerate(spoken[:10]) if w not in _FILLER_OPENERS), 0)
    if index == 0:
        return words[0][0]
    # A little lead-in, without reaching back into the skipped word.
    return max(words[index - 1][0] + 0.06, words[index][0] - 0.08)


def _percent(value: int) -> int:
    return max(0, min(100, value))


def edit_stories(api_key: str, model: str, title: str, clips: List[Dict[str, Any]], cues: Sequence[SubtitleCue], min_duration: float,
                 max_duration: float, campaign_context: str = "",
                 heatmap: Optional[Sequence[Dict[str, float]]] = None,
                 kind: VideoType = ORDINARY) -> Tuple[List[Dict[str, Any]], List[str]]:
    lines = sentences(cues)
    plan = request_plan(api_key, model, build_prompt(title, clips, lines, min_duration, max_duration, campaign_context, heatmap, kind))
    return apply_plan(clips, plan, lines, min_duration, max_duration)
