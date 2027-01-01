"""认证：注册开关、邀请码、密码哈希、JWT 校验、禁用用户、弱密钥、登录 / 注册 / 快速访问限流（按来源地址分开计数）"""
from datetime import timedelta

import pytest
from jose import jwt
from pydantic import ValidationError

from app.config import Settings, settings
from app.core.timeutil import utcnow
from sqlalchemy import select

from app.models import User, UserRole

from tests.helpers import add_invite, quick_headers, register, set_code


def _make_invite(db, creator_id, code="INVITE123", **kwargs):
    add_invite(db, code, creator_id, **kwargs)
    return code


def test_register_with_valid_invite(client, db, make_user):
    admin = make_user(UserRole.ADMIN)
    code = _make_invite(db, admin.id)
    resp = register(client, "alice", code)
    assert resp.status_code == 201
    # 同一邀请码不能再用
    assert register(client, "bob", code).status_code == 400


def test_register_blocked_when_registration_disabled(client, db, make_user):
    superadmin = make_user(UserRole.SUPERADMIN)
    code = _make_invite(db, superadmin.id)
    r = client.patch("/api/admin/settings", json={"registration_enabled": False}, headers=superadmin.headers)
    assert r.status_code == 200
    # 安全红线：关闭注册后，持有有效邀请码也不能注册
    assert register(client, "alice", code).status_code == 403


def test_register_rejects_expired_invite(client, db, make_user):
    admin = make_user(UserRole.ADMIN)
    code = _make_invite(db, admin.id, expires_at=utcnow() - timedelta(minutes=1))
    assert register(client, "alice", code).status_code == 400


def test_register_does_not_reveal_whether_username_exists(client, make_user):
    """没有有效邀请码时，已存在与不存在的用户名得到完全相同的回应，不能借注册接口探测用户名"""
    make_user(username="taken")
    taken = register(client, "taken", "no-such-invite")
    fresh = register(client, "freshname", "no-such-invite")
    assert taken.status_code == fresh.status_code == 400
    assert taken.json() == fresh.json()


def test_register_with_taken_username_keeps_invite_usable(client, db, make_user):
    """邀请码有效但用户名被占用：明确提示用户名已被注册，且邀请码不被消耗，换个用户名还能用"""
    admin = make_user(UserRole.ADMIN)
    make_user(username="taken")
    code = _make_invite(db, admin.id)
    clash = register(client, "taken", code)
    assert clash.status_code == 400 and "用户名" in clash.json()["detail"]
    assert register(client, "another", code).status_code == 201


def test_register_always_creates_plain_user(client, db, make_user):
    admin = make_user(UserRole.ADMIN)
    code = _make_invite(db, admin.id)
    resp = client.post(
        "/api/auth/register",
        json={"username": "mallory", "password": "password123", "invite_code": code, "role": "superadmin"},
    )
    assert resp.status_code == 201
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {resp.json()['access_token']}"})
    assert me.json()["role"] == "user"


def test_password_is_stored_as_bcrypt_hash(client, db, make_user):
    """安全红线：库里只存 bcrypt 哈希，不存明文"""
    admin = make_user(UserRole.ADMIN)
    code = _make_invite(db, admin.id)
    assert register(client, "alice", code, password="plain-secret-1").status_code == 201

    async def _stored_hash(s):
        return (await s.execute(select(User.password_hash).where(User.username == "alice"))).scalar_one()
    stored = db(_stored_hash)
    assert stored.startswith("$2b$")
    assert "plain-secret-1" not in stored


def test_login_and_me_never_leak_password_hash(client, make_user):
    user = make_user()
    resp = client.post("/api/auth/login", json={"username": user.username, "password": "password123"})
    assert resp.status_code == 200
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {resp.json()['access_token']}"})
    assert "password_hash" not in me.text
    assert "password" not in me.json()


def test_login_error_is_identical_for_unknown_user(client, make_user):
    user = make_user()
    wrong_pw = client.post("/api/auth/login", json={"username": user.username, "password": "nope-nope"})
    no_user = client.post("/api/auth/login", json={"username": "ghost", "password": "nope-nope"})
    assert wrong_pw.status_code == no_user.status_code == 401
    assert wrong_pw.json() == no_user.json()


def test_rejects_forged_and_malformed_tokens(client, make_user):
    user = make_user()
    cases = [
        jwt.encode({"sub": str(user.id)}, settings.JWT_SECRET, algorithm="HS256"),  # 无 exp
        jwt.encode({"sub": "abc", "exp": 9999999999}, settings.JWT_SECRET, algorithm="HS256"),  # sub 非整数
        jwt.encode({"sub": str(user.id), "exp": 9999999999}, "another-secret-" * 4, algorithm="HS256"),  # 错误密钥
        "not.a.jwt",
    ]
    for token in cases:
        resp = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 401, token


def test_disabled_user_token_stops_working(client, make_user):
    user = make_user(active=False)
    resp = client.get("/api/auth/me", headers=user.headers)
    assert resp.status_code == 403
    # 前端靠这个响应头识别「账号被禁用」并登出
    assert resp.headers.get("x-auth-error") == "disabled"


def test_permission_denied_403_has_no_disabled_header(client, make_user):
    user = make_user()
    resp = client.get("/api/admin/stats", headers=user.headers)
    assert resp.status_code == 403
    assert "x-auth-error" not in resp.headers


def test_weak_jwt_secret_refused():
    for weak in [
        "short",
        "change_this_to_a_long_random_string_in_production",
        "a" * 32,                              # 够长但只有一种字符
        "abababababababababababababababab",    # 两种字符循环
        "01234567" * 4,                        # 只有 8 种字符，规律明显
    ]:
        with pytest.raises(ValidationError):
            Settings(JWT_SECRET=weak)


def test_generated_jwt_secrets_accepted():
    import secrets
    for _ in range(20):
        assert Settings(JWT_SECRET=secrets.token_hex(32)).JWT_SECRET


def test_jwt_expire_minutes_bounds():
    """JWT_EXPIRE_MINUTES 填 0、负数或超过 1 年：启动时就报清楚的错"""
    from app.config import MAX_JWT_EXPIRE_MINUTES

    assert Settings(JWT_EXPIRE_MINUTES=1).JWT_EXPIRE_MINUTES == 1
    assert Settings(JWT_EXPIRE_MINUTES=MAX_JWT_EXPIRE_MINUTES).JWT_EXPIRE_MINUTES == MAX_JWT_EXPIRE_MINUTES
    for bad in (0, -1, MAX_JWT_EXPIRE_MINUTES + 1):
        with pytest.raises(ValidationError, match="JWT_EXPIRE_MINUTES"):
            Settings(JWT_EXPIRE_MINUTES=bad)


# ---------- 限流：同一 IP 超过上限返回 429 ----------

def test_login_is_rate_limited(client, make_user):
    user = make_user()
    body = {"username": user.username, "password": "wrong-password"}
    responses = [client.post("/api/auth/login", json=body) for _ in range(11)]
    assert [r.status_code for r in responses[:10]] == [401] * 10
    assert responses[10].status_code == 429
    assert responses[10].json() == {"detail": "操作过于频繁，请稍后再试"}
    # 限流挡的是请求本身：超限后输对密码也进不去
    ok = {"username": user.username, "password": "password123"}
    assert client.post("/api/auth/login", json=ok).status_code == 429


def test_register_is_rate_limited(client):
    body = {"username": "someone", "password": "password123", "invite_code": "NO-SUCH-CODE"}
    statuses = [client.post("/api/auth/register", json=body).status_code for _ in range(6)]
    assert statuses[:5] == [400] * 5
    assert statuses[5] == 429


def test_rate_limit_counts_each_client_address_separately(client, monkeypatch):
    """按来源 IP 分开计数：一个地址超限，不影响别的地址。
    TestClient 的来源地址固定为 testclient，这里套一层 ASGI 包装，按测试专用请求头改写来源地址"""
    inner = client._transport.app

    async def with_client_ip(scope, receive, send):
        ip = dict(scope.get("headers", [])).get(b"x-test-client-ip")
        if scope["type"] == "http" and ip:
            scope = {**scope, "client": (ip.decode(), 50000)}
        await inner(scope, receive, send)
    monkeypatch.setattr(client._transport, "app", with_client_ip)

    body = {"username": "someone", "password": "password123", "invite_code": "NO-SUCH-CODE"}

    def post_from(ip):
        return client.post("/api/auth/register", json=body, headers={"X-Test-Client-IP": ip}).status_code
    assert [post_from("10.0.0.1") for _ in range(6)] == [400] * 5 + [429]
    assert post_from("10.0.0.2") == 400
    assert post_from("10.0.0.1") == 429


def test_quick_access_endpoints_are_rate_limited(client, make_user):
    """持有凭证后的 /api/access/* 每个接口 120 次/分钟/IP"""
    user = make_user()
    set_code(client, user, "clipboard")
    headers = quick_headers(client, f"{user.username}@mycode")
    statuses = [client.get("/api/access/items", headers=headers).status_code for _ in range(121)]
    assert statuses[:120] == [200] * 120
    assert statuses[120] == 429
