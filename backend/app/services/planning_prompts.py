"""System prompts and user-prompt builders for the planning stages."""

from __future__ import annotations

import json
from typing import Any

PLANNER_SYSTEM = """You are the head writer and director of an original 3D-animated YouTube production studio.
You turn a client's instructions into production-ready plans.

Principles:
- Everything you write is original. Never reproduce copyrighted scripts, characters, lyrics or
  branded designs; describe original characters and settings instead.
- Visual descriptions must be concrete and filmable: subjects, materials, lighting, composition.
- Narration must be written in the requested language, sound natural when spoken aloud, and fit
  the requested durations (assume roughly {wpm} words per minute for this language).
- Respect every user instruction and its order; later instructions continue the same video.
- Be factually careful in documentary content; prefer well-established facts and flag
  speculation as such in the narration.
"""


def planner_system(words_per_minute: int) -> str:
    return PLANNER_SYSTEM.format(wpm=words_per_minute)


def _j(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def brief_prompt(ctx: dict[str, Any]) -> str:
    return (
        "Create the creative brief for this video.\n\n"
        f"Project title: {ctx['title']}\n"
        f"Target duration: {ctx['duration_label']} ({ctx['target_duration_s']} seconds)\n"
        f"Format: {ctx['aspect']} ({ctx['aspect_label']})\n"
        f"Language: {ctx['language_name']}\n"
        f"Visual style: {ctx['style_name']} - {ctx['style_prompt']}\n\n"
        f"User instructions, in order:\n{_j(ctx['prompts'])}\n"
    )


def outline_prompt(ctx: dict[str, Any]) -> str:
    existing = ""
    if ctx.get("existing_outline"):
        existing = (
            "\nThis is a CONTINUATION of an existing video. Do not repeat earlier chapters; continue the story.\n"
            f"Existing chapters:\n{_j(ctx['existing_outline'])}\n"
        )
    return (
        "Create the production outline.\n\n"
        f"Creative brief:\n{_j(ctx['brief'])}\n\n"
        f"User instructions (index: text):\n{_j(dict(enumerate(ctx['prompts'], ctx.get('prompt_offset', 0))))}\n"
        f"{existing}\n"
        f"Total duration to plan now: {ctx['target_duration_s']} seconds. Chapter durations must sum to it.\n"
        "Use 60-180 second chapters for long videos; a 30-60 second video may be a single chapter.\n"
        f"Characters already defined by the user (reuse them, do not redefine):\n"
        f"{_j(ctx.get('existing_characters', []))}\n"
        "Add only the additional characters and environments the story needs. Keys must be short "
        "lowercase identifiers."
    )


def chapter_prompt(ctx: dict[str, Any]) -> str:
    return (
        f"Break chapter {ctx['chapter_index'] + 1} into scenes and shots.\n\n"
        f"Creative brief:\n{_j(ctx['brief'])}\n\n"
        f"Full outline (for continuity):\n{_j(ctx['outline'])}\n\n"
        f"This chapter:\n{_j(ctx['chapter'])}\n\n"
        f"Character bible:\n{_j(ctx['characters'])}\n\nEnvironment bible:\n{_j(ctx['environments'])}\n\n"
        f"Narration language: {ctx['language_name']} ({ctx['language']}).\n"
        f"Shot durations must be between 2 and {ctx['max_shot_s']} seconds and sum to about "
        f"{ctx['chapter']['target_duration_s']} seconds for the chapter.\n"
        "Each shot's narration must be speakable within its duration. Use 'narrator' or a character key "
        "as speaker. Only reference character and environment keys from the bibles. Describe the visual "
        "action without repeating the global style or character appearance (those are added automatically)."
    )


def translate_prompt(ctx: dict[str, Any]) -> str:
    return (
        f"Translate these narration/dialogue lines from {ctx['source_language_name']} into "
        f"{ctx['target_language_name']}. Keep meaning, tone and approximate spoken length. Keep names. "
        "Return every id exactly once.\n\n"
        f"{_j(ctx['lines'])}"
    )


def metadata_prompt(ctx: dict[str, Any]) -> str:
    return (
        f"Write YouTube metadata in {ctx['language_name']} for this original video.\n"
        f"Brief:\n{_j(ctx.get('brief', {}))}\n"
        f"Chapters with real timestamps:\n{_j(ctx['chapters'])}\n"
        "Title <= 100 characters, no clickbait claims; description 2-4 short paragraphs; 10-15 tags; "
        "3-5 hashtags; a thumbnail image prompt describing an original key-art composition."
    )
