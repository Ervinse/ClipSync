"""文本栏目：增删改查、归属隔离、数量与大小上限、冲突检测、没有变化的保存、标题去首尾空格"""
from app.api import texts as texts_module

from tests.helpers import new_text, ws_connect


def test_text_crud(client, make_user):
    user = make_user()
    created = new_text(client, user, "hello", title="  标题  ")
    assert created["title"] == "标题" and created["version"] == 1 and created["access_code"] is None

    resp = client.put(f"/api/texts/{created['id']}", json={"title": "新标题", "content": "world"}, headers=user.headers)
    assert resp.status_code == 200 and resp.json()["version"] == 2

    listing = client.get("/api/texts", headers=user.headers).json()
    assert listing["total"] == 1 and listing["max_texts"] == 200
    assert listing["items"][0]["content"] == "world" and listing["items"][0]["title"] == "新标题"

    assert client.delete(f"/api/texts/{created['id']}", headers=user.headers).status_code == 204
    assert client.get(f"/api/texts/{created['id']}", headers=user.headers).status_code == 404


def test_update_keeps_omitted_fields(client, make_user):
    user = make_user()
    text_id = new_text(client, user, "正文", title="标题")["id"]

    only_title = client.put(f"/api/texts/{text_id}", json={"title": "新标题"}, headers=user.headers).json()
    assert only_title["title"] == "新标题" and only_title["content"] == "正文"

    only_content = client.put(f"/api/texts/{text_id}", json={"content": "新正文"}, headers=user.headers).json()
    assert only_content["title"] == "新标题" and only_content["content"] == "新正文"

    cleared = client.put(f"/api/texts/{text_id}", json={"title": "", "content": ""}, headers=user.headers).json()
    assert cleared["title"] == "" and cleared["content"] == ""


def test_title_optional_and_limited(client, make_user):
    user = make_user()
    assert client.post("/api/texts", json={"content": "x"}, headers=user.headers).json()["title"] == ""
    assert client.post("/api/texts", json={"title": "长" * 101, "content": "x"}, headers=user.headers).status_code == 422


def test_texts_isolated_between_users(client, make_user):
    owner, other = make_user(), make_user()
    text_id = new_text(client, owner, "private")["id"]
    assert client.get("/api/texts", headers=other.headers).json()["total"] == 0
    assert client.get(f"/api/texts/{text_id}", headers=other.headers).status_code == 404
    assert client.put(f"/api/texts/{text_id}", json={"content": "x"}, headers=other.headers).status_code == 404
    assert client.delete(f"/api/texts/{text_id}", headers=other.headers).status_code == 404
    assert client.get(f"/api/texts/{text_id}", headers=owner.headers).json()["content"] == "private"


def test_text_count_limit(client, make_user, monkeypatch):
    monkeypatch.setattr(texts_module, "MAX_TEXTS_PER_USER", 2)
    user = make_user()
    new_text(client, user)
    new_text(client, user)
    resp = client.post("/api/texts", json={"content": "3"}, headers=user.headers)
    assert resp.status_code == 400 and "2" in resp.json()["detail"]


def test_text_size_limit(client, make_user):
    user = make_user()
    big = "a" * (4 * 1024 * 1024 + 1)
    assert client.post("/api/texts", json={"content": big}, headers=user.headers).status_code == 422


def test_text_conflict_detection(client, make_user):
    user = make_user()
    text = new_text(client, user, "v1")
    ok = client.put(f"/api/texts/{text['id']}", json={"content": "a", "base_version": 1}, headers=user.headers)
    assert ok.status_code == 200
    stale = client.put(f"/api/texts/{text['id']}", json={"content": "b", "base_version": 1}, headers=user.headers)
    assert stale.status_code == 409
    # 不带 base_version 直接覆盖（对应前端冲突对话框的「仍然覆盖」）
    forced = client.put(f"/api/texts/{text['id']}", json={"content": "c"}, headers=user.headers)
    assert forced.status_code == 200 and forced.json()["version"] == 3


def test_text_events_broadcast(client, make_user):
    user = make_user()
    with client.websocket_connect("/ws", subprotocols=["clipsync.v1", f"bearer.{user.token}"]) as ws:
        text = new_text(client, user, "SECRET")
        msg = ws.receive_json()
        assert msg == {"type": "texts_changed", "data": {"id": text["id"]}}
        client.delete(f"/api/texts/{text['id']}", headers=user.headers)
        assert ws.receive_json()["type"] == "texts_changed"


# ---------- 没有变化的保存：不加版本号、不广播 ----------

def test_saving_unchanged_text_keeps_version_and_does_not_broadcast(client, make_user):
    user = make_user()
    text = new_text(client, user, "正文", title="标题")
    url = f"/api/texts/{text['id']}"
    with ws_connect(client, user.token) as ws:
        for body in ({}, {"content": "正文"}, {"title": "标题", "content": "正文", "base_version": 1}):
            resp = client.put(url, json=body, headers=user.headers)
            assert resp.status_code == 200 and resp.json()["version"] == 1 and resp.json()["content"] == "正文"
        # 另一台设备带旧版本号保存不会被误判为冲突
        assert client.put(url, json={"content": "新", "base_version": 1}, headers=user.headers).json()["version"] == 2
        # 没有广播过无变化的保存：第一条收到的是真正修改的那次
        assert ws.receive_json() == {"type": "texts_changed", "data": {"id": text["id"]}}
    assert client.get(url, headers=user.headers).json()["version"] == 2


def test_unchanged_text_save_still_checks_version(client, make_user):
    user = make_user()
    text = new_text(client, user, "v1")
    client.put(f"/api/texts/{text['id']}", json={"content": "v2"}, headers=user.headers)
    stale = client.put(f"/api/texts/{text['id']}", json={"content": "v2", "base_version": 1}, headers=user.headers)
    assert stale.status_code == 409


# ---------- 标题：先去首尾空格再校验长度 ----------

def test_title_with_surrounding_spaces_at_the_limit_is_accepted(client, make_user):
    user = make_user()
    padded = f"  {'字' * 100}  "
    created = client.post("/api/texts", json={"title": padded, "content": "x"}, headers=user.headers)
    assert created.status_code == 201 and created.json()["title"] == "字" * 100
    updated = client.put(f"/api/texts/{created.json()['id']}", json={"title": padded + " "}, headers=user.headers)
    assert updated.status_code == 200
    too_long = client.post("/api/texts", json={"title": "字" * 101}, headers=user.headers)
    assert too_long.status_code == 422
