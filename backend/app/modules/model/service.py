from __future__ import annotations

import time
from collections.abc import AsyncIterator, Sequence

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import (
    ChatMessage,
    ChatResult,
    ModelConfigResolver,
    ModelGateway,
    ModelStreamEvent,
    ToolSpec,
)
from app.core.exceptions import ConflictError, ModelError, NotFoundError, ValidationError
from app.core.output_limit import OUTPUT_TOKEN_FALLBACK
from app.core.security import decrypt_secret, encrypt_secret
from app.infrastructure.model_gateway.base import BaseModelProvider
from app.infrastructure.model_gateway.mock import MockModelProvider
from app.infrastructure.model_gateway.openai_compatible import OpenAICompatibleProvider
from app.modules.model.catalog import CATALOG, CatalogEntry, find_catalog_entry
from app.modules.model.models import ModelConfig, ModelProvider
from app.modules.model.repository import ModelRepository
from app.modules.model.schemas import (
    AvailableModelOut,
    CatalogEntryOut,
    ModelCapabilities,
    ModelCatalogLookupOut,
    ModelConfigCreate,
    ModelConfigOut,
    ModelConfigUpdate,
    ModelHealthOut,
    ModelParams,
    ModelProbeOut,
    ProviderCreate,
    ProviderModelOut,
    ProviderOut,
    ProviderProbeIn,
    ProviderProbeOut,
    ProviderUpdate,
)

# Both hosted APIs and local servers expose the OpenAI wire protocol.
OPENAI_STYLE_TYPES = frozenset({"openai_compatible", "local"})

PROVIDERS: dict[str, type[BaseModelProvider]] = {
    "mock": MockModelProvider,
    "openai_compatible": OpenAICompatibleProvider,
    "local": OpenAICompatibleProvider,
}


def _validate_model_budget(params: dict, capabilities: dict) -> None:
    """Reject an output reservation that leaves no room for input."""

    context_window = int(capabilities.get("context_window") or 32768)
    max_tokens = int(params.get("max_tokens") or 8192)
    reserve_tokens = int(capabilities.get("reserve_tokens") or 0)
    if max_tokens >= context_window:
        raise ValidationError(
            "max_tokens 必须小于 context_window "
            f"（{max_tokens} >= {context_window}）"
        )
    if max_tokens + reserve_tokens >= context_window:
        raise ValidationError(
            "max_tokens 与 reserve_tokens 之和必须小于 context_window "
            f"（{max_tokens} + {reserve_tokens} >= {context_window}）"
        )


def _catalog_out(entry: CatalogEntry) -> CatalogEntryOut:
    return CatalogEntryOut(
        id=entry.id,
        label=entry.label,
        source="catalog",
        context_window=entry.context_window,
        max_tokens=entry.max_tokens,
        reserve_tokens=entry.reserve_tokens,
        supports_tools=entry.supports_tools,
        supports_streaming=entry.supports_streaming,
        supports_json=entry.supports_json,
        supports_reasoning=entry.supports_reasoning,
        supports_vision=entry.supports_vision,
        reasoning_field=entry.reasoning_field,
        thinking_format=entry.thinking_format,
    )


def _explicit_fields(model: BaseModel) -> set[str]:
    """Fields the caller actually sent, including explicit default values."""

    return set(model.model_fields_set)


def _merge_entry(
    params: dict,
    capabilities: dict,
    entry: CatalogEntry,
    explicit_capabilities: set[str],
    explicit_params: set[str],
    probe_context: int | None = None,
) -> None:
    for key, value in entry.capabilities().items():
        if key not in explicit_capabilities:
            capabilities[key] = value
    if "max_tokens" not in explicit_params:
        params["max_tokens"] = entry.max_tokens
    if probe_context and "context_window" not in explicit_capabilities:
        capabilities["context_window"] = probe_context
    _fit_auto_budget(params, capabilities, explicit_capabilities, explicit_params)


def _fit_auto_budget(
    params: dict,
    capabilities: dict,
    explicit_capabilities: set[str],
    explicit_params: set[str],
) -> None:
    """Keep auto-filled values valid when a probe reports a small window."""

    context_window = int(capabilities.get("context_window") or 32768)
    reserve = int(capabilities.get("reserve_tokens") or 0)
    if "reserve_tokens" not in explicit_capabilities and reserve >= context_window:
        capabilities["reserve_tokens"] = max(0, context_window // 4)
        reserve = int(capabilities["reserve_tokens"])
    max_tokens = int(params.get("max_tokens") or 8192)
    ceiling = max(1, context_window - reserve - 1)
    if "max_tokens" not in explicit_params and max_tokens > ceiling:
        params["max_tokens"] = ceiling


def _mask_extra(value):
    if isinstance(value, dict):
        return {
            key: "***"
            if any(part in key.lower() for part in ("token", "key", "secret", "password"))
            else _mask_extra(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_mask_extra(item) for item in value]
    return value


class ModelService(ModelGateway):
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = ModelRepository(db)

    # ------------------------------------------------------------------ resolve

    async def resolve(self, model_config_id: str | None) -> ModelConfigResolver:
        if model_config_id:
            config = await self.repo.get_config(model_config_id)
            if config is None:
                raise NotFoundError(f"模型配置 {model_config_id} 不存在")
            provider = await self.repo.get_provider(config.provider_id)
            if provider is None:
                raise NotFoundError("模型服务商不存在")
        else:
            config = await self.repo.get_default_config() or await self.repo.get_first_enabled()
            if config is None:
                return ModelConfigResolver(
                    provider_type="mock",
                    provider_name="builtin-mock",
                    model="mock-agent",
                    temperature=0.2,
                    max_tokens=8192,
                )
            provider = await self.repo.get_provider(config.provider_id)
            if provider is None:
                raise NotFoundError("模型服务商不存在")
        if not config.enabled:
            raise ModelError(f"模型配置 {config.name} 已停用")
        if not provider.enabled:
            raise ModelError(f"模型服务商 {provider.name} 已停用")
        params = config.params or {}
        extra = {**(provider.extra or {}), **(config.extra or {})}
        capabilities = config.capabilities or {}
        context_window_value = capabilities.get("context_window")
        if context_window_value is None:
            context_window_value = extra.get("context_window")
        context_window = int(context_window_value if context_window_value is not None else 32768)
        capability_output = capabilities.get("max_output_tokens")
        auto_output_limit = bool(capabilities.get("auto_output_limit", True))
        if auto_output_limit:
            # OpenCode-style: the context-fitting policy owns the request
            # budget; the legacy max_tokens value is only used when automatic
            # fitting is explicitly disabled.
            requested_output = (
                int(capability_output)
                if capability_output
                else OUTPUT_TOKEN_FALLBACK
            )
            max_tokens = min(
                requested_output,
                max(1, context_window - 1024),
            )
        else:
            max_tokens = int(params.get("max_tokens", 8192))
            if capability_output:
                max_tokens = min(max_tokens, int(capability_output))
        reserve_value = capabilities.get("reserve_tokens")
        if reserve_value is None:
            reserve_value = extra.get("reserve_tokens", 16384)
        return ModelConfigResolver(
            config_id=config.id,
            provider_type=provider.provider_type,
            provider_name=provider.name,
            model=config.model_name,
            base_url=provider.base_url,
            temperature=float(params.get("temperature", 0.2)),
            max_tokens=max_tokens,
            context_window=context_window,
            reserve_tokens=int(reserve_value),
            top_p=float(params.get("top_p", 1.0)),
            supports_tools=bool(capabilities.get("supports_tools", True)),
            supports_streaming=bool(capabilities.get("supports_streaming", True)),
            supports_vision=bool(capabilities.get("supports_vision", False)),
            vision_formats=list(
                capabilities.get("vision_formats")
                or ("png", "jpeg", "webp", "gif")
            ),
            supports_reasoning=bool(capabilities.get("supports_reasoning", False)),
            reasoning_efforts=list(capabilities.get("reasoning_efforts") or []),
            reasoning_field=str(
                capabilities.get("reasoning_field") or "reasoning_content"
            ),
            thinking_format=str(capabilities.get("thinking_format") or "none"),
            thinking_budget_field=str(
                capabilities.get("thinking_budget_field") or ""
            ),
            extra=extra,
        )

    async def _provider_instance(self, model_config_id: str | None) -> BaseModelProvider:
        resolved = await self.resolve(model_config_id)
        provider_cls = PROVIDERS.get(resolved.provider_type)
        if provider_cls is None:
            raise ModelError(f"不支持的服务商类型：{resolved.provider_type}")
        api_key = ""
        if resolved.config_id:
            config = await self.repo.get_config(resolved.config_id)
            if config is not None:
                provider_row = await self.repo.get_provider(config.provider_id)
                if provider_row is not None:
                    api_key = decrypt_secret(provider_row.api_key_encrypted)
        return provider_cls(resolved, api_key)

    # ------------------------------------------------------------------- gateway

    async def chat(
        self,
        *,
        model_config_id: str | None,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        thinking_budget_tokens: int | None = None,
        execution_id: str | None = None,
    ) -> ChatResult:
        provider = await self._provider_instance(model_config_id)
        return await provider.chat(
            messages,
            tools,
            temperature=temperature,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
            thinking_budget_tokens=thinking_budget_tokens,
        )

    async def stream_chat(
        self,
        *,
        model_config_id: str | None,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        thinking_budget_tokens: int | None = None,
        execution_id: str | None = None,
    ) -> AsyncIterator[ModelStreamEvent]:
        provider = await self._provider_instance(model_config_id)
        async for event in provider.stream_chat(
            messages,
            tools,
            temperature=temperature,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
            thinking_budget_tokens=thinking_budget_tokens,
        ):
            yield event

    async def health(self, model_config_id: str) -> ModelHealthOut:
        started = time.perf_counter()
        try:
            provider = await self._provider_instance(model_config_id)
            ok, message = await provider.health()
        except (ModelError, NotFoundError) as exc:
            ok, message = False, str(exc)
        return ModelHealthOut(
            ok=ok,
            message=message,
            latency_ms=round((time.perf_counter() - started) * 1000),
        )

    async def supports_tools(self, model_config_id: str | None) -> bool:
        if not model_config_id:
            return True
        config = await self.repo.get_config(model_config_id)
        if config is None:
            raise NotFoundError(f"模型配置 {model_config_id} 不存在")
        return bool((config.capabilities or {}).get("supports_tools", True))

    # ---------------------------------------------------------------- providers

    async def _provider_out(self, provider: ModelProvider) -> ProviderOut:
        return ProviderOut(
            id=provider.id,
            name=provider.name,
            provider_type=provider.provider_type,
            base_url=provider.base_url,
            enabled=provider.enabled,
            description=provider.description,
            has_api_key=bool(provider.api_key_encrypted),
            masked_api_key="********" if provider.api_key_encrypted else "",
            extra=_mask_extra(provider.extra or {}),
            created_at=provider.created_at,
        )

    async def list_providers(self) -> list[ProviderOut]:
        return [await self._provider_out(item) for item in await self.repo.list_providers()]

    async def create_provider(self, payload: ProviderCreate) -> ProviderOut:
        if await self.repo.get_provider_by_name(payload.name):
            raise ConflictError("服务商名称已存在")
        provider = ModelProvider(
            name=payload.name,
            provider_type=payload.provider_type,
            base_url=payload.base_url,
            api_key_encrypted=encrypt_secret(payload.api_key or ""),
            enabled=payload.enabled,
            description=payload.description,
            extra=payload.extra,
        )
        self.db.add(provider)
        await self.db.commit()
        await self.db.refresh(provider)
        return await self._provider_out(provider)

    async def update_provider(self, provider_id: str, payload: ProviderUpdate) -> ProviderOut:
        provider = await self.repo.get_provider(provider_id)
        if provider is None:
            raise NotFoundError("服务商不存在")
        if payload.name and payload.name != provider.name:
            if await self.repo.get_provider_by_name(payload.name):
                raise ConflictError("服务商名称已存在")
            provider.name = payload.name
        if payload.base_url is not None:
            new_base_url = payload.base_url.rstrip("/") if payload.base_url else None
            if new_base_url != provider.base_url and payload.api_key is None:
                # Never send a stored credential to a newly configured host.
                provider.api_key_encrypted = ""
            provider.base_url = new_base_url
            if provider.provider_type != "mock" and not (provider.base_url or "").strip():
                raise ValidationError(
                    "openai_compatible 和 local 类型服务商必须填写 base_url"
                )
        if payload.api_key is not None:
            provider.api_key_encrypted = encrypt_secret(payload.api_key)
        if payload.enabled is not None:
            provider.enabled = payload.enabled
        if payload.description is not None:
            provider.description = payload.description
        if payload.extra is not None:
            provider.extra = payload.extra
        await self.db.commit()
        return await self._provider_out(provider)

    async def delete_provider(self, provider_id: str) -> None:
        provider = await self.repo.get_provider(provider_id)
        if provider is None:
            raise NotFoundError("服务商不存在")
        configs = [c for c in await self.repo.list_configs() if c.provider_id == provider_id]
        if configs:
            raise ConflictError("该服务商已被模型配置引用")
        await self.db.delete(provider)
        await self.db.commit()

    # ------------------------------------------------------------------ configs

    async def _config_out(self, config: ModelConfig) -> ModelConfigOut:
        provider = await self.repo.get_provider(config.provider_id)
        entry = find_catalog_entry(config.model_name)
        return ModelConfigOut(
            id=config.id,
            name=config.name,
            display_name=config.display_name or config.name,
            provider_id=config.provider_id,
            provider_name=provider.name if provider else "unknown",
            provider_type=provider.provider_type if provider else "unknown",
            model_name=config.model_name,
            params=ModelParams(**(config.params or {})),
            capabilities=ModelCapabilities(**(config.capabilities or {})),
            roles=list(config.roles or ["chat"]),
            enabled=config.enabled,
            is_default=config.is_default,
            description=config.description,
            extra=_mask_extra(config.extra or {}),
            catalog=_catalog_out(entry) if entry else None,
            created_at=config.created_at,
        )

    async def list_configs(self) -> list[ModelConfigOut]:
        return [await self._config_out(item) for item in await self.repo.list_configs()]

    async def list_available_configs(self) -> list[AvailableModelOut]:
        """Models a normal user may pick for an execution.

        Disabled configs/providers and models without tool calling are omitted:
        the execution endpoint rejects those overrides, so listing them would
        only produce an unusable option. Provider credentials never leave the
        service layer.
        """

        providers = {item.id: item for item in await self.repo.list_providers()}
        result: list[AvailableModelOut] = []
        for config in await self.repo.list_configs():
            provider = providers.get(config.provider_id)
            if not config.enabled or provider is None or not provider.enabled:
                continue
            # User-execution overrides are chat; configs only declared for
            # embedding/reranking/memory must not appear in that selector.
            if "chat" not in (config.roles or ["chat"]):
                continue
            capabilities = config.capabilities or {}
            if not bool(capabilities.get("supports_tools", True)):
                continue
            result.append(
                AvailableModelOut(
                    id=config.id,
                    name=config.name,
                    display_name=config.display_name or config.name,
                    provider_type=provider.provider_type,
                    provider_name=provider.name,
                    model_name=config.model_name,
                    is_default=config.is_default,
                    description=config.description,
                )
            )
        result.sort(key=lambda item: (not item.is_default, item.display_name.lower()))
        return result

    async def get_config(self, config_id: str) -> ModelConfigOut:
        config = await self.repo.get_config(config_id)
        if config is None:
            raise NotFoundError("模型配置不存在")
        return await self._config_out(config)

    async def list_catalog(self) -> list[CatalogEntryOut]:
        return [_catalog_out(entry) for entry in CATALOG]

    async def lookup_catalog(
        self, model_name: str, provider_id: str | None = None
    ) -> ModelCatalogLookupOut:
        entry = find_catalog_entry(model_name)
        probe: ModelProbeOut | None = None
        if provider_id:
            provider = await self.repo.get_provider(provider_id)
            if provider is None:
                raise NotFoundError("模型服务商不存在")
            probe = await self._probe_provider(provider, model_name)
        return ModelCatalogLookupOut(
            model_name=model_name,
            entry=_catalog_out(entry) if entry else None,
            probe=probe,
        )

    async def _probe_provider(
        self, provider: ModelProvider, model_name: str
    ) -> ModelProbeOut | None:
        """Best-effort vLLM metadata; failures never block a config write."""

        if provider.provider_type not in OPENAI_STYLE_TYPES or not provider.base_url:
            return None
        try:
            resolved = ModelConfigResolver(
                provider_type=provider.provider_type,
                provider_name=provider.name,
                model=model_name,
                base_url=provider.base_url,
                extra=provider.extra or {},
            )
            probe = await OpenAICompatibleProvider(
                resolved, decrypt_secret(provider.api_key_encrypted or "")
            ).probe_metadata()
            return ModelProbeOut(
                ok=bool(probe.get("ok")),
                message=str(probe.get("message") or ""),
                context_window=probe.get("context_window"),
                latency_ms=int(probe.get("latency_ms") or 0),
            )
        except Exception as exc:  # noqa: BLE001 - probe is strictly best-effort
            return ModelProbeOut(ok=False, message=f"探测失败：{str(exc)[:200]}")

    async def probe_provider(self, payload: ProviderProbeIn) -> ProviderProbeOut:
        """Test a provider connection and list the models it serves.

        Works for saved providers (values come from the row and the stored
        credential is reused only while the host stays the same) and for a
        form that has not been saved yet.
        """

        provider: ModelProvider | None = None
        if payload.provider_id:
            provider = await self.repo.get_provider(payload.provider_id)
            if provider is None:
                raise NotFoundError("服务商不存在")
        provider_type = payload.provider_type or (
            provider.provider_type if provider else None
        )
        if provider_type is None:
            raise ValidationError("provider_id 或 provider_type 不能为空")
        if provider_type == "mock":
            return ProviderProbeOut(
                ok=True,
                message="Mock 供应商不发起网络请求",
                latency_ms=0,
            )
        base_url = (
            payload.base_url
            if payload.base_url is not None
            else (provider.base_url if provider else None)
        )
        base_url = (base_url or "").rstrip("/")
        if not base_url:
            return ProviderProbeOut(ok=False, message="需要填写 Base URL")
        api_key = payload.api_key or ""
        if (
            not api_key
            and provider is not None
            and base_url == (provider.base_url or "").rstrip("/")
        ):
            api_key = decrypt_secret(provider.api_key_encrypted or "")
        started = time.perf_counter()
        try:
            resolved = ModelConfigResolver(
                provider_type=provider_type,
                provider_name=provider.name if provider else base_url,
                model="",
                base_url=base_url,
                extra=dict(provider.extra or {}) if provider else {},
            )
            probe = await OpenAICompatibleProvider(resolved, api_key).probe_metadata(
                timeout=payload.timeout
            )
        except Exception as exc:  # noqa: BLE001 - a bad endpoint must not 500
            return ProviderProbeOut(
                ok=False,
                message=f"探测失败：{str(exc)[:200]}",
                latency_ms=round((time.perf_counter() - started) * 1000),
            )
        models = [
            ProviderModelOut(id=str(item["id"]), owned_by=str(item.get("owned_by") or ""))
            for item in probe.get("models") or []
            if isinstance(item, dict) and item.get("id")
        ]
        return ProviderProbeOut(
            ok=bool(probe.get("ok")),
            message=str(probe.get("message") or ""),
            latency_ms=int(probe.get("latency_ms") or 0),
            context_window=probe.get("context_window"),
            models=models,
        )

    async def create_config(self, payload: ModelConfigCreate) -> ModelConfigOut:
        if await self.repo.get_config_by_name(payload.name):
            raise ConflictError("模型配置名称已存在")
        provider = await self.repo.get_provider(payload.provider_id)
        if provider is None:
            raise ValidationError("服务商不存在")

        params = payload.params.model_dump()
        capabilities = payload.capabilities.model_dump()
        explicit_params = _explicit_fields(payload.params)
        explicit_capabilities = _explicit_fields(payload.capabilities)
        entry = find_catalog_entry(payload.model_name)
        probe = (
            await self._probe_provider(provider, payload.model_name)
            if payload.apply_catalog
            else None
        )
        if payload.apply_catalog and entry:
            _merge_entry(
                params,
                capabilities,
                entry,
                explicit_capabilities,
                explicit_params,
                probe.context_window if probe else None,
            )
        elif probe and probe.context_window and "context_window" not in explicit_capabilities:
            capabilities["context_window"] = probe.context_window
            _fit_auto_budget(
                params, capabilities, explicit_capabilities, explicit_params
            )
        _validate_model_budget(params, capabilities)
        if payload.is_default:
            await self.repo.clear_defaults()
        config = ModelConfig(
            name=payload.name,
            display_name=payload.display_name or payload.name,
            provider_id=payload.provider_id,
            model_name=payload.model_name,
            params=params,
            capabilities=capabilities,
            extra=payload.extra,
            roles=list(payload.roles),
            enabled=payload.enabled,
            is_default=payload.is_default,
            description=payload.description,
        )
        self.db.add(config)
        await self.db.commit()
        await self.db.refresh(config)
        return await self._config_out(config)

    async def update_config(self, config_id: str, payload: ModelConfigUpdate) -> ModelConfigOut:
        config = await self.repo.get_config(config_id)
        if config is None:
            raise NotFoundError("模型配置不存在")
        if payload.provider_id:
            if await self.repo.get_provider(payload.provider_id) is None:
                raise ValidationError("服务商不存在")
            config.provider_id = payload.provider_id
        if payload.display_name is not None:
            config.display_name = payload.display_name
        model_changed = (
            payload.model_name is not None
            and payload.model_name != config.model_name
        )
        if payload.model_name is not None:
            config.model_name = payload.model_name
        next_params = (
            payload.params.model_dump() if payload.params is not None else dict(config.params)
        )
        next_capabilities = (
            payload.capabilities.model_dump()
            if payload.capabilities is not None
            else dict(config.capabilities)
        )
        if model_changed and payload.apply_catalog is not False:
            explicit_params = (
                _explicit_fields(payload.params)
                if payload.params is not None
                else set()
            )
            explicit_capabilities = (
                _explicit_fields(payload.capabilities)
                if payload.capabilities is not None
                else set()
            )
            cap_defaults = ModelCapabilities().model_dump()
            for key, value in next_capabilities.items():
                if key in cap_defaults and value != cap_defaults[key]:
                    explicit_capabilities.add(key)
            param_defaults = ModelParams().model_dump()
            for key, value in next_params.items():
                if key in param_defaults and value != param_defaults[key]:
                    explicit_params.add(key)
            entry = find_catalog_entry(config.model_name)
            provider = await self.repo.get_provider(config.provider_id)
            probe = (
                await self._probe_provider(provider, config.model_name)
                if provider is not None
                else None
            )
            if entry:
                _merge_entry(
                    next_params,
                    next_capabilities,
                    entry,
                    explicit_capabilities,
                    explicit_params,
                    probe.context_window if probe else None,
                )
            elif (
                probe
                and probe.context_window
                and "context_window" not in explicit_capabilities
            ):
                next_capabilities["context_window"] = probe.context_window
                _fit_auto_budget(
                    next_params,
                    next_capabilities,
                    explicit_capabilities,
                    explicit_params,
                )
        _validate_model_budget(next_params, next_capabilities)
        if payload.params is not None or model_changed:
            config.params = next_params
        if payload.capabilities is not None or model_changed:
            config.capabilities = next_capabilities
        if payload.extra is not None:
            config.extra = payload.extra
        if payload.roles is not None:
            config.roles = list(payload.roles)
        if payload.enabled is not None:
            config.enabled = payload.enabled
        if payload.is_default is not None:
            if payload.is_default:
                await self.repo.clear_defaults(except_id=config.id)
            config.is_default = payload.is_default
        if payload.description is not None:
            config.description = payload.description
        await self.db.commit()
        return await self._config_out(config)

    async def delete_config(self, config_id: str) -> None:
        config = await self.repo.get_config(config_id)
        if config is None:
            raise NotFoundError("模型配置不存在")
        await self.db.delete(config)
        await self.db.commit()
