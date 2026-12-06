"""路由权限总表：遍历 app.routes，逐个接口确认挡住了不该进来的凭证；以后新增的接口自动纳入检查

- 不带 token：除公开接口外一律 401
- 快速访问凭证：登录接口一律 401（快速访问凭证只能用于 /api/access/*）
- 登录凭证：/api/access/* 一律 401（快速访问接口只认快速访问凭证）
- 普通用户：/api/admin/* 一律 403

认证在依赖里先于请求体校验执行，所以路径参数填 1、不带请求体就能测到认证这一步。
"""
import re

from fastapi.routing import APIRoute

from app.main import app

from tests.helpers import quick_headers, set_code

# 不需要任何凭证的接口：健康检查、注册、登录、快速访问登录
PUBLIC = {
    ("GET", "/"),
    ("POST", "/api/auth/register"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/access/login"),
}

ROUTES = sorted(
    (method, route.path)
    for route in app.routes if isinstance(route, APIRoute)
    for method in route.methods
)
PROTECTED = [r for r in ROUTES if r not in PUBLIC]
QUICK_ROUTES = [r for r in PROTECTED if r[1].startswith("/api/access/")]
LOGIN_ROUTES = [r for r in PROTECTED if not r[1].startswith("/api/access/")]
ADMIN_ROUTES = [r for r in PROTECTED if r[1].startswith("/api/admin/")]


def _url(path):
    return re.sub(r"\{[^}]+\}", "1", path)


def _wrong_statuses(client, routes, expected, headers=None):
    """返回状态码不是 expected 的接口，便于失败时一次看到全部"""
    wrong = []
    for method, path in routes:
        status = client.request(method, _url(path), headers=headers).status_code
        if status != expected:
            wrong.append((method, path, status))
    return wrong


def test_route_table_covers_known_routes():
    """公开接口改名或删掉时，这里先报错，免得清单失效、下面的检查漏掉接口"""
    assert PUBLIC <= set(ROUTES)
    assert len(QUICK_ROUTES) >= 5 and len(ADMIN_ROUTES) >= 20


def test_every_protected_route_requires_token(client):
    assert _wrong_statuses(client, PROTECTED, 401) == []


def test_login_routes_reject_quick_access_token(client, make_user):
    user = make_user()
    set_code(client, user, "clipboard")
    headers = quick_headers(client, f"{user.username}@mycode")
    assert _wrong_statuses(client, LOGIN_ROUTES, 401, headers) == []


def test_quick_access_routes_reject_login_token(client, make_user):
    user = make_user()
    set_code(client, user, "clipboard")
    assert _wrong_statuses(client, QUICK_ROUTES, 401, user.headers) == []


def test_admin_routes_forbid_plain_user(client, make_user):
    user = make_user()
    assert _wrong_statuses(client, ADMIN_ROUTES, 403, user.headers) == []
