"""What a tool is: a plain async function plus the description the model reads."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Seen:
    """A tool result the model should look at, not only read: text plus images
    (base64 JPEG or PNG), e.g. a screenshot of the user's screen."""
    text: str
    images: list[str] = field(default_factory=list)
    # Keep the image with the chat (e.g. a screenshot the user asked for).
    # Otherwise it's shown live only, like each step's screenshot of their screen.
    keep: bool = False


@dataclass(frozen=True)
class Shown:
    """A tool result that also puts something in the chat for the user, kept
    with the message: a card, e.g. {"kind": "map", "place": "Chicago"}."""
    text: str
    card: dict


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict  # JSON Schema for the arguments
    run: Callable[..., Awaitable[str | Seen | Shown]]  # run(user, **args) -> what the model gets back
    label: Callable[[dict], str]  # what the user sees, e.g. "Searching the web for …"
    # Risky tools act on the world (send, delete, run). In "ask first" mode the
    # user must approve each call before it runs.
    risky: bool = False
    # Ask even with full access: tools from third-party servers (MCP connectors).
    always_ask: bool = False
    # Tools that act in the user's cloud computer browser: the chat opens the live view.
    shows_computer: bool = False
    # An optional check that runs before approval: before(user, args). If it
    # returns something, the model gets that instead and the tool doesn't run.
    before: Callable[[dict, dict], Awaitable[str | Seen | None]] | None = None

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
