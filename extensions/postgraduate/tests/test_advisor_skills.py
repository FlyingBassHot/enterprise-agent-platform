"""Contract tests for the university advisor's user-profile Skill and manifest."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from app.modules.skill.loader import scan_skills
from jsonschema import Draft202012Validator

POSTGRAD_ROOT = Path(__file__).resolve().parents[1] / "agents"
ADVISOR_ROOT = POSTGRAD_ROOT / "university-advisor"
ADVISOR_AGENT = "postgrad-university-advisor"
PROFILE_SKILL = "user-profile"
REQUIRED_SECTIONS = (
    "触发条件",
    "输入 Schema",
    "允许调用的 MCP",
    "执行步骤",
    "失败与回退",
    "输出 Schema",
    "来源与禁止事项",
    "示例",
    "测试情景",
    "与后续 Skill 的交接",
)
TOOL_PATTERN = re.compile(r"mcp__[A-Za-z0-9-]+__[A-Za-z0-9_]+")
PLATFORM_TOOL_PATTERN = re.compile(r"platform_[a-z_]+")


def _advisor_skills() -> dict:
    return {
        definition.name: definition
        for definition in scan_skills(POSTGRAD_ROOT)
        if definition.metadata.get("agent") == ADVISOR_AGENT
    }


def _references() -> tuple[dict, dict]:
    root = ADVISOR_ROOT / "skills" / PROFILE_SKILL / "references"
    return (
        json.loads((root / "profile-schema.json").read_text(encoding="utf-8")),
        json.loads((root / "profile-example.json").read_text(encoding="utf-8")),
    )


def test_user_profile_loads_through_the_real_loader() -> None:
    skills = _advisor_skills()

    assert PROFILE_SKILL in skills
    definition = skills[PROFILE_SKILL]
    assert definition.version == "1.0.0"
    assert len(definition.description) >= 20
    assert definition.inputs
    assert definition.outputs
    assert definition.required_tools == []
    assert definition.required_permissions == []
    assert definition.metadata["extension"] == "postgraduate"
    assert definition.metadata["agent"] == ADVISOR_AGENT
    assert definition.metadata["phase"] == "P0"
    assert definition.metadata["order"] == 1
    assert definition.source_path.startswith(f"university-advisor/skills/{PROFILE_SKILL}/")


def test_user_profile_has_complete_sections_and_no_tool_calls() -> None:
    definition = _advisor_skills()[PROFILE_SKILL]
    body = definition.instructions

    for section in REQUIRED_SECTIONS:
        assert f"## {section}" in body, f"missing section {section}"

    assert not TOOL_PATTERN.findall(body)
    assert not PLATFORM_TOOL_PATTERN.findall(body)
    assert "不调用" in body
    assert "不写文件" in body
    assert "禁止编造" in body


def test_profile_example_matches_schema_for_every_status() -> None:
    schema, example = _references()
    validator = Draft202012Validator(schema)
    Draft202012Validator.check_schema(schema)
    assert not list(validator.iter_errors(example))

    partial = copy.deepcopy(example)
    partial["profile_status"] = "partial"
    partial["preferences"]["budget"]["amount"] = None
    partial["preferences"]["budget"]["period"] = "unknown"
    partial["missing_fields"] = [
        {
            "field": "preferences.budget",
            "impact": "changes_recommendation",
            "question": "你的预算是按年还是按整个读研阶段计算？",
        }
    ]
    assert not list(validator.iter_errors(partial))

    needs_input = copy.deepcopy(partial)
    needs_input["profile_status"] = "needs_input"
    needs_input["target"]["exam_year"] = None
    needs_input["target"]["major_name"] = None
    needs_input["target"]["degree_type"] = "unknown"
    needs_input["target"]["study_mode"] = "unknown"
    needs_input["missing_fields"] = [
        {
            "field": "target.exam_year",
            "impact": "blocks_next_step",
            "question": "你参加的是哪一年的考研？",
        }
    ]
    assert not list(validator.iter_errors(needs_input))

    conflict = copy.deepcopy(example)
    conflict["profile_status"] = "conflict"
    conflict["conflicts"] = [
        {
            "field": "target.degree_type",
            "values": ["professional", "academic"],
            "question": "你之前说只考专硕，后来说学硕也行；最终按哪一类准备？",
        }
    ]
    assert not list(validator.iter_errors(conflict))


def test_advisor_manifest_only_binds_user_profile() -> None:
    manifest = json.loads((ADVISOR_ROOT / "agent.json").read_text(encoding="utf-8"))

    assert manifest["name"] == ADVISOR_AGENT
    assert manifest["servers"] == []
    assert manifest["builtin_tools"] == []
    assert manifest["skills"] == [PROFILE_SKILL]


def test_advisor_prompt_keeps_the_current_scope_honest() -> None:
    prompt = (ADVISOR_ROOT / "system.md").read_text(encoding="utf-8")

    assert PROFILE_SKILL in prompt
    assert "candidate_profile" in prompt
    assert "不联网" in prompt
    assert "不提供院校推荐" in prompt
    assert "不写工作区" in prompt
    assert "保证录取" in prompt
    assert not TOOL_PATTERN.findall(prompt)
    assert not PLATFORM_TOOL_PATTERN.findall(prompt)
