from __future__ import annotations

import asyncio
import io
import ipaddress
import uuid
from datetime import datetime
from typing import Any

import httpx
import pytest
from httpx import AsyncClient

from app.core.config import get_settings
from app.core.contracts import ToolContext, ToolDescriptor, UserContext
from app.core.exceptions import PermissionDeniedError, ToolError
from app.core.plan import PLAN_TOOL_NAME
from app.modules.execution.service import _TASKS
from app.modules.runtime.checkpoint import close_checkpointer
from app.modules.tool.builtin import (
    BASELINE_TOOL_NAMES,
    SEARCH_TOOL_NAME,
    TOOL_NAMES,
    effective_tool_names,
    register_builtin_tools,
)
from app.modules.tool.builtin import http as builtin_http
from app.modules.tool.builtin import web_fetch as builtin_web_fetch
from app.modules.tool.builtin.artifacts import parse_artifact_tool, read_artifact_tool
from app.modules.tool.builtin.calculator import calculator_tool
from app.modules.tool.builtin.plan import update_plan_tool
from app.modules.tool.builtin.search import web_search_tool
from app.modules.tool.builtin.time import current_time_tool
from app.modules.tool.builtin.web_fetch import web_fetch_tool
from app.modules.tool.models import Tool
from app.modules.tool.registry import NativeToolRegistry
from app.modules.tool.service import ToolService

API = "/api/v1"


def _ctx(user: UserContext | None = None, tool_name: str = "platform_current_time") -> ToolContext:
    return ToolContext(
        user=user or UserContext(user_id="u-1", username="tester"),
        tool_name=tool_name,
    )


@pytest.fixture(autouse=True)
async def _drain_execution_tasks():
    yield
    tasks = [task for task in _TASKS.values() if not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    await close_checkpointer()


async def test_builtin_descriptors_register() -> None:
    registry = NativeToolRegistry()
    descriptors = register_builtin_tools(registry)
    assert sorted(registry.names()) == sorted(TOOL_NAMES)
    assert [descriptor.name for descriptor in descriptors] == list(TOOL_NAMES)
    by_name = {descriptor.name: descriptor for descriptor in descriptors}
    assert by_name["platform_current_time"].risk_level == "low"
    assert by_name["platform_read_artifact"].risk_level == "low"
    assert by_name["platform_parse_artifact"].risk_level == "low"
    parse_schema = by_name["platform_parse_artifact"].input_schema
    assert parse_schema["required"] == ["artifact_id"]
    assert parse_schema["properties"]["max_chars"]["maximum"] == 20000
    assert by_name["platform_http_request"].risk_level == "medium"
    assert by_name["platform_http_request"].requires_approval is False
    http_schema = by_name["platform_http_request"].input_schema
    assert http_schema["properties"]["method"]["enum"] == ["GET", "POST"]
    assert http_schema["required"] == ["url"]
    plan_schema = by_name[PLAN_TOOL_NAME].input_schema
    assert plan_schema["required"] == ["plan"]
    assert by_name[PLAN_TOOL_NAME].risk_level == "low"


async def test_current_time_defaults_to_utc() -> None:
    output = await current_time_tool({}, _ctx())
    assert output["timezone"] == "UTC"
    parsed = datetime.fromisoformat(output["iso8601"])
    assert parsed.utcoffset().total_seconds() == 0
    assert output["utc_offset"] == "+00:00"
    assert isinstance(output["epoch_seconds"], int)


async def test_current_time_uses_iana_zone() -> None:
    output = await current_time_tool({"tz": "Asia/Shanghai"}, _ctx())
    assert output["utc_offset"] == "+08:00"
    assert datetime.fromisoformat(output["iso8601"]).utcoffset().total_seconds() == 8 * 3600


async def test_update_plan_tool_validates_and_returns_plan() -> None:
    plan = [
        {"id": "1", "title": "读取附件", "status": "in_progress"},
        {"id": "2", "title": "汇总", "status": "pending"},
    ]
    output = await update_plan_tool(
        {"plan": plan}, _ctx(tool_name=PLAN_TOOL_NAME)
    )
    assert output["count"] == 2
    assert output["plan"] == plan

    with pytest.raises(ToolError, match="Invalid plan"):
        await update_plan_tool(
            {"plan": [{"id": "1", "title": "坏状态", "status": "doneish"}]},
            _ctx(tool_name=PLAN_TOOL_NAME),
        )


async def test_current_time_rejects_unknown_zone() -> None:
    with pytest.raises(ToolError):
        await current_time_tool({"tz": "Mars/Olympus"}, _ctx())


async def test_read_artifact_returns_truncated_text(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    from app.modules.permission.service import PermissionService

    body = ("col_a,col_b\n" + "\n".join(f"{index},{index * 2}" for index in range(120))).encode()
    upload = await client.post(
        f"{API}/artifacts",
        headers=admin,
        files={"file": ("rows.csv", body, "text/csv")},
    )
    assert upload.status_code == 201, upload.text
    artifact = upload.json()

    permissions = PermissionService(db)
    user = await permissions.repo.get_user_by_username("admin")
    assert user is not None
    actor = await permissions.load_context(user.id)

    output = await read_artifact_tool(
        {"artifact_id": artifact["id"], "max_chars": 500},
        _ctx(actor, tool_name="platform_read_artifact"),
    )
    assert output["filename"] == "rows.csv"
    assert output["size"] == len(body)
    assert output["truncated"] is True
    assert len(output["content"]) == 500
    assert output["total_chars"] > 500
    assert output["content"].startswith("col_a,col_b")


async def test_parse_artifact_returns_located_sections_and_continuation(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    import docx

    from app.modules.permission.service import PermissionService

    document = docx.Document()
    document.add_heading("第一章 函数", level=1)
    document.add_paragraph("函数定义。" * 120)
    document.add_heading("第二章 极限", level=2)
    document.add_paragraph("极限定义。")
    buffer = io.BytesIO()
    document.save(buffer)

    upload = await client.post(
        f"{API}/artifacts",
        headers=admin,
        files={
            "file": (
                "syllabus.docx",
                buffer.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert upload.status_code == 201, upload.text
    artifact = upload.json()

    permissions = PermissionService(db)
    user = await permissions.repo.get_user_by_username("admin")
    assert user is not None
    actor = await permissions.load_context(user.id)
    ctx = _ctx(actor, tool_name="platform_parse_artifact")

    first = await parse_artifact_tool(
        {"artifact_id": artifact["id"], "max_chars": 500}, ctx
    )
    assert first["parser"] == "docx"
    assert first["status"] == "ok"
    assert first["sections"][0]["locator_type"] == "section"
    assert first["sections"][0]["locator"] == "第一章 函数"
    assert first["returned_sections"] == 1
    assert first["truncated"] is True
    assert first["next_section"] == 1
    assert first["next_char_offset"] == 500

    second = await parse_artifact_tool(
        {
            "artifact_id": artifact["id"],
            "section_start": first["next_section"],
            "char_offset": first["next_char_offset"],
            "max_chars": 1000,
        },
        ctx,
    )
    assert second["status"] == "ok"
    assert second["truncated"] is False
    assert second["next_section"] is None
    by_locator = {section["locator"]: section["text"] for section in second["sections"]}
    assert "第一章 函数" in by_locator
    assert "第二章 极限" in by_locator
    assert by_locator["第一章 函数"].endswith("函数定义。")
    assert "极限定义" in by_locator["第二章 极限"]


async def test_read_artifact_parses_docx(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    import docx

    from app.modules.permission.service import PermissionService

    document = docx.Document()
    document.add_heading("Finance Policy", level=1)
    document.add_paragraph("Expense reimbursement requires receipts.")
    buffer = io.BytesIO()
    document.save(buffer)
    upload = await client.post(
        f"{API}/artifacts",
        headers=admin,
        files={
            "file": (
                "policy.docx",
                buffer.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert upload.status_code == 201, upload.text
    artifact = upload.json()

    permissions = PermissionService(db)
    user = await permissions.repo.get_user_by_username("admin")
    assert user is not None
    actor = await permissions.load_context(user.id)

    output = await read_artifact_tool(
        {"artifact_id": artifact["id"]},
        _ctx(actor, tool_name="platform_read_artifact"),
    )

    assert output["metadata"]["parser"] == "docx"
    assert "Expense reimbursement requires receipts." in output["content"]
    assert output["sections"]
    assert output["sections"][0]["metadata"]["section"] == "Finance Policy"
    assert output["total_chars"] == len(output["content"])


async def test_read_artifact_parses_pdf(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    from app.modules.permission.service import PermissionService

    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=200)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 20 100 Td (Hello PDF report) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = io.BytesIO()
    writer.write(buffer)
    upload = await client.post(
        f"{API}/artifacts",
        headers=admin,
        files={"file": ("report.pdf", buffer.getvalue(), "application/pdf")},
    )
    assert upload.status_code == 201, upload.text
    artifact = upload.json()

    permissions = PermissionService(db)
    user = await permissions.repo.get_user_by_username("admin")
    assert user is not None
    actor = await permissions.load_context(user.id)

    output = await read_artifact_tool(
        {"artifact_id": artifact["id"]},
        _ctx(actor, tool_name="platform_read_artifact"),
    )

    assert output["metadata"]["parser"] == "pdf"
    assert output["metadata"]["pages"] == 1
    assert "Hello PDF report" in output["content"]
    assert output["sections"][0]["metadata"] == {"page": 1}


async def test_read_artifact_denies_other_user(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    from app.modules.permission.service import PermissionService

    upload = await client.post(
        f"{API}/artifacts",
        headers=admin,
        files={"file": ("secret.md", "# private notes", "text/markdown")},
    )
    assert upload.status_code == 201, upload.text

    username = f"viewer_{uuid.uuid4().hex[:8]}"
    created = await client.post(
        f"{API}/users",
        headers=admin,
        json={"username": username, "password": "viewer-pass-123", "role_names": ["viewer"]},
    )
    assert created.status_code == 201, created.text

    permissions = PermissionService(db)
    other = await permissions.repo.get_user_by_username(username)
    assert other is not None
    actor = await permissions.load_context(other.id)

    with pytest.raises(PermissionDeniedError):
        await read_artifact_tool(
            {"artifact_id": upload.json()["id"]},
            _ctx(actor, tool_name="platform_read_artifact"),
        )


async def test_http_request_denied_without_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "http_tool_allowed_hosts", [])
    with pytest.raises(ToolError, match="disabled"):
        await builtin_http.http_request_tool(
            {"url": "https://api.example.com/health"},
            _ctx(tool_name="platform_http_request"),
        )


async def test_http_request_blocks_private_address(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "http_tool_allowed_hosts", ["localhost"])

    async def _resolve(host: str, port: int) -> list[ipaddress.IPv4Address]:
        return [ipaddress.ip_address("127.0.0.1")]

    monkeypatch.setattr(builtin_http, "_resolve_addresses", _resolve)
    with pytest.raises(ToolError, match="non-public"):
        await builtin_http.http_request_tool(
            {"url": "http://localhost:8080/admin"},
            _ctx(tool_name="platform_http_request"),
        )


async def test_http_request_rejects_unlisted_host_in_allowlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "http_tool_allowed_hosts", [".example.com"])

    async def _resolve(host: str, port: int) -> list[ipaddress.IPv4Address]:
        return [ipaddress.ip_address("93.184.216.34")]

    monkeypatch.setattr(builtin_http, "_resolve_addresses", _resolve)
    with pytest.raises(ToolError, match="not in APP_HTTP_TOOL_ALLOWED_HOSTS"):
        await builtin_http.http_request_tool(
            {"url": "https://api.example.org/data"},
            _ctx(tool_name="platform_http_request"),
        )


async def test_http_request_caps_response_and_does_not_follow_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "http_tool_allowed_hosts", ["api.example.com"])
    monkeypatch.setattr(settings, "http_tool_max_response_kb", 1)
    calls: list[httpx.Request] = []

    async def _resolve(host: str, port: int) -> list[ipaddress.IPv4Address]:
        return [ipaddress.ip_address("93.184.216.34")]

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/plain; charset=utf-8"},
            content=b"x" * 5000,
        )

    def _client(timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(_handler),
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
        )

    monkeypatch.setattr(builtin_http, "_resolve_addresses", _resolve)
    monkeypatch.setattr(builtin_http, "build_client", _client)
    output = await builtin_http.http_request_tool(
        {"url": "https://api.example.com/resource", "headers": {"X-Trace": "abc"}},
        _ctx(tool_name="platform_http_request"),
    )
    assert output["status"] == 200
    assert output["truncated"] is True
    assert len(output["text"]) == 1024
    assert calls[0].headers["X-Trace"] == "abc"

    def _redirect(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(302, headers={"location": "https://evil.example.net/"})

    monkeypatch.setattr(
        builtin_http,
        "build_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(_redirect),
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
        ),
    )
    redirected = await builtin_http.http_request_tool(
        {"url": "https://api.example.com/go"},
        _ctx(tool_name="platform_http_request"),
    )
    assert redirected["status"] == 302
    assert redirected["location"] == "https://evil.example.net/"
    assert len(calls) == 2


async def test_http_request_forbids_host_header(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "http_tool_allowed_hosts", ["api.example.com"])
    with pytest.raises(ToolError, match="must not be set"):
        await builtin_http.http_request_tool(
            {"url": "https://api.example.com/", "headers": {"Host": "internal"}},
            _ctx(tool_name="platform_http_request"),
        )


async def test_sync_native_skips_conflicting_source_type(
    client: AsyncClient, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = f"platform_probe_{uuid.uuid4().hex[:8]}"

    async def _handler(arguments: dict[str, Any], ctx: ToolContext) -> Any:
        return {}

    registry = NativeToolRegistry()
    registry.register(
        ToolDescriptor(
            name=name,
            description="probe",
            input_schema={"type": "object", "properties": {}},
            risk_level="low",
            timeout_seconds=5,
        ),
        _handler,
    )
    db.add(
        Tool(
            name=name,
            display_name=name,
            description="operator-owned http tool",
            version="1.0.0",
            source_type="http",
            input_schema={"type": "object", "properties": {}},
            risk_level="low",
            timeout_seconds=10,
            config={"method": "GET", "url": "https://example.com", "headers": {}, "query": {}},
            enabled=True,
        )
    )
    await db.flush()

    monkeypatch.setattr("app.modules.tool.service.native_registry", registry)
    synced = await ToolService(db).sync_native()
    assert synced == 0

    stored = await ToolService(db).repo.get_by_name(name)
    assert stored is not None
    assert stored.source_type == "http"


async def test_seed_general_assistant_binds_baseline_tools(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    from app.modules.agent.seed import seed_general_assistant
    from app.modules.agent.service import AgentService
    from app.modules.model.schemas import ModelConfigCreate, ProviderCreate
    from app.modules.model.service import ModelService
    from app.modules.permission.service import PermissionService
    from app.modules.prompt.service import PromptService

    suffix = uuid.uuid4().hex[:8]
    models = ModelService(db)
    provider = await models.create_provider(
        ProviderCreate(name=f"seed-provider-{suffix}", provider_type="mock")
    )
    config = await models.create_config(
        ModelConfigCreate(
            name=f"seed-config-{suffix}",
            provider_id=provider.id,
            model_name="mock-agent",
        )
    )
    permissions = PermissionService(db)
    user = await permissions.repo.get_user_by_username("admin")
    assert user is not None
    actor = await permissions.load_context(user.id)

    result = await seed_general_assistant(
        AgentService(db), PromptService(db), ToolService(db), actor, config.id
    )
    assert result["agent_status"] == "published"
    assert result["tool_names"] == list(TOOL_NAMES)

    again = await seed_general_assistant(
        AgentService(db), PromptService(db), ToolService(db), actor, config.id
    )
    assert again["agent_version_id"] == result["agent_version_id"]

    agent = await AgentService(db).get_agent(result["agent_id"], actor)
    assert agent.draft_config.tools == list(TOOL_NAMES)
    assert agent.status == "published"


async def test_builtin_time_tool_runs_end_to_end(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    suffix = uuid.uuid4().hex[:8]
    provider = await client.post(
        f"{API}/model-providers",
        headers=admin,
        json={"name": f"mock-provider-{suffix}", "provider_type": "mock"},
    )
    assert provider.status_code == 201, provider.text
    script = [
        {
            "tool_calls": [
                {"name": "platform_current_time", "arguments": {"tz": "Asia/Shanghai"}}
            ]
        },
        {"content": "当前时间已获取"},
    ]
    config = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": f"mock-config-{suffix}",
            "provider_id": provider.json()["id"],
            "model_name": "mock-agent",
            "extra": {"script": script},
        },
    )
    assert config.status_code == 201, config.text
    prompt = await client.post(
        f"{API}/prompts", headers=admin, json={"name": f"prompt-{suffix}"}
    )
    assert prompt.status_code == 201, prompt.text
    prompt_id = prompt.json()["id"]
    version = await client.post(
        f"{API}/prompts/{prompt_id}/versions",
        headers=admin,
        json={"system_prompt": "你是端到端测试助手", "publish": True},
    )
    assert version.status_code == 201, version.text
    agent = await client.post(
        f"{API}/agents",
        headers=admin,
        json={
            "name": f"agent-{suffix}",
            "config": {
                "model": {"config_id": config.json()["id"]},
                "prompt": {"prompt_id": prompt_id, "version_id": version.json()["id"]},
                "tools": list(TOOL_NAMES),
                "retrieval": {"enabled": False},
            },
        },
    )
    assert agent.status_code == 201, agent.text
    agent_id = agent.json()["id"]
    published = await client.post(f"{API}/agents/{agent_id}/publish", headers=admin)
    assert published.status_code == 200, published.text

    execution = await client.post(
        f"{API}/executions", headers=admin, json={"agent_id": agent_id, "input": "现在几点？"}
    )
    assert execution.status_code == 201, execution.text
    execution_id = execution.json()["id"]

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 15
    detail: dict[str, Any] = {}
    while loop.time() < deadline:
        response = await client.get(f"{API}/executions/{execution_id}", headers=admin)
        assert response.status_code == 200, response.text
        detail = response.json()
        if detail["status"] in {"completed", "failed", "cancelled"}:
            break
        await asyncio.sleep(0.02)
    assert detail.get("status") == "completed", detail
    assert detail["output_text"] == "当前时间已获取"

    events = await client.get(f"{API}/executions/{execution_id}/events", headers=admin)
    assert events.status_code == 200, events.text
    completed = [
        event
        for event in events.json()
        if event["type"] == "tool_call_completed"
        and event["payload"].get("tool_name") == "platform_current_time"
    ]
    assert completed, events.json()
    assert completed[0]["payload"]["status"] in {"success", "completed"}


def test_baseline_names_exclude_time_and_preserve_order() -> None:
    assert "platform_current_time" not in BASELINE_TOOL_NAMES
    assert list(BASELINE_TOOL_NAMES) == [
        PLAN_TOOL_NAME,
        "platform_read_artifact",
        "platform_http_request",
        "platform_web_search",
        "platform_web_fetch",
        "platform_calculator",
        SEARCH_TOOL_NAME,
        "create_artifact",
    ]
    assert effective_tool_names(["echo", PLAN_TOOL_NAME]) == [
        *BASELINE_TOOL_NAMES,
        "echo",
    ]


async def test_calculator_evaluates_and_rejects_unsafe_input() -> None:
    output = await calculator_tool({"expression": "(1200 * 3) / 7"}, _ctx())
    assert output["result"] == pytest.approx(514.2857142857143)

    output = await calculator_tool({"expression": "2 ** 3 ** 2"}, _ctx())
    assert output["result"] == 512

    for expression in ("1 / 0", "2 ** 101", "100000 ** 100", "__import__('os')", "1 +"):
        with pytest.raises(ToolError):
            await calculator_tool({"expression": expression}, _ctx())


async def test_web_search_requires_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "search_url", "", raising=False)

    with pytest.raises(ToolError, match="not configured"):
        await web_search_tool({"query": "hello"}, _ctx())


async def test_web_search_normalizes_provider_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SearchResponse:
        status_code = 200
        text = ""

        def json(self) -> dict[str, Any]:
            return {
                "results": [
                    {"title": "A", "url": "https://a.test", "content": "alpha"},
                    {"title": "B", "url": "https://b.test", "snippet": "beta"},
                    {"title": "no url"},
                ]
            }

    class SearchClient:
        async def __aenter__(self) -> SearchClient:
            return self

        async def __aexit__(self, *exc: object) -> bool:
            return False

        async def get(self, *args: Any, **kwargs: Any) -> SearchResponse:
            return SearchResponse()

    settings = get_settings()
    monkeypatch.setattr(settings, "search_url", "http://search.test/search", raising=False)
    monkeypatch.setattr(settings, "search_api_key", "", raising=False)
    monkeypatch.setattr(
        "app.modules.tool.builtin.search.httpx.AsyncClient",
        lambda *args, **kwargs: SearchClient(),
    )

    output = await web_search_tool({"query": "hello", "max_results": 5}, _ctx())

    assert output["count"] == 2
    assert output["results"][0] == {
        "title": "A",
        "url": "https://a.test",
        "snippet": "alpha",
    }
    assert output["results"][1]["snippet"] == "beta"


async def test_web_fetch_extracts_html(monkeypatch: pytest.MonkeyPatch) -> None:
    import ipaddress

    class FetchResponse:
        status_code = 200
        headers = {"content-type": "text/html; charset=utf-8"}
        url = "https://example.test/article"

        async def aiter_bytes(self):
            yield b"<html><head><title>Readable title</title></head><body><main><h1>Hello</h1><p>Useful body text.</p><script>bad()</script><a href='/next'>next</a></main></body></html>"

    class FetchContext:
        async def __aenter__(self):
            return FetchResponse()

        async def __aexit__(self, *exc: object) -> bool:
            return False

    class FetchClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc: object) -> bool:
            return False

        def stream(self, *args: Any, **kwargs: Any) -> FetchContext:
            return FetchContext()

    async def public_addresses(host: str, port: int):
        return [ipaddress.ip_address("93.184.216.34")]

    monkeypatch.setattr(builtin_web_fetch, "_resolve_addresses", public_addresses)
    monkeypatch.setattr(builtin_web_fetch, "build_client", lambda timeout: FetchClient())

    output = await web_fetch_tool({"url": "https://example.test/article"}, _ctx())
    assert output["title"] == "Readable title"
    assert "Useful body text" in output["text"]
    assert "bad()" not in output["text"]
    assert output["links"] == ["https://example.test/next"]


async def test_web_fetch_blocks_private_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ipaddress

    async def private_addresses(host: str, port: int):
        return [ipaddress.ip_address("127.0.0.1")]

    monkeypatch.setattr(builtin_web_fetch, "_resolve_addresses", private_addresses)

    with pytest.raises(ToolError, match="non-public"):
        await web_fetch_tool({"url": "https://example.test"}, _ctx())
