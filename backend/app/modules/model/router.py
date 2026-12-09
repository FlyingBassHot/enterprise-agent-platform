from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_permission, require_superuser
from app.core.contracts import UserContext
from app.infrastructure.database.session import get_db
from app.modules.model.rag_roles import RagRoleService
from app.modules.model.schemas import (
    AvailableModelOut,
    CatalogEntryOut,
    ModelCatalogLookupOut,
    ModelConfigCreate,
    ModelConfigOut,
    ModelConfigUpdate,
    ModelHealthOut,
    ModelRoleOut,
    ModelRoleProbeOut,
    ModelRoleUpdate,
    ProviderCreate,
    ProviderOut,
    ProviderProbeIn,
    ProviderProbeOut,
    ProviderUpdate,
)
from app.modules.model.service import ModelService

router = APIRouter(tags=["models"])


@router.get("/model-providers", response_model=list[ProviderOut])
async def list_providers(
    _: UserContext = Depends(require_permission("models:read")),
    db: AsyncSession = Depends(get_db),
):
    return await ModelService(db).list_providers()


@router.post("/model-providers", response_model=ProviderOut, status_code=201)
async def create_provider(
    payload: ProviderCreate,
    _: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    return await ModelService(db).create_provider(payload)


@router.post("/model-providers/probe", response_model=ProviderProbeOut)
async def probe_provider(
    payload: ProviderProbeIn,
    _: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    """Test a provider connection and list the models it serves."""

    return await ModelService(db).probe_provider(payload)


@router.patch("/model-providers/{provider_id}", response_model=ProviderOut)
async def update_provider(
    provider_id: str,
    payload: ProviderUpdate,
    _: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    return await ModelService(db).update_provider(provider_id, payload)


@router.delete("/model-providers/{provider_id}", status_code=204)
async def delete_provider(
    provider_id: str,
    _: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    await ModelService(db).delete_provider(provider_id)


@router.get("/model-catalog", response_model=list[CatalogEntryOut])
async def list_model_catalog(
    _: UserContext = Depends(require_permission("models:read")),
    db: AsyncSession = Depends(get_db),
):
    return await ModelService(db).list_catalog()


@router.get("/model-catalog/lookup", response_model=ModelCatalogLookupOut)
async def lookup_model_catalog(
    model_name: str,
    provider_id: str | None = None,
    _: UserContext = Depends(require_permission("models:read")),
    db: AsyncSession = Depends(get_db),
):
    return await ModelService(db).lookup_catalog(model_name, provider_id)


@router.get("/model-configs", response_model=list[ModelConfigOut])
async def list_configs(
    _: UserContext = Depends(require_permission("models:read")),
    db: AsyncSession = Depends(get_db),
):
    return await ModelService(db).list_configs()


@router.post("/model-configs", response_model=ModelConfigOut, status_code=201)
async def create_config(
    payload: ModelConfigCreate,
    _: UserContext = Depends(require_permission("models:write")),
    db: AsyncSession = Depends(get_db),
):
    return await ModelService(db).create_config(payload)


@router.get("/model-configs/available", response_model=list[AvailableModelOut])
async def list_available_configs(
    _: UserContext = Depends(require_permission("executions:read")),
    db: AsyncSession = Depends(get_db),
):
    """User-safe model options for the per-execution model selector."""

    return await ModelService(db).list_available_configs()


@router.get("/model-configs/{config_id}", response_model=ModelConfigOut)
async def get_config(
    config_id: str,
    _: UserContext = Depends(require_permission("models:read")),
    db: AsyncSession = Depends(get_db),
):
    return await ModelService(db).get_config(config_id)


@router.patch("/model-configs/{config_id}", response_model=ModelConfigOut)
async def update_config(
    config_id: str,
    payload: ModelConfigUpdate,
    _: UserContext = Depends(require_permission("models:write")),
    db: AsyncSession = Depends(get_db),
):
    return await ModelService(db).update_config(config_id, payload)


@router.delete("/model-configs/{config_id}", status_code=204)
async def delete_config(
    config_id: str,
    _: UserContext = Depends(require_permission("models:write")),
    db: AsyncSession = Depends(get_db),
):
    await ModelService(db).delete_config(config_id)


@router.post("/model-configs/{config_id}/health", response_model=ModelHealthOut)
async def health_check(
    config_id: str,
    _: UserContext = Depends(require_permission("models:read")),
    db: AsyncSession = Depends(get_db),
):
    return await ModelService(db).health(config_id)


# --------------------------------------------------------------- RAG model roles


@router.get("/model-roles", response_model=list[ModelRoleOut])
async def list_model_roles(
    _: UserContext = Depends(require_permission("models:read")),
    db: AsyncSession = Depends(get_db),
):
    roles = await RagRoleService(db).list_roles()
    return [role.as_dict() for role in roles]


@router.put("/model-roles/{role}", response_model=ModelRoleOut)
async def set_model_role(
    role: str,
    payload: ModelRoleUpdate,
    actor: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    resolved = await RagRoleService(db).set_role(
        role,
        config_id=payload.config_id,
        enabled=payload.enabled,
        embedding_dimensions=payload.embedding_dimensions,
        max_input_tokens=payload.max_input_tokens,
        batch_size=payload.batch_size,
        actor_id=actor.user_id,
    )
    return resolved.as_dict()


@router.delete("/model-roles/{role}", status_code=204)
async def reset_model_role(
    role: str,
    _: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    await RagRoleService(db).reset(role)


@router.post("/model-roles/{role}/probe", response_model=ModelRoleProbeOut)
async def probe_model_role(
    role: str,
    timeout: float = 10.0,
    _: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    return await RagRoleService(db).probe(role, timeout=timeout)
