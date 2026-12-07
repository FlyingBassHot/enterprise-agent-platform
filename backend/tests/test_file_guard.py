from __future__ import annotations

from pathlib import Path

from app.modules.runtime.file_guard import check_write, record_success


def test_write_guard_requires_a_fresh_read(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "notes.txt"
    target.write_text("one", encoding="utf-8")

    _, reason = check_write(
        workspace_path=str(root),
        tool_name="platform_write_file",
        arguments={"path": "notes.txt", "content": "two"},
        versions={},
    )
    assert reason is not None

    versions = record_success(
        workspace_path=str(root),
        tool_name="platform_read_file",
        arguments={"path": "notes.txt"},
        versions={},
    )
    _, reason = check_write(
        workspace_path=str(root),
        tool_name="platform_write_file",
        arguments={"path": "notes.txt", "content": "two"},
        versions=versions,
    )
    assert reason is None

    target.write_text("changed externally", encoding="utf-8")
    _, reason = check_write(
        workspace_path=str(root),
        tool_name="platform_write_file",
        arguments={"path": "notes.txt", "content": "two"},
        versions=versions,
    )
    assert reason is not None


def test_truncated_read_does_not_authorize_a_write(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "big.txt"
    target.write_text("0123456789", encoding="utf-8")

    versions = record_success(
        workspace_path=str(root),
        tool_name="platform_read_file",
        arguments={"path": "big.txt"},
        versions={},
        truncated=True,
    )
    assert versions == {}
    _, reason = check_write(
        workspace_path=str(root),
        tool_name="platform_write_file",
        arguments={"path": "big.txt", "content": "replace"},
        versions=versions,
    )
    assert reason is not None


def test_new_file_can_be_created_without_a_read(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    _, reason = check_write(
        workspace_path=str(root),
        tool_name="platform_write_file",
        arguments={"path": "new.txt", "content": "hello"},
        versions={},
    )
    assert reason is None
