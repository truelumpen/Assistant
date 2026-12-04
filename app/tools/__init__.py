"""Every tool the model can call, by name.

To add a tool: write an async `run(user, **args) -> str` in a module here,
wrap it in `Tool` (see base.py), and add the module's TOOLS list below.
"""

from app.tools import memory, web
from app.tools.base import Tool

TOOLS: dict[str, Tool] = {t.name: t for t in [*web.TOOLS, *memory.TOOLS]}
