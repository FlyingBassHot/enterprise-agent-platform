from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_permission
from app.core.contracts import UserContext
from app.core.exceptions import ValidationError
from app.infrastructure.database.session import get_db
from app.modules.skill.import_service import SkillImportService, job_payload
from app.modules.skill.schemas import (
    SkillBindingOut,
    SkillBindRequest,
    SkillDetailOut,
    SkillDisplayNameRequest,
    SkillEnabledRequest,
    SkillIndexOut,
    SkillInstallRequest,
    SkillJobOut,
    SkillOut,
    SkillPreviewOut,
    SkillPreviewRequest,
    SkillRollbackRequest,
    SkillSourceOut,
    SkillSourceRequest,
    SkillVersionOut,
)
from app.modules.skill.service import SkillService
from app.modules.skill.sources import parse_source_payload

router = APIRouter(prefix="/skills", tags=["skills"])


@router.get("", response_model=list[SkillOut])
async def list_skills(
    user: UserContext = Depends(require_permission("skills:read")),
    db: AsyncSession = Depends(get_db),
):
    return await SkillService(db).list_skills(user)


@router.get("/index", response_model=list[SkillIndexOut])
async def index_skills(
    agent_id: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1, le=50),
    user: UserContext = Depends(require_permission("skills:read")),
    db: AsyncSession = Depends(get_db),
):
    """L1 metadata index; never returns full instructions."""

    return await SkillService(db).list_index(user, agent_id=agent_id, query=q, limit=limit)


@router.post("/resolve", response_model=SkillSourceOut)
async def resolve_source(
    payload: SkillSourceRequest,
    _: UserContext = Depends(require_permission("skills:write")),
):
    spec = parse_source_payload(payload.model_dump(exclude_none=True))
    return spec.to_dict()


@router.post("/scan", response_model=SkillJobOut)
async def scan_source(
    payload: SkillSourceRequest,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    spec = parse_source_payload(payload.model_dump(exclude_none=True))
    if spec.source_type != "github":
        raise ValidationError("Scan supports public GitHub sources; upload a ZIP for local files")
    job = await SkillImportService(db).create_github_job(spec, user)
    return job_payload(job)


@router.post("/upload", response_model=SkillJobOut)
async def upload_zip(
    file: UploadFile = File(...),
    selected_skills: str = Form(""),
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    filename = (file.filename or "skill.zip").replace("\\", "/").split("/")[-1]
    if not filename.lower().endswith(".zip"):
        raise ValidationError("Only .zip uploads are supported")
    limit = 50 * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise ValidationError("ZIP upload exceeds 50 MB")
    selected = [item.strip() for item in selected_skills.split(",") if item.strip()]
    job = await SkillImportService(db).create_zip_job(
        data, filename, user, selected_skills=selected
    )
    return job_payload(job)


@router.get("/jobs/{job_id}", response_model=SkillJobOut)
async def get_import_job(
    job_id: str,
    user: UserContext = Depends(require_permission("skills:read")),
    db: AsyncSession = Depends(get_db),
):
    job = await SkillImportService(db).get_job(job_id, user)
    return job_payload(job)


@router.post("/jobs/{job_id}/cancel", response_model=SkillJobOut)
async def cancel_import_job(
    job_id: str,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    job = await SkillImportService(db).cancel_job(job_id, user)
    return job_payload(job)


@router.post("/jobs/{job_id}/install")
async def install_import_job(
    job_id: str,
    payload: SkillInstallRequest,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    return await SkillImportService(db).install(job_id, payload.candidate_ids, user)


@router.post("/sync", response_model=list[SkillOut])
async def sync_skills(
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    return await SkillService(db).sync(user)


@router.post("/preview", response_model=list[SkillPreviewOut])
async def preview_skill(
    payload: SkillPreviewRequest,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    return await SkillService(db).preview(
        payload.source, user, select=payload.select, scope_id=payload.scope_id
    )


@router.post("/install")
async def install_skill(
    payload: SkillInstallRequest,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    if payload.job_id:
        return await SkillImportService(db).install(
            payload.job_id, payload.candidate_ids, user
        )
    if not payload.source:
        raise ValidationError("Provide either job_id or source")
    return await SkillService(db).install(
        payload.source,
        user,
        scope_id=payload.scope_id,
        enable=payload.enable,
        bind_agents=payload.bind_agents,
        select=payload.select,
    )


@router.get("/{skill_id}", response_model=SkillDetailOut)
async def get_skill(
    skill_id: str,
    user: UserContext = Depends(require_permission("skills:read")),
    db: AsyncSession = Depends(get_db),
):
    return await SkillService(db).get_skill(skill_id, user)


@router.post("/{skill_id}/enable", response_model=SkillOut)
async def enable_skill(
    skill_id: str,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    return await SkillService(db).set_enabled(skill_id, True, user)


@router.post("/{skill_id}/disable", response_model=SkillOut)
async def disable_skill(
    skill_id: str,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    return await SkillService(db).set_enabled(skill_id, False, user)


@router.put("/{skill_id}/enabled", response_model=SkillOut)
async def put_skill_enabled(
    skill_id: str,
    payload: SkillEnabledRequest,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    return await SkillService(db).set_enabled(skill_id, payload.enabled, user)


@router.put("/{skill_id}/display-name", response_model=SkillOut)
async def put_skill_display_name(
    skill_id: str,
    payload: SkillDisplayNameRequest,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    return await SkillService(db).set_display_name(skill_id, payload.display_name, user)


@router.delete("/{skill_id}", status_code=204)
async def delete_skill(
    skill_id: str,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    await SkillService(db).uninstall(skill_id, user)


@router.get("/{skill_id}/versions", response_model=list[SkillVersionOut])
async def list_skill_versions(
    skill_id: str,
    user: UserContext = Depends(require_permission("skills:read")),
    db: AsyncSession = Depends(get_db),
):
    return await SkillService(db).list_versions(skill_id, user)


@router.post("/{skill_id}/update", response_model=SkillOut)
async def update_skill(
    skill_id: str,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    return await SkillService(db).update(skill_id, user)


@router.post("/{skill_id}/rollback", response_model=SkillOut)
async def rollback_skill(
    skill_id: str,
    payload: SkillRollbackRequest,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    return await SkillService(db).rollback(skill_id, payload.version, user)


@router.get("/{skill_id}/bindings", response_model=list[SkillBindingOut])
async def list_skill_bindings(
    skill_id: str,
    agent_id: str | None = Query(default=None),
    user: UserContext = Depends(require_permission("skills:read")),
    db: AsyncSession = Depends(get_db),
):
    service = SkillService(db)
    if agent_id:
        return await service.list_bindings(agent_id, user)
    skill = await service.get_skill(skill_id, user)
    return await service.list_bindings_for_skill(skill.id, user)


@router.post("/{skill_id}/bind", response_model=SkillBindingOut)
async def bind_skill(
    skill_id: str,
    payload: SkillBindRequest,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    binding = await SkillService(db).bind(
        payload.agent_id,
        skill_id,
        user,
        version=payload.version,
        enabled=payload.enabled,
    )
    return await _binding_out(db, binding)


@router.delete("/{skill_id}/bind/{agent_id}", status_code=204)
async def unbind_skill(
    skill_id: str,
    agent_id: str,
    user: UserContext = Depends(require_permission("skills:write")),
    db: AsyncSession = Depends(get_db),
):
    await SkillService(db).unbind(agent_id, skill_id, user)


@router.get("/{skill_id}/versions/{version}/references/{path:path}", response_class=PlainTextResponse)
async def read_skill_reference(
    skill_id: str,
    version: int,
    path: str,
    user: UserContext = Depends(require_permission("skills:read")),
    db: AsyncSession = Depends(get_db),
):
    _skill, _version, content = await SkillService(db).read_reference(
        skill_id, path, user, version_number=version
    )
    try:
        return PlainTextResponse(content.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise ValidationError("Skill resource is not valid UTF-8 text") from exc


async def _binding_out(db: AsyncSession, binding) -> SkillBindingOut:  # noqa: ANN001
    data = await SkillService(db).binding_out(binding)
    return SkillBindingOut.model_validate(data)
