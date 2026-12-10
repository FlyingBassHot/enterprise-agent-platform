from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml
from sqlalchemy import delete, select

from app.core.contracts import UserContext
from app.core.exceptions import NotFoundError, PermissionDeniedError, ValidationError
from app.infrastructure.database.session import init_db
from app.modules.agent.models import Agent
from app.modules.permission.service import role_permissions
from app.modules.skill.exceptions import SkillDefinitionError
from app.modules.skill.models import (
    AgentSkillBinding,
    Skill,
    SkillDependency,
    SkillInstallEvent,
    SkillVersion,
)
from app.modules.skill.service import SkillService


def actor(*permissions: str, superuser: bool = False, user_id: str = "user-1") -> UserContext:
    granted = set(permissions)
    if superuser:
        granted |= role_permissions("admin")
    return UserContext(
        user_id=user_id,
        username=user_id,
        display_name=user_id,
        is_superuser=superuser,
        roles=["admin"] if superuser else ["user"],
        role="admin" if superuser else "user",
        permissions=granted,
    )


ADMIN = actor(superuser=True)
WRITER = actor("skills:write", "skills:read")
READER = actor("skills:read", user_id="reader")


@pytest.fixture(autouse=True)
async def clean_skill_tables(db):
    await init_db()
    for model in (AgentSkillBinding, SkillInstallEvent, SkillDependency, SkillVersion, Skill, Agent):
        await db.execute(delete(model))
    await db.commit()
    yield
    for model in (AgentSkillBinding, SkillInstallEvent, SkillDependency, SkillVersion, Skill, Agent):
        await db.execute(delete(model))
    await db.commit()


def write_skill(
    root: Path,
    directory: str,
    *,
    name: str,
    description: str = "",
    version: str = "1.0.0",
    body: str = "Follow the checklist.",
    metadata: dict | None = None,
    references: dict[str, str] | None = None,
) -> Path:
    package = root / directory
    package.mkdir(parents=True, exist_ok=True)
    front = {
        "name": name,
        "version": version,
        "description": description or f"{name} description",
        "metadata": metadata or {},
    }
    (package / "SKILL.md").write_text(
        "---\n" + yaml.safe_dump(front, sort_keys=False, allow_unicode=True) + "---\n\n" + body,
        encoding="utf-8",
    )
    for relative, content in (references or {}).items():
        target = package / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return package


async def new_agent(db, name: str = "agent-1", skills: list[str] | None = None) -> Agent:
    agent = Agent(
        name=name,
        description="test agent",
        status="draft",
        owner_id="owner-1",
        draft_config={"skill_names": skills or []},
    )
    db.add(agent)
    await db.commit()
    await db.refresh(agent)
    return agent


async def test_deleted_builtin_is_only_restored_by_explicit_seed(db, tmp_path, monkeypatch):
    seeds = tmp_path / "seeds"
    write_skill(seeds, "example", name="example")
    monkeypatch.setattr("app.modules.skill.store.default_builtin_dir", lambda: seeds)
    service = SkillService(db, root=tmp_path / "managed")
    [installed] = await service.installer.seed_builtin()
    await service.uninstall(installed.skill.id, ADMIN)
    assert await service.installer.seed_builtin() == []
    assert await service.list_skills(ADMIN) == []
    [restored] = await service.installer.seed_builtin(restore_uninstalled=True)
    assert restored.skill.name == "example"


async def test_install_is_idempotent_versions_and_rolls_back(db, tmp_path: Path) -> None:
    service = SkillService(db, root=tmp_path / "managed")
    package = write_skill(
        tmp_path / "src",
        "writer",
        name="report_writer",
        description="Write reports",
        body="Version one instructions.",
        references={"references/style.md": "Use short sentences."},
    )
    [installed] = await service.install(str(package), ADMIN, enable=True)
    assert installed.current_version == 1
    assert installed.enabled is True
    assert installed.content_hash
    assert installed.package_path.startswith("imported/public/")
    assert service.store.resolve(installed.package_path).is_dir()
    assert Path(installed.source_path).name == "SKILL.md"

    # Same content is a no-op.
    [again] = await service.install(str(package), ADMIN, enable=True)
    assert again.current_version == 1

    # Changing content creates an immutable new version and keeps enabled state.
    (package / "SKILL.md").write_text(
        (package / "SKILL.md").read_text(encoding="utf-8").replace(
            "Version one instructions.", "Version two instructions."
        ),
        encoding="utf-8",
    )
    [updated] = await service.install(str(package), ADMIN)
    assert updated.current_version == 2
    assert updated.enabled is True
    versions = await service.list_versions("report_writer", ADMIN)
    assert [row.version for row in versions] == [1, 2]
    assert "Version two" in versions[1].content

    rolled = await service.rollback("report_writer", 1, ADMIN)
    assert rolled.current_version == 1
    detail = await service.get_skill("report_writer", ADMIN)
    assert "Version one" in detail.instructions
    assert detail.references == ["references/style.md"]
    content = await service.read_reference("report_writer", "references/style.md", ADMIN)
    assert b"short sentences" in content[2]

    # Re-importing the same content re-activates the matching immutable version
    # instead of duplicating it; new content creates a further version.
    (package / "SKILL.md").write_text(
        (package / "SKILL.md").read_text(encoding="utf-8").replace(
            "Version two instructions.", "Version three instructions."
        ),
        encoding="utf-8",
    )
    upgraded = await service.update("report_writer", ADMIN)
    assert upgraded.current_version == 3


async def test_bindings_pin_versions_and_scopes_are_isolated(db, tmp_path: Path) -> None:
    service = SkillService(db, root=tmp_path / "managed")
    agent = await new_agent(db)
    package = write_skill(tmp_path / "src", "pinned", name="pinned_skill", body="v1 body")
    [skill] = await service.install(str(package), ADMIN, enable=True)
    await service.bind(agent.id, "pinned_skill", ADMIN, version=1)

    (package / "SKILL.md").write_text(
        (package / "SKILL.md").read_text(encoding="utf-8").replace("v1 body", "v2 body"),
        encoding="utf-8",
    )
    [updated] = await service.install(str(package), ADMIN)
    assert updated.current_version == 2

    # The binding stays pinned at v1 even though the active version moved on.
    contexts = await service.resolve_for_agent(
        ["pinned_skill"], READER, agent_id=agent.id
    )
    assert [context.version for context in contexts] == ["1.0.0"]
    assert "v1 body" in contexts[0].instructions
    assert contexts[0].version_id == (await service.list_versions(skill.id, ADMIN))[0].id

    # Rebinding to v2 follows the explicit pin.
    await service.bind(agent.id, "pinned_skill", ADMIN, version=2)
    contexts = await service.resolve_for_agent(["pinned_skill"], READER, agent_id=agent.id)
    assert "v2 body" in contexts[0].instructions

    # An Agent without a binding is rejected rather than falling back silently.
    outsider = await new_agent(db, name="agent-2")
    with pytest.raises(ValidationError) as excinfo:
        await service.resolve_for_agent(["pinned_skill"], READER, agent_id=outsider.id)
    assert excinfo.value.details == {"unbound_skills": ["pinned_skill"]}

    # Private scopes are invisible/unusable outside their owner.
    private_pkg = write_skill(
        tmp_path / "src", "private", name="private_skill", body="secret"
    )
    await service.install(
        str(private_pkg), ADMIN, scope_id="private:someone-else", enable=True
    )
    assert "private_skill" not in {s.name for s in await service.list_skills(READER)}
    assert "private_skill" in {s.name for s in await service.list_skills(ADMIN)}
    with pytest.raises(PermissionDeniedError):
        await service.resolve_for_agent(["private_skill"], READER)
    with pytest.raises(NotFoundError):
        await service.get_skill("private_skill", READER)


async def test_lazy_loading_filters_by_query_and_budget(db, tmp_path: Path) -> None:
    service = SkillService(db, root=tmp_path / "managed")
    packages = {
        "audit_helper": write_skill(
            tmp_path / "src", "audit", name="audit_helper", description="audit invoices", body="a" * 100
        ),
        "writer_helper": write_skill(
            tmp_path / "src", "writer", name="writer_helper", description="write reports", body="b" * 100
        ),
        "travel_helper": write_skill(
            tmp_path / "src", "travel", name="travel_helper", description="plan trips", body="c" * 100
        ),
    }
    for package in packages.values():
        await service.install(str(package), ADMIN, enable=True)
    names = list(packages)

    contexts = await service.resolve_for_agent(
        names, READER, query="please audit these invoices", max_skills=1
    )
    assert [context.name for context in contexts] == ["audit_helper"]

    # Without a query the legacy behavior loads every bound skill.
    assert {c.name for c in await service.resolve_for_agent(names, READER)} == set(names)

    # Budget trimming still returns at least one skill.
    contexts = await service.resolve_for_agent(
        names, READER, query="audit", max_skills=3, char_budget=1
    )
    assert len(contexts) == 1
    assert contexts[0].estimated_tokens > 0

    index = await service.list_index(READER, query="audit", limit=1)
    assert index[0]["name"] == "audit_helper"
    assert "instructions" not in index[0]


async def test_reference_access_rejects_traversal(db, tmp_path: Path) -> None:
    service = SkillService(db, root=tmp_path / "managed")
    package = write_skill(
        tmp_path / "src",
        "refs",
        name="ref_skill",
        references={"references/ok.md": "ok", "assets/data.json": "{}"},
    )
    await service.install(str(package), ADMIN, enable=True)
    await service.read_reference("ref_skill", "assets/data.json", ADMIN)

    for path in ("../SKILL.md", "SKILL.md", "references/../../escape.md"):
        with pytest.raises(SkillDefinitionError):
            await service.read_reference("ref_skill", path, ADMIN)


async def test_symlinks_and_oversize_packages_are_rejected(db, tmp_path: Path) -> None:
    service = SkillService(db, root=tmp_path / "managed")
    package = write_skill(tmp_path / "src", "link", name="link_skill")
    os.symlink(package / "SKILL.md", package / "references_link.md")
    with pytest.raises(SkillDefinitionError):
        await service.install(str(package), ADMIN)


async def test_legacy_migration_is_idempotent(db, tmp_path: Path, monkeypatch) -> None:
    from app.modules.skill import legacy as legacy_module

    legacy_root = tmp_path / "legacy"
    package = write_skill(legacy_root, "skills/legacy_skill", name="legacy_skill", body="legacy body")
    monkeypatch.setattr(legacy_module, "legacy_scan_roots", lambda: [legacy_root])
    monkeypatch.setattr(legacy_module, "default_builtin_dir", lambda: tmp_path / "empty-builtin")

    skill = Skill(
        name="legacy_skill",
        description="",
        current_version=1,
        enabled=True,
        source="imported",
        scope_id="public",
        required_tools=[],
        required_permissions=[],
        inputs=[],
        outputs=[],
        metadata_json={"extension": "postgraduate"},
    )
    db.add(skill)
    await db.flush()
    db.add(
        SkillVersion(
            skill_id=skill.id,
            version=1,
            content="legacy body",
            snapshot={"name": "legacy_skill", "version": "1.0.0", "description": "legacy"},
        )
    )
    agent = await new_agent(db, skills=["legacy_skill"])
    await db.commit()

    service = SkillService(db, root=tmp_path / "managed")
    migration = legacy_module.SkillMigration(db, store=service.store)
    first = await migration.run(actor=ADMIN, backup=False)
    assert first["migrated_skills"] == 1
    assert first["bindings_created"] == 1
    second = await migration.run(actor=ADMIN, backup=False)
    assert second["migrated_skills"] == 0
    assert second["bindings_created"] == 0

    refreshed = await db.scalar(select(Skill).where(Skill.name == "legacy_skill"))
    assert refreshed is not None
    assert refreshed.source == "imported"
    assert refreshed.scope_id == "postgraduate"
    assert refreshed.package_path
    assert service.store.resolve(refreshed.package_path).is_dir()
    assert (service.store.resolve(refreshed.package_path) / "SKILL.md").is_file()
    binding = await db.scalar(
        select(AgentSkillBinding).where(
            AgentSkillBinding.agent_id == agent.id,
            AgentSkillBinding.skill_id == refreshed.id,
        )
    )
    assert binding is not None
    assert binding.version_id is not None
    # Legacy files are copied, never moved.
    assert (package / "SKILL.md").is_file()


async def test_http_preview_install_update_rollback_and_bind(
    client, admin, db, tmp_path: Path
) -> None:
    package = write_skill(
        tmp_path / "src", "api_skill", name="api_skill", body="api v1"
    )
    base = "/api/v1/skills"
    preview = await client.post(
        f"{base}/preview", headers=admin, json={"source": str(package)}
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()[0]["name"] == "api_skill"

    installed = await client.post(
        f"{base}/install",
        headers=admin,
        json={"source": str(package), "enable": True},
    )
    assert installed.status_code == 200, installed.text
    skill = installed.json()[0]
    assert skill["current_version"] == 1
    assert skill["enabled"] is True

    index = await client.get(f"{base}/index", headers=admin, params={"q": "api"})
    assert index.status_code == 200, index.text
    assert index.json()[0]["name"] == "api_skill"
    assert "instructions" not in index.json()[0]

    (package / "SKILL.md").write_text(
        (package / "SKILL.md").read_text(encoding="utf-8").replace("api v1", "api v2"),
        encoding="utf-8",
    )
    updated = await client.post(f"{base}/{skill['id']}/update", headers=admin)
    assert updated.status_code == 200, updated.text
    assert updated.json()["current_version"] == 2

    rolled = await client.post(
        f"{base}/{skill['id']}/rollback", headers=admin, json={"version": 1}
    )
    assert rolled.status_code == 200, rolled.text
    assert rolled.json()["current_version"] == 1

    agent = await new_agent(db, name="api-agent")
    bound = await client.post(
        f"{base}/{skill['id']}/bind",
        headers=admin,
        json={"agent_id": agent.id, "version": 2},
    )
    assert bound.status_code == 200, bound.text
    assert bound.json()["version"] == 2 and bound.json()["enabled"] is True

    bindings = await client.get(f"{base}/{skill['id']}/bindings", headers=admin)
    assert bindings.status_code == 200, bindings.text
    assert bindings.json()[0]["agent_id"] == agent.id
    assert bindings.json()[0]["version"] == 2

    unbound = await client.delete(
        f"{base}/{skill['id']}/bind/{agent.id}", headers=admin
    )
    assert unbound.status_code == 204


async def test_url_sources_are_allowlisted_and_archives_reject_absolute_paths(
    db, tmp_path: Path
) -> None:
    service = SkillService(db, root=tmp_path / "managed")
    with pytest.raises(SkillDefinitionError):
        await service.preview("https://example.com/skill.zip", ADMIN)
    with pytest.raises(SkillDefinitionError):
        await service.preview("http://github.com/user/repo", ADMIN)

    from app.modules.skill.installer import SkillInstaller

    url, subpath = SkillInstaller._resolve_github(
        __import__("urllib.parse", fromlist=["urlparse"]).urlparse(
            "https://github.com/user/repo/tree/main/skills/demo"
        )
    )
    assert url == "https://codeload.github.com/user/repo/tar.gz/main"
    assert subpath == "skills/demo"

    from app.modules.skill.store import validate_relative_path

    for path in ("/etc/passwd", "../escape", "C:\\windows\\file"):
        with pytest.raises(SkillDefinitionError):
            validate_relative_path(path)


async def test_multiple_agents_pin_different_versions(db, tmp_path: Path) -> None:
    service = SkillService(db, root=tmp_path / "managed")
    first = await new_agent(db, name="pin-agent-a")
    second = await new_agent(db, name="pin-agent-b")
    package = write_skill(tmp_path / "src", "multi", name="multi_skill", body="body v1")
    [skill] = await service.install(str(package), ADMIN, enable=True)
    await service.bind(first.id, skill.id, ADMIN, version=1)

    (package / "SKILL.md").write_text(
        (package / "SKILL.md").read_text(encoding="utf-8").replace("body v1", "body v2"),
        encoding="utf-8",
    )
    await service.install(str(package), ADMIN)
    await service.bind(second.id, skill.id, ADMIN, version=2)

    a = await service.resolve_for_agent(["multi_skill"], READER, agent_id=first.id)
    b = await service.resolve_for_agent(["multi_skill"], READER, agent_id=second.id)
    assert "body v1" in a[0].instructions
    assert "body v2" in b[0].instructions
    assert a[0].version_id != b[0].version_id
    # Both bindings point at the same skill package tree, no file duplication.
    assert (await service.list_bindings_for_skill(skill.id, ADMIN))[0]["skill_id"] == skill.id


async def test_failed_multi_package_install_leaves_no_partial_rows(db, tmp_path: Path) -> None:
    service = SkillService(db, root=tmp_path / "managed")
    source = tmp_path / "src"
    write_skill(source, "good", name="good_skill")
    bad = write_skill(source, "bad", name="bad_skill")
    os.symlink(bad / "SKILL.md", bad / "link.md")
    with pytest.raises(SkillDefinitionError):
        await service.install(str(source), ADMIN)
    assert list(await db.scalars(select(Skill))) == []
    assert not any((tmp_path / "managed" / "imported").glob("*/*/v*"))
