"""Piper voices offered in the admin Settings dropdown (``voice.piper_voice``).

Names are checked against https://huggingface.co/rhasspy/piper-voices (the folders that exist for each speaker). The
setting itself stays free text: any other name Piper publishes still works (the dropdown has a "Custom..." entry), and
a voice that is not in this list is kept and shown as "(current)". Pure data: nothing here imports the voice runtime.
"""

from __future__ import annotations

# (speaker, accent, gender, [qualities that exist], note)
_SPEAKERS: tuple[tuple[str, str, str, str, tuple[str, ...], str], ...] = (
    ("en_US", "ryan", "Ryan", "male", ("high", "medium"), "clear, natural"),
    ("en_US", "joe", "Joe", "male", ("medium",), ""),
    ("en_US", "john", "John", "male", ("medium",), ""),
    ("en_US", "bryce", "Bryce", "male", ("medium",), ""),
    ("en_US", "norman", "Norman", "male", ("medium",), ""),
    ("en_US", "sam", "Sam", "male", ("medium",), ""),
    ("en_US", "kusal", "Kusal", "male", ("medium",), ""),
    ("en_US", "hfc_male", "HFC", "male", ("medium",), ""),
    ("en_US", "danny", "Danny", "male", ("low",), "lower quality"),
    ("en_GB", "alan", "Alan", "male", ("medium",), ""),
    ("en_GB", "northern_english_male", "Northern English", "male", ("medium",), ""),
    ("en_US", "lessac", "Lessac", "female", ("high", "medium"), "default"),
    ("en_US", "amy", "Amy", "female", ("medium",), ""),
    ("en_US", "kathleen", "Kathleen", "female", ("medium",), ""),
    ("en_US", "kristin", "Kristin", "female", ("medium",), ""),
    ("en_US", "hfc_female", "HFC", "female", ("medium",), ""),
    ("en_US", "ljspeech", "LJ Speech", "female", ("high", "medium"), ""),
    ("en_GB", "alba", "Alba", "female", ("medium",), ""),
    ("en_GB", "jenny_dioco", "Jenny", "female", ("medium",), ""),
    ("en_GB", "cori", "Cori", "female", ("high", "medium"), ""),
    ("en_GB", "southern_english_female", "Southern English", "female", ("low",), "lower quality"),
)


# Community voices that are not in rhasspy/piper-voices: name -> (label, download URL with {ext}). Only these exact
# names may be fetched from outside that repository, and only from a host the downloader allows.
COMMUNITY_PIPER: dict[str, tuple[str, str]] = {
    "en_GB-jarvis-medium": (
        "Jarvis, male, British English (medium quality, community voice by jgkawell)",
        "https://huggingface.co/jgkawell/jarvis/resolve/main/en/en_GB/jarvis/medium/jarvis-medium{ext}",
    ),
}


def piper_voice_choices() -> list[dict[str, str]]:
    """``[{"value": "en_US-ryan-high", "label": "Ryan, male, US English (high quality, clear, natural)"}, ...]``."""
    out: list[dict[str, str]] = []
    for locale, speaker, name, gender, qualities, note in _SPEAKERS:
        accent = "US English" if locale == "en_US" else "British English"
        for q in qualities:
            extra = ", ".join(x for x in (f"{q} quality", note) if x)
            out.append({"value": f"{locale}-{speaker}-{q}", "label": f"{name}, {gender}, {accent} ({extra})"})
    out.extend({"value": v, "label": label} for v, (label, _url) in COMMUNITY_PIPER.items())
    return out


def espeak_voice_choices() -> list[dict[str, str]]:
    return [
        {"value": "en", "label": "English (default)"},
        {"value": "en+m3", "label": "English, male"},
        {"value": "en+m7", "label": "English, male (deeper)"},
        {"value": "en+f3", "label": "English, female"},
        {"value": "en+f4", "label": "English, female (softer)"},
        {"value": "en-gb", "label": "British English"},
        {"value": "en-gb+m3", "label": "British English, male"},
        {"value": "en-gb+f3", "label": "British English, female"},
        {"value": "en-us", "label": "American English"},
        {"value": "hi", "label": "Hindi"},
    ]


def openai_voice_choices() -> list[dict[str, str]]:
    """The built-in OpenAI speech voices (the service also accepts newer ones: use "Custom name...")."""
    return [
        {"value": v, "label": v.capitalize()}
        for v in ("alloy", "ash", "ballad", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer", "verse")
    ]


def whisper_model_choices() -> list[dict[str, str]]:
    """Models the self-hosted Whisper server (Speaches) can load, as Hugging Face ids. Install one once (design_docs/10_llm_and_voice/voice_pipeline.md)."""
    return [
        {"value": "Systran/faster-whisper-large-v3", "label": "Large v3 (best accuracy, ~3 GB, needs a GPU)"},
        {
            "value": "deepdml/faster-whisper-large-v3-turbo-ct2",
            "label": "Large v3 Turbo (near large-v3 accuracy, much faster)",
        },
        {"value": "Systran/faster-distil-whisper-large-v3", "label": "Distil Large v3 (English, fast)"},
        {"value": "Systran/faster-whisper-large-v2", "label": "Large v2"},
        {"value": "Systran/faster-whisper-medium", "label": "Medium (multilingual)"},
        {"value": "Systran/faster-whisper-medium.en", "label": "Medium (English only)"},
        {"value": "Systran/faster-whisper-small", "label": "Small (multilingual, runs on CPU)"},
        {"value": "Systran/faster-whisper-small.en", "label": "Small (English only, runs on CPU)"},
        {"value": "Systran/faster-whisper-base", "label": "Base (multilingual, fastest useful)"},
        {"value": "Systran/faster-whisper-base.en", "label": "Base (English only)"},
        {"value": "Systran/faster-whisper-tiny", "label": "Tiny (multilingual, lowest accuracy)"},
        {"value": "Systran/faster-whisper-tiny.en", "label": "Tiny (English only)"},
    ]


_LANGUAGES = (
    ("en", "English"),
    ("hi", "Hindi"),
    ("kn", "Kannada"),
    ("ta", "Tamil"),
    ("te", "Telugu"),
    ("ml", "Malayalam"),
    ("mr", "Marathi"),
    ("bn", "Bengali"),
    ("gu", "Gujarati"),
    ("pa", "Punjabi"),
    ("ur", "Urdu"),
    ("es", "Spanish"),
    ("fr", "French"),
    ("de", "German"),
    ("it", "Italian"),
    ("pt", "Portuguese"),
    ("nl", "Dutch"),
    ("ru", "Russian"),
    ("pl", "Polish"),
    ("tr", "Turkish"),
    ("ar", "Arabic"),
    ("zh", "Chinese"),
    ("ja", "Japanese"),
    ("ko", "Korean"),
    ("id", "Indonesian"),
    ("vi", "Vietnamese"),
    ("th", "Thai"),
    ("uk", "Ukrainian"),
    ("sv", "Swedish"),
)


def language_choices() -> list[dict[str, str]]:
    """Language codes (ISO 639-1) for speech recognition. Not set = detect the language (Whisper) / the model's own (Vosk)."""
    return [{"value": code, "label": f"{name} ({code})"} for code, name in _LANGUAGES]
