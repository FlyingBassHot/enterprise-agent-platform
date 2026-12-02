from __future__ import annotations

import asyncio
import uuid

from app.core.contracts import ToolContext, ToolDescriptor, ToolInvocation, UserContext
from app.infrastructure.database.session import get_session_factory
from app.modules.execution.tool_gateway import SessionToolGateway
from app.modules.tool.registry import native_registry
from app.modules.tool.service import ToolService


async def test_session_gateway_is_safe_for_parallel_calls(client, db) -> None:  # noqa: ARG001
    name = f"parallel_{uuid.uuid4().hex[:8]}"
    active = 0
    max_active = 0

    async def handler(arguments: dict, ctx: ToolContext) -> dict:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            await asyncio.sleep(0.2)
            return {"v": arguments.get("v")}
        finally:
            active -= 1

    native_registry.register(
        ToolDescriptor(
            name=name,
            description="probe",
            input_schema={
                "type": "object",
                "properties": {"v": {"type": "integer"}},
            },
            risk_level="low",
            timeout_seconds=10,
        ),
        handler,
    )
    try:
        await ToolService(db).sync_native()
        actor = UserContext(
            user_id="u-gateway", username="tester", permissions={"tools:execute"}
        )
        gateway = SessionToolGateway(get_session_factory())

        loop = asyncio.get_running_loop()
        started = loop.time()
        results = await asyncio.gather(
            *[
                gateway.execute(
                    ToolInvocation(
                        tool_name=name,
                        arguments={"v": index},
                        user_id=actor.user_id,
                        execution_id="exec-gateway",
                        tool_call_id=f"c{index}",
                    ),
                    actor,
                )
                for index in range(2)
            ]
        )
        elapsed = loop.time() - started

        assert all(result.ok for result in results)
        assert [result.output for result in results] == [{"v": 0}, {"v": 1}]
        assert max_active >= 2
        assert elapsed < 0.35

        described = await gateway.describe([name], actor)
        assert [descriptor.name for descriptor in described] == [name]
    finally:
        native_registry.unregister(name)
