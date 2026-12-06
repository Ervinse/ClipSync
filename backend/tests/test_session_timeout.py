"""会话超时：token_version 踢人与禁用、/auth/refresh 与 30 天上限、token 有效期与超时设置、WebSocket 到期断开、未捕获异常的 500 响应"""
import time
from datetime import timedelta

import pytest
from jose import jwt as jose_jwt
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.config import settings
from app.core.security import create_access_token
from app.core.timeutil import utcnow
from app.models import User, UserRole
from tests.conftest import TEST_PASSWORD
from tests.helpers import add_invite, ws_connect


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


def test_cannot_kick_self(client, make_user):
    """不能踢出自己"""
    superadmin = make_user(UserRole.SUPERADMIN)
    resp = client.post(f"/api/admin/users/{superadmin.id}/kick", headers=superadmin.headers)
    assert resp.status_code == 400


def test_kick_nonexistent_user(client, make_user):
    """踢不存在的用户返回 404"""
    superadmin = make_user(UserRole.SUPERADMIN)
    resp = client.post("/api/admin/users/99999/kick", headers=superadmin.headers)
    assert resp.status_code == 404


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




# ===== 踢人：WebSocket 与角色矩阵 =====

def _login_token(client, username):
    resp = client.post("/api/auth/login", json={"username": username, "password": TEST_PASSWORD})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def test_kick_closes_websocket_and_blocks_reconnect(client, make_user):
    """踢人后：已连着的 WebSocket 以 1008 关闭，旧 token 再握手被拒"""
    superadmin = make_user(UserRole.SUPERADMIN)
    target = make_user(username="kick_ws")
    old_token = _login_token(client, "kick_ws")
    with ws_connect(client, old_token) as ws:
        assert client.post(f"/api/admin/users/{target.id}/kick", headers=superadmin.headers).status_code == 204
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
        assert exc.value.code == 1008
    with pytest.raises(WebSocketDisconnect) as exc:
        with ws_connect(client, old_token) as ws:
            ws.receive_text()
    assert exc.value.code == 1008


@pytest.mark.parametrize("actor_role, target_role, expected", [
    (UserRole.SUPERADMIN, UserRole.USER, 204),
    (UserRole.SUPERADMIN, UserRole.ADMIN, 204),
    (UserRole.SUPERADMIN, UserRole.SUPERADMIN, 403),
    (UserRole.ADMIN, UserRole.USER, 204),
    (UserRole.ADMIN, UserRole.ADMIN, 403),
    (UserRole.ADMIN, UserRole.SUPERADMIN, 403),
    (UserRole.USER, UserRole.USER, 403),
])
def test_kick_role_matrix(client, make_user, actor_role, target_role, expected):
    actor, target = make_user(actor_role), make_user(target_role)
    assert client.post(f"/api/admin/users/{target.id}/kick", headers=actor.headers).status_code == expected


def test_kick_twice_increments_version_each_time(client, make_user, db):
    superadmin = make_user(UserRole.SUPERADMIN)
    target = make_user()
    for _ in range(2):
        assert client.post(f"/api/admin/users/{target.id}/kick", headers=superadmin.headers).status_code == 204
    assert _token_version(db, target.id) == 3


def _token_version(db, user_id):
    async def _query(session):
        return (await session.execute(select(User.token_version).where(User.id == user_id))).scalar_one()
    return db(_query)


# ===== 禁用账号：版本号递增 =====

def test_disable_then_enable_requires_new_login(client, make_user, db):
    """禁用时递增 token_version：重新启用后，禁用前的 token 不能再用，重新登录可用"""
    superadmin = make_user(UserRole.SUPERADMIN)
    target = make_user(username="disable_me")
    old_token = _login_token(client, "disable_me")
    url = f"/api/admin/users/{target.id}/status"
    assert client.patch(url, json={"is_active": False}, headers=superadmin.headers).status_code == 200
    assert client.patch(url, json={"is_active": True}, headers=superadmin.headers).status_code == 200
    assert _token_version(db, target.id) == 2
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_token}"}).status_code == 401
    new_token = _login_token(client, "disable_me")
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {new_token}"}).status_code == 200


def test_enable_does_not_change_version(client, make_user, db):
    superadmin = make_user(UserRole.SUPERADMIN)
    target = make_user(active=False)
    assert client.patch(f"/api/admin/users/{target.id}/status", json={"is_active": True},
                        headers=superadmin.headers).status_code == 200
    assert _token_version(db, target.id) == 1


# ===== /auth/refresh：失败场景与登录总时长上限 =====

def _decode(token):
    return jose_jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])


def test_refresh_disabled_user_forbidden(client, make_user):
    user = make_user(active=False)
    assert client.post("/api/auth/refresh", headers=user.headers).status_code == 403


def test_refresh_rejects_quick_access_token(client, make_user):
    user = make_user()
    quick = create_access_token({"sub": str(user.id), "typ": "qa", "code": "abc"})
    resp = client.post("/api/auth/refresh", headers={"Authorization": f"Bearer {quick}"})
    assert resp.status_code == 401


def test_refresh_rejects_expired_token(client, make_user):
    user = make_user()
    expired = create_access_token({"sub": str(user.id)}, expires_delta=timedelta(seconds=-1))
    resp = client.post("/api/auth/refresh", headers={"Authorization": f"Bearer {expired}"})
    assert resp.status_code == 401


def test_refresh_rate_limited(client, make_user):
    user = make_user()
    codes = [client.post("/api/auth/refresh", headers=user.headers).status_code for _ in range(31)]
    assert codes[:30] == [200] * 30
    assert codes[30] == 429


def test_login_token_carries_auth_time_and_refresh_keeps_it(client, make_user):
    make_user(username="auth_time_user")
    token = _login_token(client, "auth_time_user")
    auth_time = _decode(token)["auth_time"]
    assert abs(auth_time - time.time()) < 60
    refreshed = client.post("/api/auth/refresh", headers={"Authorization": f"Bearer {token}"})
    assert refreshed.status_code == 200
    assert _decode(refreshed.json()["access_token"])["auth_time"] == auth_time


def test_register_token_carries_auth_time(client, make_user, db):
    admin = make_user(UserRole.ADMIN)
    add_invite(db, "AUTHTIME", admin.id)
    resp = client.post("/api/auth/register",
                       json={"username": "newcomer", "password": TEST_PASSWORD, "invite_code": "AUTHTIME"})
    assert resp.status_code == 201, resp.text
    assert "auth_time" in _decode(resp.json()["access_token"])


@pytest.mark.parametrize("age_days, expected", [(29, 200), (31, 401)])
def test_refresh_refused_after_max_session_age(client, make_user, age_days, expected):
    """最初登录超过 30 天后不能再刷新，必须重新登录"""
    user = make_user()
    auth_time = int(time.time()) - age_days * 86400
    token = create_access_token({"sub": str(user.id), "ver": 1, "auth_time": auth_time})
    resp = client.post("/api/auth/refresh", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == expected


def test_refresh_without_auth_time_uses_iat(client, make_user):
    """升级前签发的 token 没有 auth_time：以签发时间起算，刷新后的 token 补上 auth_time"""
    user = make_user()
    payload = _decode(user.token)
    assert "auth_time" not in payload
    resp = client.post("/api/auth/refresh", headers=user.headers)
    assert resp.status_code == 200
    assert _decode(resp.json()["access_token"])["auth_time"] == payload["iat"]


# ===== 签发的 token 有效期 =====

def _set_timeout(client, admin, **values):
    resp = client.patch("/api/admin/settings", json=values, headers=admin.headers)
    assert resp.status_code == 200, resp.text


def _lifetime_minutes(token):
    payload = _decode(token)
    return round((payload["exp"] - payload["iat"]) / 60)


def test_token_lifetime_follows_timeout_setting(client, make_user):
    admin = make_user(UserRole.ADMIN)
    make_user(username="lifetime")
    _set_timeout(client, admin, session_timeout_enabled=True, session_timeout_minutes=45)
    assert _lifetime_minutes(_login_token(client, "lifetime")) == 45
    me = client.get("/api/auth/me", headers=admin.headers).json()
    assert me["session_timeout_minutes"] == 45


def test_token_lifetime_when_timeout_disabled(client, make_user):
    admin = make_user(UserRole.ADMIN)
    make_user(username="lifetime_off")
    _set_timeout(client, admin, session_timeout_enabled=False)
    assert _lifetime_minutes(_login_token(client, "lifetime_off")) == settings.JWT_EXPIRE_MINUTES
    assert client.get("/api/auth/me", headers=admin.headers).json()["session_timeout_minutes"] == 0


@pytest.mark.parametrize("minutes, expected", [(0, 422), (1, 200), (20160, 200), (20161, 422), (True, 422), ("60", 422)])
def test_timeout_minutes_bounds(client, make_user, minutes, expected):
    admin = make_user(UserRole.ADMIN)
    resp = client.patch("/api/admin/settings", json={"session_timeout_minutes": minutes}, headers=admin.headers)
    assert resp.status_code == expected


@pytest.mark.parametrize("payload", [
    {"default_quota_bytes": True},
    {"default_quota_bytes": 1.5},
])
def test_settings_integers_are_strict(client, make_user, payload):
    admin = make_user(UserRole.ADMIN)
    assert client.patch("/api/admin/settings", json=payload, headers=admin.headers).status_code == 422


@pytest.mark.parametrize("key, value, expected", [
    ("session_timeout_minutes", "abc", 120),
    ("session_timeout_minutes", "0", 120),
    ("session_timeout_minutes", "20161", 120),
    ("session_timeout_minutes", "30", 30),
])
def test_dirty_timeout_minutes_fall_back(client, make_user, db, key, value, expected):
    user = make_user()
    _put_setting(db, key, value)
    assert client.get("/api/auth/me", headers=user.headers).json()["session_timeout_minutes"] == expected


@pytest.mark.parametrize("value, enabled", [("false", False), ("FALSE", False), ("true", True), ("1", True), ("yes", True), ("", True)])
def test_timeout_enabled_only_false_disables(client, make_user, db, value, enabled):
    """只有 "false" 才算关闭；其他异常值按启用处理（落在更严格的一边）"""
    user = make_user()
    _put_setting(db, "session_timeout_enabled", value)
    minutes = client.get("/api/auth/me", headers=user.headers).json()["session_timeout_minutes"]
    assert (minutes > 0) is enabled


def _put_setting(db, key, value):
    from app.models import Setting

    async def _write(session):
        session.add(Setting(key=key, value=value, updated_at=utcnow()))
    db(_write)


# ===== WebSocket：登录连接在 token 到期后断开 =====

def test_login_websocket_closed_after_token_expires(client, make_user):
    """登录连接的 token 到期后，下一次心跳时服务端以 4001 关闭（客户端换新 token 重连）"""
    user = make_user()
    token = create_access_token({"sub": str(user.id)}, expires_delta=timedelta(seconds=2))
    with ws_connect(client, token) as ws:
        ws.send_text('{"type":"ping"}')
        assert ws.receive_text() == '{"type":"pong"}'
        time.sleep(2.5)
        ws.send_text('{"type":"ping"}')
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
        assert exc.value.code == 4001


# ===== 未捕获异常：中文 500 + 安全头 =====

def test_unhandled_error_returns_chinese_500_with_security_headers(client, make_user, monkeypatch):
    """接口里抛出未捕获的异常：返回 500 + 中文 detail，安全头照常带上"""
    from app.api import auth as auth_api

    user = make_user()

    async def _boom(*args, **kwargs):
        raise RuntimeError("boom")
    monkeypatch.setattr(auth_api, "get_session_timeout_minutes", _boom)
    # 共用的 client 默认把服务端异常抛回测试；这里要看真实返回给浏览器的响应。
    # 不另开 TestClient：另开的事件循环会拿到属于原循环的数据库连接
    monkeypatch.setattr(client._transport, "raise_server_exceptions", False)
    resp = client.get("/api/auth/me", headers=user.headers)
    assert resp.status_code == 500
    assert resp.json() == {"detail": "服务器内部错误"}
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'none'" in resp.headers["Content-Security-Policy"]


def test_jwt_expire_minutes_bounds():
    """JWT_EXPIRE_MINUTES 填 0、负数或超过 1 年：启动时就报清楚的错"""
    from pydantic import ValidationError
    from app.config import MAX_JWT_EXPIRE_MINUTES, Settings

    assert Settings(JWT_EXPIRE_MINUTES=1).JWT_EXPIRE_MINUTES == 1
    assert Settings(JWT_EXPIRE_MINUTES=MAX_JWT_EXPIRE_MINUTES).JWT_EXPIRE_MINUTES == MAX_JWT_EXPIRE_MINUTES
    for bad in (0, -1, MAX_JWT_EXPIRE_MINUTES + 1):
        with pytest.raises(ValidationError, match="JWT_EXPIRE_MINUTES"):
            Settings(JWT_EXPIRE_MINUTES=bad)
