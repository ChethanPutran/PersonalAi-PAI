import re

from pai.config.models.voice import VoiceConfig
from pai.config.models.voice_catalog import piper_voice_choices


def test_catalog_names_are_piper_names_unique_and_labelled():
    choices = piper_voice_choices()
    ids = [c["value"] for c in choices]
    assert len(ids) == len(set(ids)) > 15
    for c in choices:
        assert re.match(r"^[a-z]{2}_[A-Z]{2}-[a-z_]+-(x_low|low|medium|high)$", c["value"]), c
        assert re.search(r"\b(male|female)\b", c["label"])
    assert any("male," in c["label"] and "female" not in c["label"] for c in choices)       # there are male voices


def test_the_default_voice_is_in_the_list_and_the_schema_carries_it():
    default = VoiceConfig().text_to_speech.piper.voice
    assert default in {c["value"] for c in piper_voice_choices()}
    from pai.config.models.voice import PiperConfig
    prop = PiperConfig.model_json_schema()["properties"]["voice"]
    assert prop["x-choices"] == piper_voice_choices() and prop["type"] == "string"
    assert PiperConfig(voice="en_US-anyone-medium").voice == "en_US-anyone-medium"   # a custom name is still valid


def test_community_jarvis_voice_is_offered_and_fetched_from_its_own_repo(tmp_path, monkeypatch):
    from pai.config.models.voice_catalog import COMMUNITY_PIPER, piper_voice_choices
    from pai.voice.providers import local_models as lm

    assert "en_GB-jarvis-medium" in {c["value"] for c in piper_voice_choices()}
    urls = []
    monkeypatch.setattr(lm, "_download", lambda url, dest: urls.append((url, dest.name)))
    monkeypatch.setattr(lm, "_background", lambda key, d, fn, what: (fn(), type("J", (), {"future": None})())[1])
    try:
        lm.ensure_piper_voice(str(tmp_path), "en_GB-jarvis-medium", download=True)
    except lm.VoiceModelPending:
        pass
    assert urls == [(COMMUNITY_PIPER["en_GB-jarvis-medium"][1].format(ext=e), f"en_GB-jarvis-medium{e}")
                    for e in (".onnx.json", ".onnx")]
    assert all(u.startswith("https://huggingface.co/jgkawell/jarvis/") for u, _ in urls)


def test_language_and_whisper_model_are_dropdowns_in_the_schema():
    from pai.config.models.voice import VoiceConfig
    props = VoiceConfig.model_json_schema()["properties"]
    lang = props["language"]
    assert any(c["value"] == "en" for c in _choices(lang))
    schema = VoiceConfig.model_json_schema()
    whisper = schema["$defs"]["WhisperServerConfig"]["properties"]["model"]
    assert whisper["default"] in {c["value"] for c in whisper["x-choices"]}
    piper = schema["$defs"]["PiperConfig"]["properties"]["voice"]
    assert piper["x-preview"] == "tts"


def _choices(node):
    if "x-choices" in node:
        return node["x-choices"]
    for alt in node.get("anyOf", []):
        if "x-choices" in alt:
            return alt["x-choices"]
    return []
