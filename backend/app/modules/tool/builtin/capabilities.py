"""Fallback handler for the capability control tool.

The real query runs in ``ToolService`` where the database session, execution
workspace and authorized agent snapshot are available. Reaching this handler
means the control tool was invoked outside that path.
"""

from __future__ import annotations

from typing import Any

from app.core.contracts import ToolContext
from app.core.exceptions import ToolError


async def capabilities_tool(arguments: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    raise ToolError(
        "platform_capabilities must be executed by the platform tool service"
    )


__all__ = ["capabilities_tool"]
