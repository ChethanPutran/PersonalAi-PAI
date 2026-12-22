"""ISS-0175: a provider error that echoes the key must not carry it into the exception or the trace."""

from pai.llm.provider import _truncate_for_log, redact_secrets


def test_bearer_and_sk_keys_are_blanked() -> None:
    out = _truncate_for_log('{"error": "bad key sk-abcdef1234567890 / Authorization: Bearer abc123def456"}')
    assert "sk-abcdef1234567890" not in out and "abc123def456" not in out


def test_key_field_is_blanked_but_name_kept() -> None:
    out = redact_secrets('{"api_key": "supersecretvalue99"}')
    assert "supersecretvalue99" not in out and "api_key" in out


def test_plain_text_untouched() -> None:
    assert redact_secrets("model not found") == "model not found"
