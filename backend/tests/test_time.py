"""时间处理：入库前截掉小数秒、时区换算与超出可表示范围"""
from datetime import datetime

import pytest

from app.core.timeutil import to_naive_utc, utcnow
from app.models import UserRole


# ---------- 小数秒入库前截掉 ----------

def test_utcnow_and_to_naive_utc_drop_fractional_seconds():
    assert utcnow().microsecond == 0
    assert to_naive_utc(datetime(2030, 1, 1, 0, 0, 0, 600000)) == datetime(2030, 1, 1, 0, 0, 0)
    assert to_naive_utc(datetime.fromisoformat("2030-01-01T08:00:00.999+08:00")) == datetime(2030, 1, 1, 0, 0, 0)


def test_invite_expiry_with_fractional_seconds_is_truncated_not_rounded_up(client, make_user):
    """9999-12-31 23:59:59.6 被 MySQL 四舍五入进位到 10000 年会报错（500）：小数秒入库前截掉"""
    admin = make_user(UserRole.ADMIN)
    far = client.post("/api/admin/invite-batches", json={"expires_at": "9999-12-31T23:59:59.6"}, headers=admin.headers)
    assert far.status_code == 200
    assert far.json()["codes"][0]["expires_at"].startswith("9999-12-31T23:59:59")
    soon = client.post("/api/admin/invite-batches", json={"expires_at": "2030-01-01T00:00:00.6Z"}, headers=admin.headers)
    assert soon.status_code == 200
    assert soon.json()["codes"][0]["expires_at"].startswith("2030-01-01T00:00:00")


# ---------- 极端时区 ----------

@pytest.mark.parametrize("value", ["9999-12-31T23:59:59-05:00", "0001-01-01T00:00:00+05:00"])
def test_out_of_range_expiry_is_400_not_500(client, make_user, value):
    user, admin = make_user(), make_user(UserRole.ADMIN)
    body = {"target_type": "clipboard", "code": "mycode", "expires_at": value}
    assert client.put("/api/access-codes", json=body, headers=user.headers).status_code == 400
    resp = client.post("/api/admin/invite-batches", json={"expires_at": value}, headers=admin.headers)
    assert resp.status_code == 400


def test_to_naive_utc_converts_and_rejects_overflow():
    assert to_naive_utc(datetime.fromisoformat("2030-01-01T08:00:00+08:00")) == datetime(2030, 1, 1, 0, 0, 0)
    assert to_naive_utc(None) is None
    naive = datetime(2030, 1, 1, 8, 0, 0)
    assert to_naive_utc(naive) == naive
    with pytest.raises(ValueError):
        to_naive_utc(datetime.fromisoformat("9999-12-31T23:59:59-05:00"))
