"""WebSocket：握手认证、只收自己的事件、禁用时断开、广播失败与关闭缓慢的连接、意外异常记日志"""
import asyncio
import logging
import time
import types

import pytest
from starlette.websockets import WebSocketDisconnect

from app.core import ws_manager as ws_module
from app.core.ws_manager import ConnectionManager
from app.models import UserRole

from tests.helpers import ws_connect


class _FakeSocket:
    """只实现 ConnectionManager 用到的 send_text / close"""

    def __init__(self, send_error=None, hang_on_close=False):
        self.send_error = send_error
        self.hang_on_close = hang_on_close
        self.sent = []
        self.closed_with = None

    async def send_text(self, text):
        if self.send_error:
            raise self.send_error
        self.sent.append(text)

    async def close(self, code=1000):
        if self.hang_on_close:
            await asyncio.sleep(60)
        self.closed_with = code


# ---------- 握手认证 ----------

def test_ws_accepts_valid_token_via_subprotocol(client, make_user):
    user = make_user()
    with ws_connect(client, user.token) as ws:
        assert ws.accepted_subprotocol == "clipsync.v1"
        ws.send_text('{"type":"ping"}')
        assert ws.receive_json() == {"type": "pong"}


@pytest.mark.parametrize("protocols", [None, ["clipsync.v1"], ["clipsync.v1", "bearer.garbage"]])
def test_ws_rejects_missing_or_bad_token(client, protocols):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", subprotocols=protocols) as ws:
            ws.receive_text()


def test_ws_token_in_query_rejected(client, make_user):
    user = make_user()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws?token={user.token}") as ws:
            ws.receive_text()


def test_ws_rejects_disabled_user(client, make_user):
    user = make_user(active=False)
    with pytest.raises(WebSocketDisconnect):
        with ws_connect(client, user.token) as ws:
            ws.receive_text()


# ---------- 推送与断开 ----------

def test_ws_receives_only_own_events(client, make_user):
    alice, bob = make_user(), make_user()
    with ws_connect(client, alice.token) as ws:
        client.put("/api/clipboard", json={"content": "bob text"}, headers=bob.headers)
        client.put("/api/clipboard", json={"content": "alice text"}, headers=alice.headers)
        msg = ws.receive_json()
        assert msg["type"] == "clipboard_updated"
        # 推送只带信号，不带正文
        assert "alice text" not in str(msg)


def test_ws_closed_when_user_disabled(client, make_user):
    superadmin = make_user(UserRole.SUPERADMIN)
    user = make_user()
    with ws_connect(client, user.token) as ws:
        resp = client.patch(f"/api/admin/users/{user.id}/status", json={"is_active": False},
                            headers=superadmin.headers)
        assert resp.status_code == 200
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()


def test_ws_registered_after_owner_disabled_is_closed(client, make_user, monkeypatch):
    """握手校验通过、登记连接之前用户被禁用（此时断开动作看不到这条连接）：登记后再确认一次，随即以 1008 关闭"""
    from app.api import ws as ws_api

    user = make_user(active=False)

    async def _stale_auth(_websocket):
        return ws_api._Peer(user_id=user.id)  # 模拟握手时用户还是启用的
    monkeypatch.setattr(ws_api, "_authenticate", _stale_auth)
    with pytest.raises(WebSocketDisconnect) as exc:
        with ws_connect(client, user.token) as ws:
            ws.receive_text()
    assert exc.value.code == 1008


# ---------- 连接管理器 ----------

def test_broadcast_closes_connection_that_failed_to_send():
    # 只摘掉不关闭的话，接收循环仍在回心跳，客户端以为连接正常、不会重连，之后再也收不到推送
    manager = ConnectionManager()
    live = _FakeSocket()
    dead = _FakeSocket(send_error=RuntimeError("broken pipe"))
    manager.register(1, live)
    manager.register(1, dead)

    asyncio.run(manager.broadcast_to_user(1, {"type": "clipboard_updated", "data": {}}))

    assert len(live.sent) == 1 and live.closed_with is None
    assert dead.closed_with is not None
    assert manager.active_connections[1] == {live}


def test_slow_close_does_not_block_disconnect_user(monkeypatch):
    monkeypatch.setattr(ws_module, "SEND_TIMEOUT_SECONDS", 0.05)
    manager = ConnectionManager()
    stuck = _FakeSocket(hang_on_close=True)
    manager.register(1, stuck)

    started = time.monotonic()
    asyncio.run(manager.disconnect_user(1))

    assert time.monotonic() - started < 2
    assert 1 not in manager.active_connections


# ---------- 意外异常记日志 ----------

def test_ws_unexpected_error_is_logged(client, make_user, monkeypatch, caplog):
    from app.api import ws as ws_api

    def boom(_text):
        raise RuntimeError("simulated: unexpected failure")
    monkeypatch.setattr(ws_api, "json", types.SimpleNamespace(loads=boom))
    user = make_user()
    with caplog.at_level(logging.ERROR):
        with ws_connect(client, user.token) as ws:
            ws.send_text('{"type":"ping"}')
            # 要在连接还开着时等：退出 with 会取消服务端任务，可能赶不上记日志
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not any(
                "WebSocket 连接异常" in r.getMessage() for r in caplog.records
            ):
                time.sleep(0.05)
    assert any("WebSocket 连接异常" in r.getMessage() for r in caplog.records)
