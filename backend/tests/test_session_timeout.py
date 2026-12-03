"""会话超时：token_version 踢人、/auth/refresh、/admin/users/{id}/kick"""
from datetime import timedelta

import pytest

from app.core.security import create_access_token
from app.core.timeutil import utcnow
from app.models import UserRole


# ===== token_version 失效 =====

def test_stale_token_version_rejected(client, make_user, db):
    """token 里的 ver 与数据库 token_version 不一致时，任意受保护接口返回 401"""
    from app.models import User
    from sqlalchemy import select

    user = make_user(UserRole.USER)

    # 伪造一个 ver=99 的 token（数据库里是 1）
    stale_token = create_access_token({"sub": str(user.id), "ver": 99})

    resp = client.get("/api/auth/me", headers={"Authorization": f"Bearer {stale_token}"})
    assert resp.status_code == 401


def test_valid_token_version_accepted(client, make_user, db):
    """ver 与数据库 token_version 一致时正常通过"""
    from app.models import User

    user = make_user(UserRole.USER)

    # make_user 创建的 token 没有 ver，get_current_user 会回落到版本 1 兼容处理
    resp = client.get("/api/auth/me", headers=user.headers)
    assert resp.status_code == 200


def test_login_writes_token_version(client, make_user, db):
    """登录返回的 token 里包含 ver 字段"""
    from jose import jwt as jose_jwt
    from app.config import settings as app_settings

    make_user(UserRole.USER, username="tv_user")
    resp = client.post("/api/auth/login", json={"username": "tv_user", "password": "password123"})
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    payload = jose_jwt.decode(token, app_settings.JWT_SECRET, algorithms=[app_settings.JWT_ALGORITHM])
    assert "ver" in payload
    assert payload["ver"] == 1


# ===== /auth/refresh =====

def test_refresh_returns_new_token(client, make_user):
    """有效 token 调用 /auth/refresh 返回新 token"""
    user = make_user(UserRole.USER)
    resp = client.post("/api/auth/refresh", headers=user.headers)
    assert resp.status_code == 200
    data = resp.json()
    assert "access_token" in data


def test_refresh_requires_auth(client):
    """/auth/refresh 不带 token 时返回 401"""
    resp = client.post("/api/auth/refresh")
    assert resp.status_code == 401


def test_refresh_with_stale_version_rejected(client, make_user):
    """ver 不一致的 token 不能刷新"""
    user = make_user(UserRole.USER)
    stale_token = create_access_token({"sub": str(user.id), "ver": 99})
    resp = client.post("/api/auth/refresh", headers={"Authorization": f"Bearer {stale_token}"})
    assert resp.status_code == 401


def test_refreshed_token_keeps_version(client, make_user):
    """刷新后的 token ver 与原始一致"""
    from jose import jwt as jose_jwt
    from app.config import settings as app_settings

    user = make_user(UserRole.USER)
    resp = client.post("/api/auth/refresh", headers=user.headers)
    assert resp.status_code == 200
    new_token = resp.json()["access_token"]
    payload = jose_jwt.decode(new_token, app_settings.JWT_SECRET, algorithms=[app_settings.JWT_ALGORITHM])
    assert payload["ver"] == 1


# ===== /admin/users/{id}/kick =====

def test_kick_invalidates_existing_token(client, make_user):
    """超管踢出用户后，该用户旧 token 被拒，重新登录可得新 token"""
    superadmin = make_user(UserRole.SUPERADMIN)
    target = make_user(UserRole.USER, username="kick_target")

    # 目标用户登录，获取带 ver 的 token
    login = client.post("/api/auth/login", json={"username": "kick_target", "password": "password123"})
    assert login.status_code == 200
    old_token = login.json()["access_token"]

    # 踢出
    resp = client.post(f"/api/admin/users/{target.id}/kick", headers=superadmin.headers)
    assert resp.status_code == 204

    # 旧 token 现在应该被拒
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_token}"})
    assert me.status_code == 401

    # 重新登录可以成功
    login2 = client.post("/api/auth/login", json={"username": "kick_target", "password": "password123"})
    assert login2.status_code == 200
    new_token = login2.json()["access_token"]
    me2 = client.get("/api/auth/me", headers={"Authorization": f"Bearer {new_token}"})
    assert me2.status_code == 200


def test_admin_can_kick_plain_user(client, make_user):
    """admin 可踢普通用户"""
    admin = make_user(UserRole.ADMIN)
    target = make_user(UserRole.USER)
    resp = client.post(f"/api/admin/users/{target.id}/kick", headers=admin.headers)
    assert resp.status_code == 204


def test_admin_cannot_kick_admin(client, make_user):
    """admin 不能踢同级 admin"""
    admin = make_user(UserRole.ADMIN)
    other_admin = make_user(UserRole.ADMIN)
    resp = client.post(f"/api/admin/users/{other_admin.id}/kick", headers=admin.headers)
    assert resp.status_code == 403


def test_cannot_kick_self(client, make_user):
    """不能踢出自己"""
    superadmin = make_user(UserRole.SUPERADMIN)
    resp = client.post(f"/api/admin/users/{superadmin.id}/kick", headers=superadmin.headers)
    assert resp.status_code == 400


def test_superadmin_cannot_kick_superadmin(client, make_user):
    """superadmin 不能踢其他 superadmin"""
    sa1 = make_user(UserRole.SUPERADMIN)
    sa2 = make_user(UserRole.SUPERADMIN)
    resp = client.post(f"/api/admin/users/{sa2.id}/kick", headers=sa1.headers)
    assert resp.status_code == 403


def test_kick_nonexistent_user(client, make_user):
    """踢不存在的用户返回 404"""
    superadmin = make_user(UserRole.SUPERADMIN)
    resp = client.post("/api/admin/users/99999/kick", headers=superadmin.headers)
    assert resp.status_code == 404


def test_plain_user_cannot_kick(client, make_user):
    """普通用户不能调用踢出接口"""
    user = make_user(UserRole.USER)
    target = make_user(UserRole.USER)
    resp = client.post(f"/api/admin/users/{target.id}/kick", headers=user.headers)
    assert resp.status_code == 403


# ===== 系统设置：超时相关 =====

def test_settings_includes_timeout_fields(client, make_user):
    """GET /admin/settings 返回 session_timeout_enabled 和 session_timeout_minutes"""
    admin = make_user(UserRole.ADMIN)
    resp = client.get("/api/admin/settings", headers=admin.headers)
    assert resp.status_code == 200
    data = resp.json()
    assert "session_timeout_enabled" in data
    assert "session_timeout_minutes" in data


def test_update_timeout_settings(client, make_user):
    """PATCH /admin/settings 可以修改超时设置"""
    admin = make_user(UserRole.ADMIN)
    resp = client.patch(
        "/api/admin/settings",
        json={"session_timeout_enabled": False, "session_timeout_minutes": 60},
        headers=admin.headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["session_timeout_enabled"] is False
    assert data["session_timeout_minutes"] == 60


def test_me_returns_timeout_minutes(client, make_user):
    """/auth/me 返回 session_timeout_minutes（0 表示禁用）"""
    user = make_user(UserRole.USER)
    resp = client.get("/api/auth/me", headers=user.headers)
    assert resp.status_code == 200
    data = resp.json()
    assert "session_timeout_minutes" in data
