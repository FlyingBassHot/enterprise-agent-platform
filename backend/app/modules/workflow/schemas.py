from __future__ import annotations

import re
from collections import deque
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

NodeType = Literal[
    "start",
    "llm",
    "agent",
    "tool",
    "knowledge",
    "deep_research",
    "condition",
    "approval",
    "end",
]

_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")
_OUTPUT_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


class RetryPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=1, ge=1, le=5)
    backoff_seconds: float = Field(default=0.0, ge=0.0, le=30.0)


class WorkflowNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    type: NodeType
    name: str = Field(default="", max_length=120)
    config: dict[str, Any] = Field(default_factory=dict)
    next: str | None = None
    on_true: str | None = None
    on_false: str | None = None
    retry: RetryPolicy | None = None

    @field_validator("id")
    @classmethod
    def _valid_id(cls, value: str) -> str:
        if not _ID_RE.match(value):
            raise ValueError(
                "节点 id 必须以字母或下划线开头，且只能包含字母、数字、'_' 或 '-'"
            )
        return value


class WorkflowDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(default=1, ge=1)
    start_node: str | None = None
    nodes: list[WorkflowNode] = Field(min_length=2, max_length=100)
    output: str = ""

    @field_validator("nodes")
    @classmethod
    def _unique_nodes(cls, value: list[WorkflowNode]) -> list[WorkflowNode]:
        ids = [node.id for node in value]
        if len(ids) != len(set(ids)):
            raise ValueError("节点 id 重复")
        return value


class WorkflowValidationResult(BaseModel):
    valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class WorkflowSnapshot(BaseModel):
    workflow_id: str
    workflow_name: str
    owner_id: str
    version_id: str
    version: int
    definition: WorkflowDefinition


class WorkflowCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str = ""
    definition: WorkflowDefinition


class WorkflowUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = None
    definition: WorkflowDefinition | None = None


class WorkflowOut(BaseModel):
    id: str
    name: str
    description: str
    status: str
    owner_id: str
    current_version: int | None = None
    current_version_id: str | None = None
    definition: WorkflowDefinition
    published_at: str | None = None
    created_at: str
    updated_at: str


class WorkflowVersionOut(BaseModel):
    id: str
    workflow_id: str
    version: int
    definition: dict[str, Any]
    status: str
    created_by: str | None = None
    published_at: str | None = None
    created_at: str


class WorkflowExecuteRequest(BaseModel):
    input: str = ""
    variables: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


def _output_key(config: dict[str, Any], default: str) -> str | None:
    value = config.get("output_key", default)
    if value is None:
        return None
    if not isinstance(value, str) or not _OUTPUT_KEY_RE.match(value):
        return None
    return value


def validate_definition(definition: WorkflowDefinition) -> WorkflowValidationResult:
    errors: list[str] = []
    warnings: list[str] = []
    nodes = {node.id: node for node in definition.nodes}

    starts = [node for node in definition.nodes if node.type == "start"]
    ends = [node for node in definition.nodes if node.type == "end"]
    if len(starts) != 1:
        errors.append("工作流必须且只能包含一个开始节点")
    if len(ends) < 1:
        errors.append("工作流必须包含至少一个结束节点")
    if len(ends) > 20:
        errors.append("工作流最多只能包含 20 个结束节点")
    if starts:
        if definition.start_node and definition.start_node != starts[0].id:
            errors.append("start_node 必须指向唯一的开始节点")
        start = starts[0]
        if start.next is None:
            errors.append("开始节点需要配置 next")
    elif definition.start_node and definition.start_node not in nodes:
        errors.append(f"start_node 引用了不存在的节点 {definition.start_node}")

    for node in definition.nodes:
        if node.type == "end":
            if node.next or node.on_true or node.on_false:
                errors.append(f"结束节点 {node.id} 不能有后续跳转")
            continue
        if node.type == "condition":
            if not node.on_true or not node.on_false:
                errors.append(f"条件节点 {node.id} 需要配置 on_true 和 on_false")
            for target in (node.on_true, node.on_false):
                if target and target not in nodes:
                    errors.append(f"条件节点 {node.id} 引用了不存在的节点 {target}")
            if node.next:
                warnings.append(f"条件节点 {node.id} 会忽略 next")
        else:
            if not node.next:
                errors.append(f"节点 {node.id} 需要配置 next")
            elif node.next not in nodes:
                errors.append(f"节点 {node.id} 引用了不存在的节点 {node.next}")
            if node.on_true or node.on_false:
                warnings.append(f"节点 {node.id} 会忽略 on_true/on_false")

        config = node.config
        if node.type == "llm":
            if not isinstance(config.get("prompt"), str) or not config["prompt"].strip():
                errors.append(f"llm 节点 {node.id} 需要非空的提示词")
            if _output_key(config, "llm_output") is None:
                errors.append(f"llm 节点 {node.id} 的 output_key 无效")
        elif node.type == "agent":
            if not isinstance(config.get("agent_id"), str) or not config["agent_id"].strip():
                errors.append(f"agent 节点 {node.id} 需要配置 agent_id")
            if _output_key(config, "agent_output") is None:
                errors.append(f"agent 节点 {node.id} 的 output_key 无效")
        elif node.type == "tool":
            if not isinstance(config.get("tool_name"), str) or not config["tool_name"].strip():
                errors.append(f"工具节点 {node.id} 需要配置 tool_name")
            if not isinstance(config.get("arguments", {}), dict):
                errors.append(f"工具节点 {node.id} 的 arguments 必须是对象")
            if _output_key(config, "tool_output") is None:
                errors.append(f"工具节点 {node.id} 的 output_key 无效")
        elif node.type == "knowledge":
            # Retrieval is switched on by the execution user's personal
            # library; legacy ``knowledge_base_ids`` only remain accepted for
            # old snapshots and are ignored by the runtime.
            bases = config.get("knowledge_base_ids")
            if bases is not None and not isinstance(bases, list):
                errors.append(
                    f"知识检索节点 {node.id} 的 knowledge_base_ids 必须是列表"
                )
            if not isinstance(config.get("query"), str) or not config["query"].strip():
                errors.append(f"知识检索节点 {node.id} 需要配置查询")
            if _output_key(config, "knowledge") is None:
                errors.append(f"知识检索节点 {node.id} 的 output_key 无效")
        elif node.type == "deep_research":
            question = config.get("question")
            if question is not None and (
                not isinstance(question, str) or not question.strip()
            ):
                errors.append(
                    f"深度研究节点 {node.id} 的 question 必须是非空字符串"
                )
            if _output_key(config, "research_report") is None:
                errors.append(f"深度研究节点 {node.id} 的 output_key 无效")
            for key, minimum, maximum in (
                ("max_queries", 2, 4),
                ("max_rounds", 1, 3),
                ("followup_queries", 1, 2),
                ("results_per_query", 1, 10),
                ("max_sources", 1, 8),
                ("max_source_chars", 500, 20000),
            ):
                if key not in config:
                    continue
                value = config[key]
                if (
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or not minimum <= value <= maximum
                ):
                    errors.append(
                        f"深度研究节点 {node.id} 的 {key} 必须是 "
                        f"[{minimum}, {maximum}] 范围内的整数"
                    )
        elif node.type == "condition":
            if not isinstance(config.get("expression"), str) or not config["expression"].strip():
                errors.append(f"条件节点 {node.id} 需要配置表达式")
        elif node.type == "approval":
            on_reject = config.get("on_reject", "fail")
            if on_reject not in {"fail", "continue"}:
                errors.append(f"审批节点 {node.id} 的 on_reject 必须是 'fail' 或 'continue'")
        elif node.type == "start":
            if config:
                warnings.append(f"开始节点 {node.id} 的 config 会被忽略")

    if errors:
        return WorkflowValidationResult(valid=False, errors=errors, warnings=warnings)

    # Reachability from start.
    if starts:
        reachable: set[str] = set()
        queue: deque[str] = deque([starts[0].id])
        while queue:
            current = queue.popleft()
            if current in reachable:
                continue
            reachable.add(current)
            node = nodes[current]
            targets = (
                [node.on_true, node.on_false]
                if node.type == "condition"
                else [node.next]
            )
            for target in targets:
                if target and target not in reachable:
                    queue.append(target)
        unreachable = sorted(set(nodes) - reachable)
        if unreachable:
            errors.append("无法从开始节点到达的节点：" + "、".join(unreachable))

    # Directed cycle detection.
    color: dict[str, int] = {}

    def visit(node_id: str) -> str | None:
        color[node_id] = 1
        node = nodes[node_id]
        targets = (
            [node.on_true, node.on_false]
            if node.type == "condition"
            else [node.next]
        )
        for target in targets:
            if not target:
                continue
            if color.get(target) == 1:
                return target
            if color.get(target, 0) == 0:
                cycle = visit(target)
                if cycle:
                    return cycle
        color[node_id] = 2
        return None

    if starts:
        cycle = visit(starts[0].id)
        if cycle:
            errors.append(f"工作流存在环，涉及节点 {cycle}")

    return WorkflowValidationResult(valid=not errors, errors=errors, warnings=warnings)


__all__ = [
    "NodeType",
    "RetryPolicy",
    "WorkflowCreate",
    "WorkflowDefinition",
    "WorkflowExecuteRequest",
    "WorkflowNode",
    "WorkflowOut",
    "WorkflowSnapshot",
    "WorkflowUpdate",
    "WorkflowValidationResult",
    "WorkflowVersionOut",
    "validate_definition",
]
