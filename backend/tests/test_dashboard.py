from __future__ import annotations

from httpx import AsyncClient


async def test_dashboard_stats_shape_and_permissions(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    response = await client.get("/api/v1/dashboard/stats", headers=admin)
    assert response.status_code == 200, response.text
    body = response.json()
    for field in (
        "agents_total",
        "agents_published",
        "tools_total",
        "tools_enabled",
        "executions_total",
        "success_rate",
        "tokens_total",
        "status_breakdown",
        "recent_executions",
    ):
        assert field in body
    assert body["tools_total"] >= 2  # audit plugin tools synced on startup
    assert 0.0 <= body["success_rate"] <= 100.0
    assert isinstance(body["recent_executions"], list)

    created = await client.post(
        "/api/v1/users",
        headers=admin,
        json={
            "username": "dashboard-user",
            "password": "user-pass-123",
            "role_names": ["user"],
        },
    )
    assert created.status_code == 201, created.text
    login = await client.post(
        "/api/v1/auth/login",
        json={"username": "dashboard-user", "password": "user-pass-123"},
    )
    user_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    # The dashboard needs the platform read permissions only admins hold.
    denied = await client.get("/api/v1/dashboard/stats", headers=user_headers)
    assert denied.status_code == 403, denied.text
    assert denied.json()["code"] == "permission_denied"
