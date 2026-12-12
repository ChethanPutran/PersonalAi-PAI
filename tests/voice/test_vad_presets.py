from pai.config.models.voice import VADConfig
from pai.voice.models import SessionStart, SessionUpdate, client_message_adapter
from pai.voice.vad import EnergyVAD
from pai.voice.vad_presets import VadPause, VadSensitivity, tuned_vad


def test_normal_changes_nothing_and_choices_scale_the_base():
    base = VADConfig()
    assert tuned_vad(base) == base
    high = tuned_vad(base, VadSensitivity.HIGH)
    low = tuned_vad(base, VadSensitivity.LOW)
    assert high.energy_threshold < base.energy_threshold < low.energy_threshold
    assert tuned_vad(base, pause=VadPause.QUICK).end_silence_ms < base.end_silence_ms < tuned_vad(base, pause=VadPause.RELAXED).end_silence_ms
    assert base == VADConfig()                                   # the admin's base is never mutated


def test_choices_stay_inside_the_field_limits():
    base = VADConfig(end_silence_ms=200, noise_margin=1.1)
    out = tuned_vad(base, VadSensitivity.HIGH, VadPause.QUICK)
    assert out.end_silence_ms >= 200 and out.noise_margin > 1.0
    VADConfig(**out.model_dump())                                # still validates


def test_wire_messages_accept_only_the_named_choices():
    m = client_message_adapter.validate_python({"type": "session.start", "vad_sensitivity": "high", "vad_pause": "relaxed"})
    assert isinstance(m, SessionStart) and m.vad_sensitivity == "high" and m.vad_pause == "relaxed"
    u = client_message_adapter.validate_python({"type": "session.update", "vad_pause": "quick"})
    assert isinstance(u, SessionUpdate)
    try:
        client_message_adapter.validate_python({"type": "session.update", "vad_pause": "never"})
    except ValueError:
        pass
    else:
        raise AssertionError("an unknown choice must be refused")


def test_a_live_update_changes_how_long_a_silence_ends_the_turn():
    from pai.voice.audio import sine
    base = VADConfig()
    for pause, ended in ((VadPause.QUICK, True), (VadPause.RELAXED, False)):
        vad = EnergyVAD(tuned_vad(base, pause=pause), 16000)
        vad.process(sine(300, 400, 16000, amplitude=0.5) if _accepts_amp() else sine(300, 400, 16000))
        events = vad.process(b"\x00\x00" * int(16000 * 0.55))    # 550 ms of silence
        assert any(e.kind == "speech_end" for e in events) is ended


def _accepts_amp() -> bool:
    import inspect
    from pai.voice.audio import sine
    return "amplitude" in inspect.signature(sine).parameters
