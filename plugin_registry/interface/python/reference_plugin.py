"""Reference implementation of `contract.echo`, used by the conformance vectors (../vectors.json)."""
from plugin import Plugin, error, ok


class EchoPlugin(Plugin):
    def describe(self) -> dict:
        return {"name": "contract", "capabilities": ["contract.echo", "contract.fail", "contract.typed", "contract.sum", "contract.blob"], "permissions": []}

    def invoke(self, capability: str, parameters: dict) -> dict:
        if capability == "contract.echo":
            text = parameters.get("text")
            if not isinstance(text, str):
                return error("bad_parameter", "text must be a string")
            return ok(text=text, length=len(text))
        if capability == "contract.typed":
            return ok(value=parameters.get("value"))
        if capability == "contract.sum":
            a, b = parameters.get("a"), parameters.get("b")
            if isinstance(a, bool) or isinstance(b, bool) or not isinstance(a, int) or not isinstance(b, int):
                return error("bad_parameter", "a and b must be integers")
            return ok(sum=a + b, big=9007199254740993)
        if capability == "contract.fail":
            return error("device_error", "always fails", hint="this capability exists to test errors")
        return error("unknown_capability", f"unknown capability {capability}")

    def shutdown(self) -> None:
        pass
