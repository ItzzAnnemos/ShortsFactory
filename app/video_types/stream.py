"""Someone playing or watching something, with their webcam in a corner of the picture."""
from app.video_types.base import VideoType

STREAM = VideoType(
    key="stream",
    label="Stream",
    hint="Gaming and reactions with a webcam",
    find_rules=(
        "This is a gaming or live stream video. In live streams look for strong reactions, jokes, arguments between the people, strange "
        "discoveries and complete attempts: begin when the goal or guess is clear and include the result and the reaction to it.",
        "Return {num_clips} clips whenever the video has that many distinct moments; the weaker ones simply get lower scores.",
    ),
    story_rules=(
        'Use "What someone who watched it says" to understand the picture. If it contradicts the sentences, trust the sentences.',
        'In gaming and live streams people stay for reactions, jokes, arguments, strange discoveries and "attempt, then result"; messy talk '
        "is normal there and is no reason to reject. A funny exchange or a strong reaction is a payoff. For an attempt, include the result "
        "when it fits in the length.",
    ),
    describe_picture=True,
    webcam_layout=True,
)
