"""What a tool is: a plain async function plus the description the model reads."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict  # JSON Schema for the arguments
    run: Callable[..., Awaitable[str]]  # run(user, **args) -> text for the model
    label: Callable[[dict], str]  # what the user sees, e.g. "Searching the web for …"
    # Risky tools act on the world (send, delete, run). In "ask first" mode the
    # user must approve each call before it runs.
    risky: bool = False
    # Tools that act in the user's cloud computer browser: the chat opens the live view.
    shows_computer: bool = False

    def schema(self) -> dict:
        """The format Ollama expects in the `tools` list."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }
