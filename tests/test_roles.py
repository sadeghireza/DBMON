"""Roles, route policy, safety rails, audit rows and static headers."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.api.app import create_app
from app.api.security import CSP
from app.config import Settings
from app.core.roles import (
    Permission,
    Role,
    permission_for,
    role_allows,
)
from app.models import AuditLog, BackupJob, Server
from app.services.audit import AuditActor
from app.services.secrets import MASK, SecretCipher
from app.services.users import create_user
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlmodel import Session, select

from tests.conftest import login, seed_admin

KEY = SecretCipher.generate_key()
PASSWORD = "a-long-user-password"

PUBLIC = {"/api/auth/login", "/api/health"}
READ_ONLY_POSTS = {
    "/api/jobs/validate",
    "/api/jobs/location/check",
    "/api/jobs/{job_id}/retention-preview",
    "/api/auth/logout",
    "/m/api/push/subscribe",
    "/m/api/push/unsubscribe",
}


def _api_routes(app):
    for route in app.routes:
        if isinstance(route, APIRoute):
            yield route
        elif type(route).__name__ == "_IncludedRouter":
            for inner in route.original_router.routes:
                if isinstance(inner, APIRoute):
                    yield inner


def _has_global_check(route: APIRoute) -> bool:
    return any(
        getattr(dependency.call, "__rbac_global__", False)
        for dependency in route.dependant.dependencies
    )


@pytest.fixture
def app(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("DBMON_ADMIN_USER", raising=False)
    monkeypatch.delenv("DBMON_ADMIN_PASSWORD", raising=False)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'roles.db'}",
        secret_key=KEY,
        _env_file=None,
    )
    application = create_app(settings)
    with TestClient(application) as client:
        seed_admin(application.state.engine)
        with Session(application.state.engine) as session:
            server = Server(
                name="pg-test",
                engine="postgresql",
                version="16",
                host="127.0.0.1",
                port=5432,
                database="appdb",
            )
            session.add(server)
            session.commit()
            session.refresh(server)
            job = BackupJob(
                name="nightly",
                server_id=server.id or 0,
                schedule_cron="0 2 * * *",
                storage_target="./backups",
            )
            session.add(job)
            session.commit()
        login(client)
        yield application, client


def login_as(application, username: str, password: str) -> TestClient:
    client = TestClient(application)
    response = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return client


def add_user(application, username: str, role: str, password: str = PASSWORD):
    with Session(application.state.engine) as session:
        return create_user(
            session,
            username=username,
            password=password,
            role=role,
            actor=AuditActor(username="test"),
        )


def test_every_protected_route_has_one_role_check(app) -> None:
    application, _client = app
    seen = 0
    for route in _api_routes(application):
        if not (route.path.startswith("/api") or route.path.startswith("/m/api")):
            continue
        if route.path in PUBLIC or route.path.startswith("/api/agent/"):
            continue
        seen += 1
        assert _has_global_check(route), route.path
        for method in route.methods:
            permission = permission_for(method, route.path)
            assert permission is not None, (method, route.path)
            if method not in {"GET", "HEAD", "OPTIONS"} and route.path not in READ_ONLY_POSTS:
                assert permission is not Permission.READ, (method, route.path, permission)
    assert seen > 40


def test_the_matrix_is_weakest_to_strongest() -> None:
    assert role_allows("viewer", Permission.READ)
    assert not role_allows("viewer", Permission.RUN_JOBS)
    assert role_allows("operator", Permission.RUN_JOBS)
    assert role_allows("operator", Permission.STOP_RUNS)
    assert not role_allows("operator", Permission.MANAGE_JOBS)
    assert role_allows("admin", Permission.MANAGE_JOBS)
    assert role_allows("admin", Permission.CLEANUP)
    assert not role_allows("admin", Permission.MANAGE_SETTINGS)
    assert not role_allows("admin", Permission.MANAGE_USERS)
    assert role_allows("superadmin", Permission.MANAGE_USERS)
    assert not role_allows("nonsense", Permission.READ)


def test_viewer_reads_but_cannot_change_anything(app) -> None:
    application, _client = app
    add_user(application, "viewer-one", Role.VIEWER.value)
    viewer = login_as(application, "viewer-one", PASSWORD)
    assert viewer.get("/api/servers").status_code == 200
    assert viewer.post("/api/servers", json={}).status_code == 403
    assert viewer.post("/api/jobs/1/run").status_code == 403
    assert viewer.get("/api/users").status_code == 403
    assert viewer.put("/api/settings/email", json={}).status_code == 403


def test_operator_runs_but_cannot_create(app) -> None:
    application, _client = app
    add_user(application, "operator-one", Role.OPERATOR.value)
    operator = login_as(application, "operator-one", PASSWORD)
    # The permission check passes; the missing job gives 404, not 403.
    assert operator.post("/api/jobs/999/run").status_code == 404
    assert operator.post("/api/jobs", json={}).status_code == 403
    assert operator.post("/api/servers/1/test").status_code == 403


def test_admin_manages_but_not_settings_or_users(app) -> None:
    application, _client = app
    add_user(application, "admin-one", Role.ADMIN.value)
    admin = login_as(application, "admin-one", PASSWORD)
    assert admin.post("/api/jobs/1/cleanup").status_code in {200, 404}
    assert admin.get("/api/users").status_code == 403
    assert admin.put("/api/settings/email", json={}).status_code == 403


def test_the_last_superadmin_cannot_be_demoted_disabled_or_deleted(app) -> None:
    _application, superadmin = app
    me = superadmin.get("/api/auth/session").json()
    listing = superadmin.get("/api/users")
    assert listing.status_code == 200, listing.text
    user_id = listing.json()[0]["id"]
    assert me["role"] == "superadmin"
    demote = superadmin.patch(f"/api/users/{user_id}", json={"role": "admin"})
    assert demote.status_code == 400
    disable = superadmin.patch(f"/api/users/{user_id}", json={"active": False})
    assert disable.status_code == 400
    delete = superadmin.delete(f"/api/users/{user_id}")
    assert delete.status_code == 400


def test_a_disabled_user_loses_every_session_at_once(app) -> None:
    application, superadmin = app
    add_user(application, "disabled-one", Role.VIEWER.value)
    target = login_as(application, "disabled-one", PASSWORD)
    assert target.get("/api/servers").status_code == 200
    users = superadmin.get("/api/users").json()
    user_id = next(row["id"] for row in users if row["username"] == "disabled-one")
    assert superadmin.patch(f"/api/users/{user_id}", json={"active": False}).status_code == 200
    assert target.get("/api/servers").status_code == 401
    assert superadmin.get("/api/servers").status_code == 200


def test_a_role_change_applies_on_the_next_request(app) -> None:
    application, superadmin = app
    add_user(application, "second-owner", Role.SUPERADMIN.value)
    owner = login_as(application, "second-owner", PASSWORD)
    me = owner.get("/api/users").json()
    my_id = next(row["id"] for row in me if row["username"] == "second-owner")
    assert owner.patch(f"/api/users/{my_id}", json={"role": "admin"}).status_code == 200
    # The session still exists because the actor's own session is kept.
    assert owner.get("/api/servers").status_code == 200
    assert owner.get("/api/users").status_code == 403
    assert owner.put("/api/settings/email", json={}).status_code == 403


def test_a_role_change_revokes_the_target_sessions_but_not_the_actor(app) -> None:
    application, superadmin = app
    add_user(application, "admin-two", Role.ADMIN.value)
    target = login_as(application, "admin-two", PASSWORD)
    users = superadmin.get("/api/users").json()
    user_id = next(row["id"] for row in users if row["username"] == "admin-two")
    assert superadmin.patch(f"/api/users/{user_id}", json={"role": "operator"}).status_code == 200
    assert target.get("/api/servers").status_code == 401
    assert superadmin.get("/api/servers").status_code == 200


def test_a_password_reset_revokes_the_target_sessions(app) -> None:
    application, superadmin = app
    add_user(application, "reset-one", Role.VIEWER.value)
    target = login_as(application, "reset-one", PASSWORD)
    users = superadmin.get("/api/users").json()
    user_id = next(row["id"] for row in users if row["username"] == "reset-one")
    response = superadmin.post(
        f"/api/users/{user_id}/password", json={"password": "a-new-long-password"}
    )
    assert response.status_code == 200
    assert target.get("/api/servers").status_code == 401
    with TestClient(application) as fresh:
        old = fresh.post(
            "/api/auth/login", json={"username": "reset-one", "password": PASSWORD}
        )
        assert old.status_code == 401
        new = fresh.post(
            "/api/auth/login",
            json={"username": "reset-one", "password": "a-new-long-password"},
        )
        assert new.status_code == 200


def test_every_user_change_writes_a_masked_audit_row(app) -> None:
    application, superadmin = app
    created = superadmin.post(
        "/api/users",
        json={"username": "audit-one", "password": PASSWORD, "role": "viewer"},
    )
    assert created.status_code == 201, created.text
    user_id = created.json()["id"]
    assert superadmin.patch(
        f"/api/users/{user_id}", json={"role": "operator", "active": True}
    ).status_code == 200
    assert superadmin.post(
        f"/api/users/{user_id}/password", json={"password": "another-long-password"}
    ).status_code == 200
    with Session(application.state.engine) as session:
        rows = session.exec(
            select(AuditLog).where(
                AuditLog.entity_type == "user",
                AuditLog.entity_name == "audit-one",
            )
        ).all()
        values = {row.field_name: (row.old_value, row.new_value) for row in rows}
        assert values["role"] == ("viewer", "operator")
        assert values["password"][1] == MASK
        assert all(PASSWORD not in (row.old_value or "") for row in rows)
        assert all(PASSWORD not in (row.new_value or "") for row in rows)
        assert all("another-long-password" not in (row.new_value or "") for row in rows)
        assert {row.action for row in rows} == {"create", "update"}


def test_a_fresh_database_seeds_one_superadmin(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DBMON_SECRET_KEY", raising=False)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'seed.db'}",
        secret_key=KEY,
        admin_user="seeded-owner",
        admin_password=SecretStr("a-seeded-long-password"),
        _env_file=None,
    )
    application = create_app(settings)
    with TestClient(application) as client:
        response = client.post(
            "/api/auth/login",
            json={"username": "seeded-owner", "password": "a-seeded-long-password"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["role"] == "superadmin"
        session = client.get("/api/auth/session")
        assert session.status_code == 200
        assert session.json()["role"] == "superadmin"


def test_static_panel_pages_send_the_strict_headers(app) -> None:
    _application, client = app
    for path in ("/app/", "/m/"):
        response = client.get(path, headers={"X-Forwarded-Proto": "https"})
        assert response.status_code == 200, (path, response.text)
        assert response.headers["Content-Security-Policy"] == CSP
        assert response.headers["Strict-Transport-Security"].startswith("max-age=31536000")
        assert response.headers["X-Frame-Options"] == "DENY"
    api = client.get("/api/health", headers={"X-Forwarded-Proto": "https"})
    assert api.headers["Content-Security-Policy"] == CSP
    assert "Strict-Transport-Security" in api.headers
