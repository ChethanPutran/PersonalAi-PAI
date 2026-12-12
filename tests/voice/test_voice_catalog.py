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
