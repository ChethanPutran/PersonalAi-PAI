"""Reference implementation of `contract.echo`, used by the conformance vectors (../vectors.json)."""
from plugin import Plugin, error, ok


class EchoPlugin(Plugin):
    def describe(self) -> dict:
        return {"name": "contract", "capabilities": ["contract.echo", "contract.fail"], "permissions": []}

    def invoke(self, capability: str, parameters: dict) -> dict:
        if capability == "contract.echo":
            text = parameters.get("text")
            if not isinstance(text, str):
                return error("bad_parameter", "text must be a string")
            return ok(text=text, length=len(text))
        if capability == "contract.fail":
            return error("device_error", "always fails", hint="this capability exists to test errors")
        return error("unknown_capability", f"unknown capability {capability}")

    def shutdown(self) -> None:
        pass
