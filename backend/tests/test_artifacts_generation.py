from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import ToolContext, ToolInvocation
from app.core.exceptions import PermissionDeniedError, ToolError
from app.core.ids import new_id
from app.infrastructure.database.session import get_session_factory
from app.modules.execution.artifact_manager import ArtifactManager, friendly_generation_error
from app.modules.execution.artifacts import ArtifactService
from app.modules.execution.events import ExecutionEventSink, serialize_event
from app.modules.execution.generators import generate_artifact
from app.modules.execution.models import AgentExecution, Artifact
from app.modules.execution.repository import ExecutionRepository
from app.modules.execution.service import ExecutionService
from app.modules.permission.service import PermissionService
from app.modules.runtime.context import PLATFORM_OUTPUT_RULES
from app.modules.runtime.graph import extract_artifact_tool_call
from app.modules.tool.builtin import build_descriptors
from app.modules.tool.builtin.create_artifact import create_artifact_tool
from app.modules.tool.builtin.files import write_file_tool
from app.modules.tool.service import ToolService

API = "/api/v1"


async def _execution_context(db: AsyncSession):
    user_row = await PermissionService(db).repo.get_user_by_username("admin")
    assert user_row is not None
    actor = await PermissionService(db).load_context(user_row.id)
    conversation = await ExecutionRepository(db).create_conversation(
        agent_id="agent-test", user_id=actor.user_id, title="artifacts"
    )
    execution = AgentExecution(
        id=new_id(),
        agent_id="agent-test",
        agent_version_id="v1",
        agent_version=1,
        user_id=actor.user_id,
        conversation_id=conversation.id,
        mode="agent",
        status="running",
        input_text="生成文件",
    )
    db.add(execution)
    await db.commit()
    await db.refresh(execution)
    return actor, conversation, execution


def _ctx(actor, execution, tool_call_id: str) -> ToolContext:
    return ToolContext(
        user=actor,
        tool_name="create_artifact",
        execution_id=execution.id,
        agent_id=execution.agent_id,
        tool_call_id=tool_call_id,
    )


def test_generation_errors_become_actionable() -> None:
    message = friendly_generation_error(
        "libtiff-20b7e810.so.6.3.0: cannot open shared object file"
    )
    assert "PDF 生成依赖库缺失" in message
    assert "pillow.libs" in message


def test_platform_rules_and_artifact_tool_are_builtin() -> None:
    assert "create_artifact" in PLATFORM_OUTPUT_RULES
    assert "mermaid" in PLATFORM_OUTPUT_RULES
    descriptor = next(
        item for item in build_descriptors() if item.name == "create_artifact"
    )
    assert descriptor.input_schema["properties"]["format"]["enum"] == [
        "md",
        "html",
        "docx",
        "pdf",
        "xlsx",
        "csv",
        "json",
    ]
    assert descriptor.input_schema["required"] == ["filename", "format"]
    assert descriptor.input_schema["anyOf"] == [
        {"required": ["content"]},
        {"required": ["source_path"]},
    ]


def test_structured_artifact_adapter_only_accepts_exact_blocks() -> None:
    allowed = {"create_artifact"}
    valid = (
        "```artifact\n"
        '{"filename":"报告.docx","format":"docx","content":{"title":"t","sections":[]}}'
        "\n```"
    )
    call = extract_artifact_tool_call(valid, 1, allowed)
    assert call is not None
    assert call.name == "create_artifact"
    assert call.arguments["filename"] == "报告.docx"

    assert extract_artifact_tool_call("请帮我生成报告", 1, allowed) is None
    assert (
        extract_artifact_tool_call(
            '```artifact\n{"filename":"x.docx","format":"exe","content":{}}\n```',
            1,
            allowed,
        )
        is None
    )
    assert (
        extract_artifact_tool_call(valid, 1, {"other_tool"}) is None
    )


def test_all_generators_produce_real_files() -> None:
    samples = {
        "md": {"text": "# 标题\n\n中文段落。"},
        "html": {"html": "<h1>标题</h1><p>中文</p>"},
        "docx": {
            "title": "项目分析报告",
            "sections": [
                {
                    "heading": "项目概况",
                    "body": "目前共有三个项目。",
                    "bullets": ["项目 A", "项目 B"],
                    "table": {"headers": ["名称", "状态"], "rows": [["A", "进行中"]]},
                }
            ],
        },
        "pdf": {
            "title": "项目分析报告",
            "sections": [{"heading": "项目概况", "body": "目前共有三个项目。"}],
        },
        "xlsx": {
            "sheets": [
                {
                    "name": "数据",
                    "columns": [{"header": "名称"}, {"header": "数量"}],
                    "rows": [
                        ["项目A", 3],
                        [{"value": "=SUM(B2:B2)", "type": "formula"}, ""],
                    ],
                }
            ]
        },
    }
    magic = {
        "md": b"#",
        "html": b"<",
        "docx": b"PK",
        "pdf": b"%PDF",
        "xlsx": b"PK",
    }
    generated_files = {}
    for format, content in samples.items():
        generated = generate_artifact(format, content)
        assert generated.data.startswith(magic[format]), format
        assert generated.mime_type
        generated_files[format] = generated.data

    import docx
    from openpyxl import load_workbook
    from pypdf import PdfReader

    document = docx.Document(BytesIO(generated_files["docx"]))
    assert any("项目分析报告" in paragraph.text for paragraph in document.paragraphs)
    workbook = load_workbook(BytesIO(generated_files["xlsx"]))
    assert workbook["数据"]["A2"].value == "项目A"
    assert workbook["数据"]["A3"].value == "=SUM(B2:B2)"
    pdf = PdfReader(BytesIO(generated_files["pdf"]))
    assert "项目分析报告" in (pdf.pages[0].extract_text() or "")
    assert generated_files["md"].decode("utf-8").startswith("# 标题")
    assert b"<h1>" in generated_files["html"]




def test_csv_and_json_generators_roundtrip() -> None:
    csv_artifact = generate_artifact(
        "csv",
        {"headers": ["名称", "数量"], "rows": [["项目A", 3], ["项目B", None]]},
    )
    assert csv_artifact.mime_type.startswith("text/csv")
    assert csv_artifact.data.decode("utf-8") == "名称,数量\n项目A,3\n项目B,\n"

    json_artifact = generate_artifact(
        "json",
        {"value": {"ok": True, "items": ["甲", 2]}},
    )
    assert json_artifact.mime_type.startswith("application/json")
    assert '"甲"' in json_artifact.data.decode("utf-8")



def test_chart_renders_to_png_and_into_documents() -> None:
    from app.modules.execution.generators.charts import render_chart_png

    chart = {
        "kind": "bar",
        "title": "销售额趋势",
        "labels": ["一月", "二月", "三月"],
        "values": [120, 180, 150],
    }
    png = render_chart_png(chart)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")

    content = {
        "title": "销售分析报告",
        "sections": [{"heading": "趋势", "chart": chart}],
    }
    assert generate_artifact("pdf", content).data.startswith(b"%PDF")
    assert generate_artifact("docx", content).data.startswith(b"PK")

async def test_artifact_manager_persists_and_emits_events(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    actor, conversation, execution = await _execution_context(db)
    manager = ArtifactManager()
    payload = await manager.create_from_tool(
        _ctx(actor, execution, "call-docx"),
        filename="项目分析报告.docx",
        format="docx",
        content={
            "title": "项目分析报告",
            "sections": [{"heading": "概况", "body": "三个项目。"}],
        },
    )
    assert payload["status"] == "ready"
    assert payload["filename"].endswith(".docx")
    assert payload["preview_url"].endswith("/preview")
    assert payload["download_url"].endswith("/download")

    row = await db.get(Artifact, payload["id"])
    assert row is not None
    assert row.conversation_id == conversation.id
    assert row.execution_id == execution.id
    assert row.checksum
    stored = Path(get_settings().storage_dir) / row.storage_key
    assert stored.is_file()
    assert stored.stat().st_size == row.size

    # Replaying the same tool call is idempotent.
    replay = await manager.create_from_tool(
        _ctx(actor, execution, "call-docx"),
        filename="other.docx",
        format="docx",
        content={"title": "其他", "sections": [{"heading": "x", "body": "y"}]},
    )
    assert replay["id"] == payload["id"]

    events = await client.get(
        f"{API}/executions/{execution.id}/events", headers=admin
    )
    assert events.status_code == 200, events.text
    types = [item["type"] for item in events.json()]
    assert "artifact_created" in types
    assert "artifact_completed" in types


async def test_artifact_preview_download_and_auth(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    actor, conversation, execution = await _execution_context(db)
    payload = await ArtifactManager().create_from_tool(
        _ctx(actor, execution, "call-html"),
        filename="report.html",
        format="html",
        content={"html": "<h1>报告</h1><script>alert(1)</script>"},
    )

    meta = await client.get(f"{API}/artifacts/{payload['id']}/meta", headers=admin)
    assert meta.status_code == 200
    assert meta.json()["status"] == "ready"

    preview = await client.get(
        f"{API}/artifacts/{payload['id']}/preview", headers=admin
    )
    assert preview.status_code == 200
    assert "default-src 'none'" in preview.headers["content-security-policy"]
    assert "sandbox" in preview.headers["content-security-policy"]

    download = await client.get(
        f"{API}/artifacts/{payload['id']}/download", headers=admin
    )
    assert download.status_code == 200
    assert download.content.startswith(b"<h1>")

    listing = await client.get(
        f"{API}/conversations/{conversation.id}/artifacts", headers=admin
    )
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == [payload["id"]]

    other = actor.model_copy(
        update={"user_id": "someone-else", "is_superuser": False, "username": "other"}
    )
    service = ArtifactService(db)
    with pytest.raises(PermissionDeniedError):
        await service.get_meta(other, payload["id"])


async def test_create_artifact_native_tool_roundtrip(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _actor, conversation, execution = await _execution_context(db)
    user_row = await PermissionService(db).repo.get_user_by_username("admin")
    assert user_row is not None
    actor = await PermissionService(db).load_context(user_row.id)
    result = await ToolService(db).execute(
        ToolInvocation(
            execution_id=execution.id,
            tool_call_id="tool-roundtrip-1",
            tool_name="create_artifact",
            arguments={
                "filename": "表格.xlsx",
                "format": "xlsx",
                "content": {
                    "sheets": [
                        {"name": "数据", "rows": [["名称", "数量"], ["A", 1]]}
                    ]
                },
            },
            user_id=actor.user_id,
            agent_id=execution.agent_id,
        ),
        actor,
    )
    assert result.ok, result.error
    assert result.output["status"] == "ready"
    rows = list(
        (
            await db.execute(
                select(Artifact).where(Artifact.conversation_id == conversation.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].format == "xlsx"


async def test_invalid_content_marks_artifact_failed(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    actor, _conversation, execution = await _execution_context(db)
    with pytest.raises(ToolError):
        await ArtifactManager().create_from_tool(
            _ctx(actor, execution, "call-bad"),
            filename="bad.pdf",
            format="pdf",
            content={"title": "缺少 sections"},
        )
    rows = list(
        (await db.execute(select(Artifact).where(Artifact.execution_id == execution.id)))
        .scalars()
        .all()
    )
    assert rows and rows[0].status == "failed"
    assert rows[0].error

    events = await client.get(
        f"{API}/executions/{execution.id}/events", headers=admin
    )
    assert events.status_code == 200, events.text
    failed_events = [
        event for event in events.json() if event["type"] == "artifact_failed"
    ]
    assert len(failed_events) == 1
    payload = failed_events[0]["payload"]
    assert payload["id"] == rows[0].id
    assert payload["status"] == rows[0].status
    assert payload["error"] == rows[0].error


async def test_upload_keeps_legacy_contract(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    response = await client.post(
        f"{API}/artifacts",
        headers=admin,
        files={"file": ("rows.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "ready"
    assert body["format"] == "csv"
    assert body["preview_url"].endswith("/preview")


def _png(width: int, height: int) -> str:
    import base64
    import struct
    import zlib

    def chunk(kind: bytes, payload: bytes) -> bytes:
        body = kind + payload
        return (
            struct.pack(">I", len(payload))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    raw = b"".join(b"\x00" + b"\x00\x00\x00" * width for _ in range(height))
    data = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    return base64.b64encode(data).decode()


def test_xlsx_text_cells_never_become_formulas() -> None:
    from openpyxl import load_workbook

    generated = generate_artifact(
        "xlsx",
        {
            "sheets": [
                {
                    "name": "数据",
                    "columns": [{"header": "=SUM(A1:A2)"}, {"header": "备注"}],
                    "rows": [
                        ["=SUM(A1:A2)", {"value": "=1+1", "type": "text"}],
                        [{"value": "=SUM(B2:B2)", "type": "formula"}, "完成"],
                    ],
                }
            ]
        },
    )
    sheet = load_workbook(BytesIO(generated.data))["数据"]
    assert sheet["A1"].value == "=SUM(A1:A2)"
    assert sheet["A1"].data_type == "s"
    assert sheet["A2"].value == "=SUM(A1:A2)"
    assert sheet["A2"].data_type == "s"
    assert sheet["B2"].value == "=1+1"
    assert sheet["B2"].data_type == "s"
    assert sheet["A3"].value == "=SUM(B2:B2)"
    assert sheet["A3"].data_type == "f"


def test_pdf_tall_image_and_long_table_rows_still_render() -> None:
    from pypdf import PdfReader

    generated = generate_artifact(
        "pdf",
        {
            "title": "长图与长表格",
            "sections": [
                {
                    "heading": "长图",
                    "image": {"data": _png(10, 4000), "width_inches": 5.5},
                },
                {
                    "heading": "长表格",
                    "table": {
                        "headers": ["内容", "说明"],
                        "rows": [["中" * 3000, "跨页"]],
                    },
                },
            ],
        },
    )
    reader = PdfReader(BytesIO(generated.data))
    assert len(reader.pages) >= 2


def test_docx_images_fit_the_text_area() -> None:
    import docx

    generated = generate_artifact(
        "docx",
        {
            "title": "图片边界",
            "sections": [
                {"image": {"data": _png(40, 10), "width_inches": 7.0}},
                {"image": {"data": _png(10, 4000), "width_inches": 7.0}},
            ],
        },
    )
    document = docx.Document(BytesIO(generated.data))
    page = document.sections[0]
    available_width = page.page_width - page.left_margin - page.right_margin
    available_height = page.page_height - page.top_margin - page.bottom_margin
    assert len(document.inline_shapes) == 2
    for shape in document.inline_shapes:
        assert shape.width <= available_width
        assert shape.height <= available_height


async def test_failed_artifact_retry_reuses_the_same_row(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    actor, _conversation, execution = await _execution_context(db)
    execution_id = execution.id
    manager = ArtifactManager()
    ctx = _ctx(actor, execution, "call-retry")
    with pytest.raises(ToolError):
        await manager.create_from_tool(
            ctx,
            filename="报告.pdf",
            format="pdf",
            content={"title": "缺少 sections"},
        )
    db.expire_all()
    first = list(
        (await db.execute(select(Artifact).where(Artifact.execution_id == execution_id)))
        .scalars()
        .all()
    )
    assert len(first) == 1
    assert first[0].status == "failed"
    artifact_id = first[0].id

    # A failed download must not expose content or masquerade as a missing file.
    download = await client.get(
        f"{API}/artifacts/{artifact_id}/download", headers=admin
    )
    assert download.status_code == 409

    payload = await manager.create_from_tool(
        ctx,
        filename="报告.pdf",
        format="pdf",
        content={"title": "报告", "sections": [{"body": "重试成功"}]},
    )
    assert payload["id"] == artifact_id
    assert payload["status"] == "ready"
    replay = await manager.create_from_tool(
        ctx,
        filename="报告.pdf",
        format="pdf",
        content={"title": "报告", "sections": [{"body": "重试成功"}]},
    )
    assert replay["id"] == payload["id"]
    db.expire_all()
    rows = list(
        (await db.execute(select(Artifact).where(Artifact.execution_id == execution_id)))
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].status == "ready"


async def test_cancelled_generation_cleans_up_and_marks_failed(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession, monkeypatch
) -> None:
    from app.modules.execution import artifact_manager as manager_module

    actor, _conversation, execution = await _execution_context(db)
    execution_id = execution.id

    def cancel_generation(*_args, **_kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(manager_module, "generate_artifact", cancel_generation)
    with pytest.raises(asyncio.CancelledError):
        await ArtifactManager().create_from_tool(
            _ctx(actor, execution, "call-cancel"),
            filename="取消.pdf",
            format="pdf",
            content={"title": "报告", "sections": [{"body": "生成中取消"}]},
        )
    db.expire_all()
    rows = list(
        (await db.execute(select(Artifact).where(Artifact.execution_id == execution_id)))
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].status == "failed"
    assert rows[0].error


async def test_stale_generation_is_failed_on_recovery(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    actor, conversation, execution = await _execution_context(db)
    artifact = Artifact(
        id=new_id(),
        owner_id=actor.user_id,
        filename="stale.pdf",
        content_type="application/pdf",
        size=0,
        storage_key="",
        conversation_id=conversation.id,
        format="pdf",
        status="generating",
        version=1,
        execution_id=execution.id,
        tenant_id="default",
    )
    db.add(artifact)
    await db.commit()
    artifact_id = artifact.id

    await ExecutionService(db).recover_stale_executions()
    db.expire_all()
    row = await db.get(Artifact, artifact_id)
    assert row is not None
    assert row.status == "failed"
    assert row.error


async def _wait_stream_subscribed(broker, execution_id: str, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while broker.subscriber_count(execution_id) == 0:
        if loop.time() > deadline:
            raise AssertionError("stream did not subscribe")
        await asyncio.sleep(0.01)


async def test_stream_replays_gap_when_broker_delivers_out_of_order(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    from app.modules.execution.router import stream_execution

    actor, _conversation, execution = await _execution_context(db)
    execution_id = execution.id
    service = ExecutionService(db)
    response = await stream_execution(execution_id, 0, None, actor, service)
    iterator = response.body_iterator
    pending = asyncio.create_task(anext(iterator))
    await _wait_stream_subscribed(service.broker, execution_id)
    await asyncio.sleep(0.2)

    async with get_session_factory()() as session:
        repo = ExecutionRepository(session)
        first = await repo.append_event(execution_id, "message_delta", {"content": "1"})
        second = await repo.append_event(execution_id, "message_delta", {"content": "2"})
        await session.commit()
        payloads = [
            serialize_event(
                first.seq, execution_id, first.type, first.payload, first.created_at
            ),
            serialize_event(
                second.seq, execution_id, second.type, second.payload, second.created_at
            ),
        ]

    # Concurrent emitters commit in order but may publish out of order.
    service.broker.publish(execution_id, payloads[1])
    service.broker.publish(execution_id, payloads[0])

    chunk1 = await asyncio.wait_for(pending, 2)
    chunk2 = await asyncio.wait_for(anext(iterator), 2)
    assert f"id: {payloads[0]['seq']}\n" in chunk1
    assert f"id: {payloads[1]['seq']}\n" in chunk2
    await iterator.aclose()


async def test_stream_recovers_terminal_event_missing_from_broker(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession, monkeypatch
) -> None:
    from app.modules.execution import router as execution_router
    from app.modules.execution.router import stream_execution

    monkeypatch.setattr(
        execution_router,
        "get_settings",
        lambda: SimpleNamespace(sse_keepalive_seconds=1),
    )
    actor, _conversation, execution = await _execution_context(db)
    execution_id = execution.id
    service = ExecutionService(db)
    response = await stream_execution(execution_id, 0, None, actor, service)
    iterator = response.body_iterator
    pending = asyncio.create_task(anext(iterator))
    await _wait_stream_subscribed(service.broker, execution_id)
    await asyncio.sleep(0.6)

    # Simulate a full broker queue: the terminal event is persisted but never
    # published to this subscriber.
    async with get_session_factory()() as session:
        repo = ExecutionRepository(session)
        row = await repo.get_execution(execution_id)
        assert row is not None
        row.status = "completed"
        await repo.append_event(execution_id, "execution_completed", {"status": "completed"})
        await session.commit()

    chunk = await asyncio.wait_for(pending, 3)
    while chunk.startswith(":"):
        chunk = await asyncio.wait_for(anext(iterator), 3)
    assert "event: execution_completed" in chunk
    with pytest.raises(StopAsyncIteration):
        await anext(iterator)
    await iterator.aclose()


async def test_stream_waits_for_terminal_event_after_status_commit(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession, monkeypatch
) -> None:
    from app.modules.execution import router as execution_router
    from app.modules.execution.router import stream_execution

    monkeypatch.setattr(
        execution_router,
        "get_settings",
        lambda: SimpleNamespace(sse_keepalive_seconds=5),
    )
    actor, _conversation, execution = await _execution_context(db)
    execution_id = execution.id
    async with get_session_factory()() as session:
        repo = ExecutionRepository(session)
        row = await repo.get_execution(execution_id)
        assert row is not None
        row.status = "completed"
        await session.commit()

    service = ExecutionService(db)
    response = await stream_execution(execution_id, 0, None, actor, service)
    iterator = response.body_iterator
    pending = asyncio.create_task(anext(iterator))
    await _wait_stream_subscribed(service.broker, execution_id)
    await asyncio.sleep(0.1)

    # The terminal event lands after the status commit, which is exactly the
    # window a reconnecting stream can hit.
    await ExecutionEventSink(get_session_factory(), execution_id).emit(
        "execution_completed", {"status": "completed"}
    )
    chunk = await asyncio.wait_for(pending, 2)
    assert "event: execution_completed" in chunk
    await iterator.aclose()


async def test_completion_links_every_artifact_to_the_assistant_message(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    from app.modules.runtime.service import RuntimeResult

    actor, conversation, execution = await _execution_context(db)
    conversation_id = conversation.id
    execution_id = execution.id
    manager = ArtifactManager()
    await manager.create_from_tool(
        _ctx(actor, execution, "link-one"),
        filename="一.md",
        format="md",
        content={"text": "# 一"},
    )
    await manager.create_from_tool(
        _ctx(actor, execution, "link-two"),
        filename="二.xlsx",
        format="xlsx",
        content={"sheets": [{"name": "数据", "rows": [["a"]]}]},
    )
    with pytest.raises(ToolError):
        await manager.create_from_tool(
            _ctx(actor, execution, "link-bad"),
            filename="坏.pdf",
            format="pdf",
            content={"title": "缺少 sections"},
        )

    service = ExecutionService(db)
    sink = ExecutionEventSink(get_session_factory(), execution_id)
    await service._apply_result(
        execution_id,
        RuntimeResult(status="completed", output_text="完成", usage={}),
        sink,
    )
    db.expire_all()
    messages = await ExecutionRepository(db).list_messages(conversation_id)
    assistant = [message for message in messages if message.role == "assistant"][-1]
    rows = list(
        (await db.execute(select(Artifact).where(Artifact.execution_id == execution_id)))
        .scalars()
        .all()
    )
    assert len(rows) == 3
    assert {row.status for row in rows} == {"ready", "failed"}
    assert all(row.message_id == assistant.id for row in rows)

    listed = await ArtifactService(db).list_for_conversation(actor, conversation_id)
    assert {item.id for item in listed} == {row.id for row in rows}
    assert all(item.message_id == assistant.id for item in listed)


async def test_conversation_artifact_list_is_scoped_and_infers_legacy_format(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    actor, conversation, _execution = await _execution_context(db)
    repo = ExecutionRepository(db)
    other = await repo.create_conversation(
        agent_id="agent-test", user_id=actor.user_id, title="other"
    )
    legacy = Artifact(
        id=new_id(),
        owner_id=actor.user_id,
        filename="旧报告.DOCX",
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size=0,
        storage_key="artifacts/legacy.docx",
        conversation_id=conversation.id,
        format="",
        status="ready",
        version=1,
    )
    db.add(legacy)
    await db.commit()

    listed = await ArtifactService(db).list_for_conversation(actor, conversation.id)
    assert [item.id for item in listed] == [legacy.id]
    assert listed[0].format == "docx"
    assert listed[0].message_id is None
    assert await ArtifactService(db).list_for_conversation(actor, other.id) == []

    other_user = actor.model_copy(
        update={
            "user_id": "not-the-owner",
            "username": "not-the-owner",
            "is_superuser": False,
        }
    )
    with pytest.raises(PermissionDeniedError):
        await ArtifactService(db).list_for_conversation(other_user, conversation.id)


def test_xlsx_rejects_external_data_formulas() -> None:
    from openpyxl import load_workbook

    for formula in (
        '=IMAGE("https://example.com/x.png")',
        '=INDIRECT("A1")',
    ):
        with pytest.raises(ValueError, match="disabled"):
            generate_artifact(
                "xlsx",
                {
                    "sheets": [
                        {
                            "name": "数据",
                            "rows": [[{"value": formula, "type": "formula"}]],
                        }
                    ]
                },
            )

    generated = generate_artifact(
        "xlsx",
        {
            "sheets": [
                {
                    "name": "数据",
                    "rows": [[{"value": "=SUM(A1:A2)", "type": "formula"}]],
                }
            ]
        },
    )
    sheet = load_workbook(BytesIO(generated.data))["数据"]
    assert sheet["A1"].value == "=SUM(A1:A2)"
    assert sheet["A1"].data_type == "f"


@pytest.mark.parametrize(
    ("filename", "content_type"),
    [
        ("旧报告.html", "text/html; charset=utf-8"),
        ("旧页面.htm", "text/html; charset=utf-8"),
        ("图表.svg", "image/svg+xml"),
    ],
)
async def test_preview_infers_legacy_format_and_sets_active_content_csp(
    client: AsyncClient,
    admin: dict[str, str],
    db: AsyncSession,
    filename: str,
    content_type: str,
) -> None:
    from app.infrastructure.storage.local import get_storage
    from app.modules.execution.router import (
        download_artifact,
        download_artifact_legacy,
        preview_artifact,
    )

    actor, _conversation, _execution = await _execution_context(db)
    artifact_id = new_id()
    storage_key = f"artifacts/{artifact_id}{Path(filename).suffix}"
    data = b"<h1>legacy</h1>"
    await get_storage().put(storage_key, data, content_type)
    artifact = Artifact(
        id=artifact_id,
        owner_id=actor.user_id,
        filename=filename,
        content_type=content_type,
        size=len(data),
        storage_key=storage_key,
        format="",
        status="ready",
        version=1,
    )
    db.add(artifact)
    await db.commit()
    service = ArtifactService(db)

    preview = await preview_artifact(artifact_id, actor, service)
    csp = preview.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "base-uri 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "sandbox" in csp
    assert preview.headers["cache-control"] == "private, no-store"

    for response in (
        await download_artifact(artifact_id, actor, service),
        await download_artifact_legacy(artifact_id, actor, service),
    ):
        assert response.headers["cache-control"] == "private, no-store"


async def test_create_artifact_can_read_source_path_from_workspace(
    client: AsyncClient,
    admin: dict[str, str],
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actor, _conversation, _execution = await _execution_context(db)
    source = tmp_path / "page.html"
    source.write_text("<!doctype html><title>ok</title>", encoding="utf-8")
    captured: dict[str, object] = {}

    async def fake_create(self, ctx, *, filename, format, content):  # noqa: ANN001
        captured.update(filename=filename, format=format, content=content)
        return {"id": "artifact-1", "status": "ready", "filename": filename}

    monkeypatch.setattr(ArtifactManager, "create_from_tool", fake_create)
    ctx = ToolContext(
        user=actor,
        tool_name="create_artifact",
        execution_id=_execution.id,
        workspace_path=str(tmp_path),
        workspace_writable=True,
    )
    result = await create_artifact_tool(
        {
            "filename": "page.html",
            "format": "html",
            "source_path": "page.html",
        },
        ctx,
    )
    assert result["status"] == "ready"
    assert captured["content"] == {"html": "<!doctype html><title>ok</title>"}

    with pytest.raises(ToolError):
        await create_artifact_tool(
            {
                "filename": "escape.html",
                "format": "html",
                "source_path": "../outside.html",
            },
            ctx,
        )


async def test_write_file_append_keeps_existing_content(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession, tmp_path: Path
) -> None:
    actor, _conversation, _execution = await _execution_context(db)
    ctx = ToolContext(
        user=actor,
        tool_name="platform_write_file",
        execution_id=_execution.id,
        workspace_path=str(tmp_path),
        workspace_writable=True,
    )
    first = await write_file_tool(
        {"path": "chunk.html", "content": "<html>", "append": False}, ctx
    )
    second = await write_file_tool(
        {"path": "chunk.html", "content": "<body>ok</body></html>", "append": True}, ctx
    )
    assert first["created"] is True
    assert second["appended"] is True
    assert (tmp_path / "chunk.html").read_text(encoding="utf-8") == (
        "<html><body>ok</body></html>"
    )
