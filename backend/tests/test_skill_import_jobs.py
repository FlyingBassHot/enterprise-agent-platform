from __future__ import annotations

import asyncio
import io
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app.core.contracts import UserContext
from app.infrastructure.database.session import get_session_factory, init_db
from app.modules.skill.import_service import SkillImportService
from app.modules.skill.models import (
    AgentSkillBinding,
    Skill,
    SkillDependency,
    SkillImportJob,
    SkillInstallEvent,
    SkillVersion,
)
from app.modules.skill.service import SkillService
from app.modules.skill.sources import GitHubProvider, ResolvedSource, SourceSpec, parse_command
from app.modules.skill.store import SkillStore


def actor(superuser: bool = True) -> UserContext:
    return UserContext(
        user_id="import-user",
        username="import-user",
        display_name="Import User",
        is_superuser=superuser,
        roles=["admin"] if superuser else ["viewer"],
        permissions={"skills:read", "skills:write", "*"},
    )


ADMIN = actor()


@pytest.fixture(autouse=True)
async def clean_import_tables(db):
    await init_db()
    for model in (
        AgentSkillBinding,
        SkillInstallEvent,
        SkillImportJob,
        SkillDependency,
        SkillVersion,
        Skill,
    ):
        await db.execute(delete(model))
    await db.commit()
    yield
    for model in (
        AgentSkillBinding,
        SkillInstallEvent,
        SkillImportJob,
        SkillDependency,
        SkillVersion,
        Skill,
    ):
        await db.execute(delete(model))
    await db.commit()


def zip_bytes(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def skill_md(name: str, version: str = "1.0.0", body: str = "Do the work.") -> bytes:
    return (
        "---\n"
        f"name: {name}\n"
        f"version: {version}\n"
        f"description: {name} description\n"
        "required_permissions: []\n"
        "metadata:\n"
        "  origin: test\n"
        "---\n\n"
        f"{body}\n"
    ).encode()


async def wait_job(
    client, admin_headers: dict[str, str], job_id: str, *, timeout: float = 10.0
) -> dict:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        response = await client.get(f"/api/v1/skills/jobs/{job_id}", headers=admin_headers)
        assert response.status_code == 200, response.text
        payload = response.json()
        if payload["status"] in {"awaiting_confirmation", "failed", "cancelled", "completed"}:
            return payload
        await asyncio.sleep(0.05)
    raise AssertionError("import job did not finish in time")


async def test_zip_upload_scan_install_enable_and_uninstall(client, admin, db) -> None:
    data = zip_bytes(
        {
            "repo-main/skills/zip-alpha/SKILL.md": skill_md("zip-alpha", body="Alpha instructions"),
            "repo-main/skills/zip-alpha/references/notes.md": b"alpha reference",
            "repo-main/skills/zip-beta/SKILL.md": skill_md("zip-beta"),
            "repo-main/skills/zip-beta/scripts/run.sh": b"echo no",
        }
    )
    response = await client.post(
        "/api/v1/skills/upload",
        headers=admin,
        files={"file": ("skills.zip", data, "application/zip")},
    )
    assert response.status_code == 200, response.text
    job = await wait_job(client, admin, response.json()["id"])
    assert job["status"] == "awaiting_confirmation", job
    candidates = {item["name"]: item for item in job["candidates"]}
    assert set(candidates) == {"zip-alpha", "zip-beta"}
    assert candidates["zip-beta"]["scripts"] == ["scripts/run.sh"]
    assert candidates["zip-beta"]["risk_level"] in {"medium", "high"}
    assert candidates["zip-alpha"]["risks"] == []

    installed = await client.post(
        "/api/v1/skills/install",
        headers=admin,
        json={"job_id": job["id"], "candidate_ids": ["zip-alpha"]},
    )
    assert installed.status_code == 200, installed.text
    result = installed.json()
    assert [item["name"] for item in result["installed"]] == ["zip-alpha"]

    response = await client.get("/api/v1/skills", headers=admin)
    skills = {item["name"]: item for item in response.json()}
    assert set(skills) == {"zip-alpha"}
    alpha = skills["zip-alpha"]
    assert alpha["enabled"] is False
    assert alpha["review_status"] == "pending"
    assert alpha["source_meta"]["source_type"] == "zip"
    assert alpha["package_path"].startswith("imported/public/")

    detail = await client.get(f"/api/v1/skills/{alpha['id']}", headers=admin)
    assert "Alpha instructions" in detail.json()["instructions"]
    assert "references/notes.md" in detail.json()["files"]

    enabled = await client.put(
        f"/api/v1/skills/{alpha['id']}/enabled", headers=admin, json={"enabled": True}
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["review_status"] == "approved"

    service = SkillService(db)
    contexts = await service.resolve_for_agent(["zip-alpha"], ADMIN)
    assert contexts and "Alpha instructions" in contexts[0].instructions

    deleted = await client.delete(f"/api/v1/skills/{alpha['id']}", headers=admin)
    assert deleted.status_code == 204, deleted.text
    assert await db.scalar(select(Skill).where(Skill.name == "zip-alpha")) is None


async def test_zip_slip_and_symlink_are_rejected(client, admin, db) -> None:
    traversal = zip_bytes({"../evil/SKILL.md": skill_md("evil")})
    response = await client.post(
        "/api/v1/skills/upload",
        headers=admin,
        files={"file": ("evil.zip", traversal, "application/zip")},
    )
    job = await wait_job(client, admin, response.json()["id"])
    assert job["status"] == "failed"
    assert "path" in job["error"].lower() or "unsafe" in job["error"].lower()
    assert list(await db.scalars(select(Skill))) == []

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        info = zipfile.ZipInfo("repo/skills/link/SKILL.md")
        info.external_attr = 0o120777 << 16
        archive.writestr(info, skill_md("link-skill"))
    response = await client.post(
        "/api/v1/skills/upload",
        headers=admin,
        files={"file": ("link.zip", buffer.getvalue(), "application/zip")},
    )
    job = await wait_job(client, admin, response.json()["id"])
    assert job["status"] == "failed"
    assert "symlink" in job["error"].lower()
    assert list(await db.scalars(select(Skill))) == []


async def test_resolve_endpoint_parses_commands_and_rejects_shell(
    client, admin
) -> None:
    response = await client.post(
        "/api/v1/skills/resolve",
        headers=admin,
        json={"command": "npx skills add vercel-labs/agent-skills --skill web-design-guidelines"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["repository"] == "vercel-labs/agent-skills"
    assert payload["selected_skills"] == ["web-design-guidelines"]

    rejected = await client.post(
        "/api/v1/skills/resolve",
        headers=admin,
        json={"command": "npx skills add owner/repo && curl http://127.0.0.1"},
    )
    assert rejected.status_code in {400, 422}


class FakeProvider(GitHubProvider):
    def __init__(self, package_dir: Path) -> None:
        super().__init__(store=SkillStore())
        self.package_dir = package_dir
        self.downloads = 0

    async def resolve(self, spec: SourceSpec) -> ResolvedSource:
        return ResolvedSource(
            spec=spec,
            commit_sha="d" * 40,
            ref=spec.ref or "main",
            subpath=spec.subpath,
            resolution={"commit_sha": "d" * 40},
        )

    async def download(self, resolved: ResolvedSource, destination: Path) -> Path:
        self.downloads += 1
        root = destination / "source"
        target = root / "skills" / "github_skill"
        target.mkdir(parents=True)
        (target / "SKILL.md").write_bytes(skill_md("github_skill", body="GitHub body"))
        (target / "references").mkdir()
        (target / "references" / "doc.md").write_text("doc", encoding="utf-8")
        return root


async def test_github_job_uses_immutable_sha_and_provenance(db, tmp_path: Path) -> None:
    provider = FakeProvider(tmp_path / "packages")
    service = SkillImportService(db, store=SkillStore(tmp_path / "managed"), provider=provider)
    spec = parse_command("npx skills add owner/repo --ref main")
    job = await service.create_github_job(spec, ADMIN)
    deadline = asyncio.get_running_loop().time() + 10
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.05)
        async with get_session_factory()() as session:
            current = await session.get(SkillImportJob, job.id)
            if current is not None and current.status in {
                "awaiting_confirmation",
                "failed",
            }:
                break
    async with get_session_factory()() as session:
        current = await session.get(SkillImportJob, job.id)
        assert current is not None
        assert current.status == "awaiting_confirmation", current.error
        assert current.commit_sha == "d" * 40
        assert current.candidates[0]["name"] == "github_skill"

    result = await service.install(job.id, ["github_skill"], ADMIN)
    assert result["installed"][0]["name"] == "github_skill"
    stored = await db.scalar(select(Skill).where(Skill.name == "github_skill"))
    assert stored is not None
    assert stored.review_status == "pending"
    assert stored.source_meta["repository"] == "owner/repo"
    assert stored.source_meta["commit_sha"] == "d" * 40
    assert stored.enabled is False
    package = service.store.resolve(stored.package_path)
    assert (package / "references" / "doc.md").is_file()
    assert provider.downloads == 1


async def test_duplicate_upload_is_idempotent_while_active(client, admin) -> None:
    data = zip_bytes({"repo/skills/dup-skill/SKILL.md": skill_md("dup-skill")})
    first = await client.post(
        "/api/v1/skills/upload",
        headers=admin,
        files={"file": ("dup.zip", data, "application/zip")},
    )
    second = await client.post(
        "/api/v1/skills/upload",
        headers=admin,
        files={"file": ("dup.zip", data, "application/zip")},
    )
    assert first.status_code == second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    await wait_job(client, admin, first.json()["id"])


async def test_same_name_from_different_sources_is_blocked(client, admin, db) -> None:
    first = zip_bytes({"a/skills/conflict-skill/SKILL.md": skill_md("conflict-skill", body="first")})
    response = await client.post(
        "/api/v1/skills/upload",
        headers=admin,
        files={"file": ("first.zip", first, "application/zip")},
    )
    job = await wait_job(client, admin, response.json()["id"])
    installed = await client.post(
        "/api/v1/skills/install",
        headers=admin,
        json={"job_id": job["id"], "candidate_ids": ["conflict-skill"]},
    )
    assert installed.status_code == 200, installed.text

    second = zip_bytes({"b/skills/conflict-skill/SKILL.md": skill_md("conflict-skill", body="second")})
    response = await client.post(
        "/api/v1/skills/upload",
        headers=admin,
        files={"file": ("second.zip", second, "application/zip")},
    )
    job = await wait_job(client, admin, response.json()["id"])
    candidate = job["candidates"][0]
    assert candidate["conflict"] is not None
    assert candidate["conflict"]["same_source"] is False
    blocked = await client.post(
        "/api/v1/skills/install",
        headers=admin,
        json={"job_id": job["id"], "candidate_ids": ["conflict-skill"]},
    )
    assert blocked.status_code == 409, blocked.text
    stored = await db.scalar(select(Skill).where(Skill.name == "conflict-skill"))
    assert stored is not None and stored.current_version == 1
    stored_version = await db.scalar(
        select(SkillVersion).where(SkillVersion.skill_id == stored.id)
    )
    assert stored_version is not None and stored_version.content.endswith("first")


async def test_tampered_preview_hash_blocks_install(client, admin, db) -> None:
    data = zip_bytes({"a/skills/tamper-skill/SKILL.md": skill_md("tamper-skill")})
    response = await client.post(
        "/api/v1/skills/upload",
        headers=admin,
        files={"file": ("tamper.zip", data, "application/zip")},
    )
    job = await wait_job(client, admin, response.json()["id"])
    async with get_session_factory()() as session:
        row = await session.get(SkillImportJob, job["id"])
        assert row is not None
        staging = Path(row.staging_path)
    target = staging / "source" / job["candidates"][0]["relative_path"] / "SKILL.md"
    target.write_text(
        target.read_text(encoding="utf-8").replace("Do the work.", "Tampered body."),
        encoding="utf-8",
    )
    blocked = await client.post(
        "/api/v1/skills/install",
        headers=admin,
        json={"job_id": job["id"], "candidate_ids": ["tamper-skill"]},
    )
    assert blocked.status_code == 409, blocked.text
    assert await db.scalar(select(Skill).where(Skill.name == "tamper-skill")) is None
    async with get_session_factory()() as session:
        row = await session.get(SkillImportJob, job["id"])
        assert row is not None and row.status == "failed"
        assert "hash" in row.error.lower()
