"""Lịch sử ảnh camera: metadata trong PostgreSQL, file trên đĩa, tự xóa ảnh cũ, quyền xem theo ngày bắt đầu đơn thuê."""
import datetime as dt
import os
import time
import uuid

import pytest
from conftest import make_token
from sqlalchemy import text

NOW = dt.datetime.now(dt.timezone.utc)


def jpeg(tag: int) -> bytes:
    return b"\xff\xd8\xff\xe0" + bytes([tag]) * 50 + os.urandom(20)


@pytest.fixture(autouse=True)
def snap_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SNAPSHOT_DIR", str(tmp_path / "snaps"))
    monkeypatch.setenv("SNAPSHOT_RETENTION_HOURS", "24")
    return tmp_path / "snaps"


@pytest.fixture()
def camera(client, operator, room):
    r = client.post("/devices", json={"name": "cam", "type": "CAMERA", "roomId": room, "cameraSlot": 1}, headers=operator)
    return r.json()["apiKey"]


def upload(client, key, data, captured: dt.datetime | None = None):
    h = {"X-Device-Key": key, "Content-Type": "image/jpeg"}
    if captured is not None:
        h["X-Captured-At"] = captured.isoformat()
    return client.post("/iot/snapshot", content=data, headers=h)


def db_rows(db, sql="SELECT count(*) FROM camera_snapshots"):
    with db.connect() as c:
        return c.execute(text(sql)).scalar()


# ---------------------------------------------------------------- metadata
def test_metadata_row_matches_file(client, camera, room, db, snap_dir):
    data = jpeg(1)
    cap = NOW - dt.timedelta(minutes=2)
    r = upload(client, camera, data, cap)
    assert r.status_code == 202 and r.json()["capturedAt"] == cap.isoformat()
    with db.connect() as c:
        row = c.execute(text("SELECT * FROM camera_snapshots")).first()
    assert str(row.id) == r.json()["id"] and str(row.room_id) == room and row.size_bytes == len(data)
    assert row.image_path == f"{room}/{row.id}.jpg" and (snap_dir / row.image_path).read_bytes() == data
    assert abs((row.captured_at - cap).total_seconds()) < 1 and row.created_at > row.captured_at      # created_at = lúc nhận


def test_captured_at_defaults_to_now_and_is_validated(client, camera):
    assert upload(client, camera, jpeg(1)).status_code == 202
    for bad in (NOW + dt.timedelta(hours=1), NOW - dt.timedelta(days=30)):
        assert upload(client, camera, jpeg(2), bad).status_code == 422
    r = client.post("/iot/snapshot", content=jpeg(3), headers={"X-Device-Key": camera, "Content-Type": "image/jpeg",
                                                               "X-Captured-At": "yesterday"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_CAPTURED_AT"


def test_db_failure_leaves_no_orphan_file(client, camera, snap_dir, monkeypatch):
    from app import snapshots
    real = snapshots.engine

    class Boom:
        def begin(self):
            raise RuntimeError("DB down")
    monkeypatch.setattr(snapshots, "engine", lambda: Boom())
    with pytest.raises(RuntimeError):
        snapshots.store("00000000-0000-0000-0000-000000000000", str(uuid.uuid4()), jpeg(1), NOW)
    monkeypatch.setattr(snapshots, "engine", real)
    assert list(snap_dir.rglob("*.jpg")) == [] and list(snap_dir.rglob("*.tmp")) == []


# ---------------------------------------------------------------- đọc lịch sử
def test_latest_is_by_captured_time_not_arrival_order(client, camera, room, operator):
    upload(client, camera, jpeg(2), NOW - dt.timedelta(minutes=1))          # ảnh mới đến trước
    upload(client, camera, jpeg(1), NOW - dt.timedelta(minutes=30))         # ảnh cũ đến sau (mạng chậm)
    r = client.get(f"/rooms/{room}/camera/latest", headers=operator)
    assert r.content[4] == 2 and r.headers["x-snapshot-id"]


def test_history_listing_and_pagination(client, camera, room, operator):
    for i in range(5):
        upload(client, camera, jpeg(i), NOW - dt.timedelta(minutes=10 - i))
    r = client.get(f"/rooms/{room}/camera/snapshots?limit=2", headers=operator).json()
    assert len(r["items"]) == 2 and r["retentionHours"] == 24 and r["totalPages"] == 3
    assert r["items"][0]["capturedAt"] > r["items"][1]["capturedAt"] and r["items"][0]["sizeBytes"] > 0
    page2 = client.get(f"/rooms/{room}/camera/snapshots", params={"limit": 2, "page": 2}, headers=operator).json()
    assert len(page2["items"]) == 2 and page2["items"][0]["capturedAt"] < r["items"][-1]["capturedAt"]
    last = client.get(f"/rooms/{room}/camera/snapshots", params={"limit": 2, "page": 3}, headers=operator).json()
    assert len(last["items"]) == 1 and last["page"] == 3
    assert client.get(f"/rooms/{room}/camera/snapshots?limit=0", headers=operator).status_code == 422
    assert client.get(f"/rooms/{room}/camera/snapshots?limit=999", headers=operator).status_code == 422


def test_fetch_one_snapshot_by_id(client, camera, room, operator):
    sid = upload(client, camera, jpeg(7)).json()["id"]
    r = client.get(f"/rooms/{room}/camera/snapshots/{sid}", headers=operator)
    assert r.status_code == 200 and r.content[4] == 7 and r.headers["content-type"] == "image/jpeg"
    assert client.get(f"/rooms/{room}/camera/snapshots/{uuid.uuid4()}", headers=operator).status_code == 404
    assert client.get(f"/rooms/{room}/camera/snapshots/khong-phai-uuid", headers=operator).status_code == 404
    assert client.get(f"/rooms/{room}/camera/snapshots/{sid}").status_code == 401


def test_snapshot_of_another_room_not_reachable(client, camera, room, operator, core):
    sid = upload(client, camera, jpeg(1)).json()["id"]
    other = str(uuid.uuid4())
    core.rooms.add(other)
    assert client.get(f"/rooms/{other}/camera/snapshots/{sid}", headers=operator).status_code == 404   # id đúng nhưng sai phòng


def test_file_missing_on_disk_returns_404_not_500(client, camera, room, operator, snap_dir):
    upload(client, camera, jpeg(1))
    for f in snap_dir.rglob("*.jpg"):
        f.unlink()
    r = client.get(f"/rooms/{room}/camera/latest", headers=operator)
    assert r.status_code == 404 and r.json()["error"]["code"] == "NO_SNAPSHOT"


def test_path_in_db_cannot_escape_snapshot_dir(client, camera, room, operator, db, snap_dir):
    sid = upload(client, camera, jpeg(1)).json()["id"]
    secret = snap_dir.parent / "secret.jpg"
    secret.write_bytes(jpeg(9))
    with db.begin() as c:
        c.execute(text("UPDATE camera_snapshots SET image_path='../secret.jpg' WHERE id=:i"), {"i": sid})
    assert client.get(f"/rooms/{room}/camera/snapshots/{sid}", headers=operator).status_code == 404


# ---------------------------------------------------------------- quyền xem lịch sử (BR-08)
def test_customer_history_requires_matching_cycle_slot_and_time(client, camera, room, operator, monkeypatch):
    from app import core_client

    uid, cycle_id = str(uuid.uuid4()), str(uuid.uuid4())
    h = make_token("CUSTOMER", uid)
    monkeypatch.setenv("SNAPSHOT_RETENTION_HOURS", "1")
    cutoff = NOW - dt.timedelta(minutes=30)
    access = {"allowed": True, "cameraSlot": 1, "since": cutoff.isoformat()}

    def check_access(room_id, cycle, customer_id):
        return access if (room_id, cycle, customer_id) == (room, cycle_id, uid) else {"allowed": False}

    monkeypatch.setattr(core_client, "cycle_camera_access", check_access)
    other_camera = client.post("/devices", json={"name": "cam2", "type": "CAMERA",
                               "roomId": room, "cameraSlot": 2}, headers=operator).json()["apiKey"]
    before = upload(client, camera, jpeg(1), NOW - dt.timedelta(minutes=45)).json()["id"]
    expired = upload(client, camera, jpeg(2), NOW - dt.timedelta(minutes=90)).json()["id"]
    older = upload(client, camera, jpeg(3), NOW - dt.timedelta(minutes=15)).json()["id"]
    latest = upload(client, camera, jpeg(4), NOW - dt.timedelta(minutes=5)).json()["id"]
    other = upload(client, other_camera, jpeg(5)).json()["id"]

    base = f"/rooms/{room}/camera/cycles/{cycle_id}"
    first = client.get(f"{base}/snapshots?limit=1", headers=h).json()
    assert first["totalPages"] == 2 and first["retentionHours"] == 1
    assert [item["id"] for item in first["items"]] == [latest]
    assert client.get(f"{base}/snapshots?limit=1&page=2", headers=h).json()["items"][0]["id"] == older
    assert client.get(f"{base}/latest", headers=h).content[4] == 4
    assert client.get(f"{base}/snapshots/{older}", headers=h).content[4] == 3
    for sid in (before, expired, other):
        assert client.get(f"{base}/snapshots/{sid}", headers=h).status_code == 404

    access["since"] = (NOW - dt.timedelta(hours=2)).isoformat()
    assert client.get(f"{base}/snapshots/{expired}", headers=h).status_code == 404
    assert client.get(f"/rooms/{room}/camera/snapshots/{other}", headers=h).status_code == 403
    assert client.get(f"{base}/snapshots", headers=make_token("CUSTOMER")).status_code == 403
    access["allowed"] = False
    assert client.get(f"{base}/snapshots/{older}", headers=h).status_code == 403


# ---------------------------------------------------------------- tự xóa ảnh cũ
def test_purge_removes_expired_rows_and_files_only(client, camera, room, snap_dir, db, monkeypatch):
    from app import snapshots
    old = upload(client, camera, jpeg(1), NOW - dt.timedelta(hours=30)).json()["id"]
    new = upload(client, camera, jpeg(2), NOW - dt.timedelta(hours=1)).json()["id"]
    r = snapshots.purge_old()
    assert r["deleted"] == 1 and r["files_removed"] == 1
    with db.connect() as c:
        ids = {str(i[0]) for i in c.execute(text("SELECT id FROM camera_snapshots"))}
    assert ids == {new} and [p.stem for p in snap_dir.rglob("*.jpg")] == [new] and old not in ids
    monkeypatch.setenv("SNAPSHOT_RETENTION_HOURS", "0.5")                     # chỉnh được bằng biến môi trường
    assert snapshots.purge_old()["deleted"] == 1 and db_rows(db) == 0
    assert not snap_dir.exists() or list(snap_dir.iterdir()) == []            # thư mục phòng rỗng cũng được dọn


def test_purge_removes_old_orphan_files_but_keeps_fresh_ones(client, camera, room, snap_dir, db):
    from app import snapshots
    upload(client, camera, jpeg(1))
    room_dir = snap_dir / room
    stale, fresh = room_dir / f"{uuid.uuid4()}.jpg", room_dir / f"{uuid.uuid4()}.jpg"
    stale.write_bytes(jpeg(5))
    fresh.write_bytes(jpeg(6))
    os.utime(stale, (time.time() - 7200, time.time() - 7200))                 # mồ côi cũ hơn 1 giờ
    r = snapshots.purge_old()
    assert r["orphans_removed"] == 1 and not stale.exists() and fresh.exists()   # file mới có thể đang được ghi dở, giữ lại
    assert db_rows(db) == 1


def test_purge_is_idempotent_and_survives_missing_file(client, camera, snap_dir, db):
    from app import snapshots
    upload(client, camera, jpeg(1), NOW - dt.timedelta(hours=48))
    for f in snap_dir.rglob("*.jpg"):
        f.unlink()                                                            # file đã mất trước khi job chạy
    assert snapshots.purge_old()["deleted"] == 1
    assert snapshots.purge_old() == {"deleted": 0, "files_removed": 0, "orphans_removed": 0}
