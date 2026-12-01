"""Extensible language registry.

Adding a language is a data change: append a `Language` entry (or load from a
config file later). Nothing else in the codebase hardcodes language lists.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Language:
    code: str  # BCP-47
    name: str
    native_name: str
    direction: str = "ltr"  # "ltr" | "rtl"
    script: str = "Latn"
    subtitle_font: str = "Noto Sans"
    # Approximate speaking rate for pacing estimates before audio exists (words/min).
    # Real timing always comes from measured TTS audio.
    words_per_minute: int = 150
    # Languages written without spaces (zh, ja) are paced by characters instead of words.
    chars_per_minute: int | None = None
    aliases: tuple[str, ...] = field(default_factory=tuple)


_LANGUAGES: list[Language] = [
    Language("en", "English", "English"),
    Language("ur", "Urdu", "اردو", "rtl", "Arab", "Noto Nastaliq Urdu", 130),
    Language("ar", "Arabic", "العربية", "rtl", "Arab", "Noto Sans Arabic", 125),
    Language("hi", "Hindi", "हिन्दी", "ltr", "Deva", "Noto Sans Devanagari", 140),
    Language("es", "Spanish", "Español", words_per_minute=160),
    Language("fr", "French", "Français", words_per_minute=155),
    Language("de", "German", "Deutsch", words_per_minute=130),
    Language("zh", "Chinese (Mandarin)", "中文", script="Hans", subtitle_font="Noto Sans CJK SC",
             chars_per_minute=260, aliases=("zh-CN", "zh-Hans")),
    Language("ja", "Japanese", "日本語", script="Jpan", subtitle_font="Noto Sans CJK JP",
             chars_per_minute=350),
    Language("ko", "Korean", "한국어", script="Kore", subtitle_font="Noto Sans CJK KR", words_per_minute=140),
    Language("pt", "Portuguese", "Português", words_per_minute=155, aliases=("pt-BR", "pt-PT")),
    Language("tr", "Turkish", "Türkçe", words_per_minute=135),
    Language("fa", "Persian", "فارسی", "rtl", "Arab", "Noto Sans Arabic", 130),
    Language("bn", "Bengali", "বাংলা", script="Beng", subtitle_font="Noto Sans Bengali", words_per_minute=135),
]

_BY_CODE: dict[str, Language] = {}
for _lang in _LANGUAGES:
    _BY_CODE[_lang.code.lower()] = _lang
    for _alias in _lang.aliases:
        _BY_CODE[_alias.lower()] = _lang


def list_languages() -> list[Language]:
    return list(_LANGUAGES)


def get_language(code: str) -> Language:
    try:
        return _BY_CODE[code.lower()]
    except KeyError as exc:
        raise KeyError(f"Unsupported language: {code}") from exc


def is_supported(code: str) -> bool:
    return code.lower() in _BY_CODE


def estimate_speech_seconds(text: str, code: str) -> float:
    """Rough pre-TTS estimate used only for planning. Never used for subtitle timing."""
    lang = get_language(code)
    if lang.chars_per_minute:
        units = len([c for c in text if not c.isspace()])
        return max(0.5, units / lang.chars_per_minute * 60)
    words = len(text.split())
    return max(0.5, words / lang.words_per_minute * 60)
