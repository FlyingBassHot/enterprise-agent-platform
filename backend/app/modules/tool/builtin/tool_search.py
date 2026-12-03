"""Fallback handler for the tool-search control tool.

The real search runs inside ``ToolService`` where the authorized tool set and
database session are available. Reaching this handler means the control tool was
executed outside that path, so fail loudly instead of returning an empty list.
"""

from __future__ import annotations

from typing import Any

from app.core.contracts import ToolContext
from app.core.exceptions import ToolError


async def search_tools_tool(
    arguments: dict[str, Any], ctx: ToolContext
) -> dict[str, Any]:
    raise ToolError(
        "platform_search_tools must be executed by the platform tool service"
    )


__all__ = ["search_tools_tool"]
