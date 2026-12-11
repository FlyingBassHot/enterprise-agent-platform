"""Shared model/role resources for job concurrency limits.

A job type limit alone does not protect a model: ``document_index`` and
``memory_index`` can run different types while hitting the same embedding
model.  The worker derives a stable resource key from the payload when it is
explicit, otherwise from the job type's default model role, and enforces one
shared limit across all job types.

Keys:

* ``model:<model_config_id>`` from ``model_config_id`` /
  ``agent_model_config_id`` payload fields;
* ``role:<role>`` from explicit role fields or the job type default.

A job counts against every key it derives.  Jobs that use a model through an
unmapped handler must add ``model_config_id``/``model_role`` to the payload;
role-to-config resolution is the handler's concern, not the queue's.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

MODEL_PAYLOAD_KEYS: tuple[str, ...] = ("model_config_id", "agent_model_config_id")
ROLE_PAYLOAD_KEYS: tuple[str, ...] = (
    "model_role",
    "model_role_key",
    "role",
    "embedding_role",
    "vision_role",
    "memory_role",
    "reranker_role",
)

# Default model role by job type for payloads that do not carry an explicit
# model/role.  Only jobs that may call a model are mapped; storage/index-delete
# jobs have no model resource and only use global/user/type limits.
DEFAULT_JOB_ROLES: dict[str, str] = {
    "document_parse": "vision",
    "image_parse": "vision",
    "document_index": "embedding",
    "memory_index": "embedding",
    "index_rebuild": "embedding",
    "memory_extract": "memory",
    "memory_consolidate": "memory",
    "memory_relation_retry": "memory",
}


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def model_resource_keys(job_type: str, payload: Mapping[str, Any] | None) -> frozenset[str]:
    """Shared resource keys a running job occupies."""

    data = payload or {}
    keys: set[str] = set()
    for field in MODEL_PAYLOAD_KEYS:
        value = _text(data.get(field))
        if value:
            keys.add(f"model:{value}")
    for field in ROLE_PAYLOAD_KEYS:
        value = _text(data.get(field)).lower()
        if value:
            keys.add(f"role:{value}")
    if not keys:
        default_role = DEFAULT_JOB_ROLES.get(job_type)
        if default_role:
            keys.add(f"role:{default_role}")
    return frozenset(keys)


__all__ = [
    "DEFAULT_JOB_ROLES",
    "MODEL_PAYLOAD_KEYS",
    "ROLE_PAYLOAD_KEYS",
    "model_resource_keys",
]
