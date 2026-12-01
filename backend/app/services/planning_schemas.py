"""Structured contracts between the planner and the LLM.

These are the shapes the LLM must return at each planning stage. They are
validated by Pydantic before anything is written to the database.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class CreativeBrief(BaseModel):
    working_title: str
    logline: str = Field(description="One-sentence summary of the video")
    audience: str
    tone: str
    narrative_approach: str = Field(description="e.g. documentary narration, character story, explainer")
    key_messages: list[str]
    visual_direction: str
    audio_direction: str
    originality_notes: str = Field(description="How this video stays original and avoids copyrighted material")


class CharacterSpec(BaseModel):
    key: str = Field(description="short stable identifier, lowercase, e.g. 'host'")
    name: str
    role: str
    description: str
    appearance: str
    clothing: str
    colors: str
    personality: str
    age_category: str


class EnvironmentSpec(BaseModel):
    key: str = Field(description="short stable identifier, lowercase, e.g. 'server_hall'")
    name: str
    description: str
    lighting: str
    time_of_day: str
    weather: str
    palette: str


class ChapterSpec(BaseModel):
    title: str
    summary: str
    target_duration_s: float
    prompt_index: int = Field(description="Index of the user prompt this chapter fulfils (0-based)")


class Outline(BaseModel):
    chapters: list[ChapterSpec]
    characters: list[CharacterSpec]
    environments: list[EnvironmentSpec]
    music_moods: list[str] = Field(description="Ordered list of musical moods across the video")


class LineSpec(BaseModel):
    speaker: str = Field(description="'narrator' or a character key from the bible")
    text: str
    delivery: str = Field(description="tone/pace hint for the voice, e.g. 'calm, curious'")


class CameraSpec(BaseModel):
    shot_type: str = Field(description="wide, medium, close-up, extreme close-up, aerial, POV, …")
    movement: str = Field(description="static, slow push-in, pull-out, pan left, pan right, orbit, crane up, …")
    lens: str = Field(description="e.g. 24mm wide, 50mm, 85mm portrait")


class ShotSpec(BaseModel):
    action: str = Field(description="What is visible and happening, written as a visual description")
    camera: CameraSpec
    characters: list[str] = Field(description="character keys visible in the shot")
    target_duration_s: float
    lines: list[LineSpec]
    sfx: list[str] = Field(description="short sound effect descriptions")
    transition_in: str = Field(description="cut, crossfade, fade_from_black")


class SceneSpec(BaseModel):
    title: str
    summary: str
    environment: str = Field(description="environment key from the bible")
    mood: str
    continuity: str = Field(description="Lighting, props, positions later shots must keep consistent")
    shots: list[ShotSpec]


class ChapterBreakdown(BaseModel):
    scenes: list[SceneSpec]
    chapter_summary_for_continuity: str


class TranslatedLine(BaseModel):
    id: str
    text: str


class Translation(BaseModel):
    lines: list[TranslatedLine]


class YouTubeChapterMark(BaseModel):
    title: str
    start_s: float


class YouTubeMetadata(BaseModel):
    title: str
    description: str
    tags: list[str]
    hashtags: list[str]
    thumbnail_prompt: str
