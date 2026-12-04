"""FR-32 – FR-39: số liệu hiện tại, biểu đồ lịch sử, ngưỡng. Customer chỉ xem phòng của mình (BR-08, kiểm tra mỗi request)."""
import datetime as dt

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from common.db import engine
from common.errors import AppError
from common.security import CurrentUser, current_user, require_roles

from .. import cache, core_client, snapshots

router = APIRouter(prefix="/rooms", tags=["monitoring"])
TZ7 = dt.timezone(dt.timedelta(hours=7))
OFFLINE_FACTOR = 3          # offline = 3 × chu kỳ gửi (BR-11)


def _access(room_id: str, user: CurrentUser) -> tuple[str, dt.datetime | None]:
    """Trả (room_id chuẩn, mốc thời gian sớm nhất được xem). Operator/Admin: không giới hạn. Customer: từ ngày bắt đầu
    đơn thuê hiệu lực của họ (múi giờ UTC+7), để không xem được ảnh phòng thời người thuê trước (BR-08)."""
    room_id = snapshots.valid_room_id(room_id)               # UUID sai -> 404, không để lọt xuống SQL hay tên tệp
    if user.role != "CUSTOMER":
        return room_id, None
    acc = core_client.room_access(room_id, user.id)
    if not acc.get("allowed"):
        raise AppError(403, "NO_ACTIVE_RENTAL", "Bạn không có đơn thuê hiệu lực tại phòng này")
    since = acc.get("since")
    start = dt.datetime.combine(dt.date.fromisoformat(since), dt.time.min, tzinfo=TZ7) if since else None
    return room_id, start


def _authorize(room_id: str, user: CurrentUser) -> str:
    return _access(room_id, user)[0]


@router.get("/{room_id}/latest")
def latest(room_id: str, user: CurrentUser = Depends(current_user)):
    room_id = _authorize(room_id, user)
    snap = cache.get_snapshot(room_id)
    if snap is None:                                    # Redis trống: lấy từ DB
        with engine().connect() as c:
            r = c.execute(text("SELECT temperature,humidity,soil_moisture,recorded_at FROM sensor_readings WHERE room_id=:r "
                               "ORDER BY recorded_at DESC LIMIT 1"), {"r": room_id}).first()
        snap = {"temperature": None if r.temperature is None else float(r.temperature),
                "humidity": None if r.humidity is None else float(r.humidity),
                "soilMoisture": None if r.soil_moisture is None else float(r.soil_moisture),
                "recordedAt": r.recorded_at.isoformat()} if r else None
    with engine().connect() as c:
        d = c.execute(text("SELECT last_seen_at, interval_sec FROM devices WHERE room_id=:r AND type='SENSOR_NODE' AND status='ACTIVE'"),
                      {"r": room_id}).first()
    online = bool(d and d.last_seen_at and
                  (dt.datetime.now(dt.timezone.utc) - d.last_seen_at).total_seconds() <= OFFLINE_FACTOR * d.interval_sec)
    return {"snapshot": snap, "deviceOnline": online}


@router.get("/{room_id}/chart", summary="FR-35: biểu đồ số đo theo cửa sổ 5 phút")
def chart(room_id: str, hours: int = 24, includeSoil: bool = False, user: CurrentUser = Depends(current_user)):
    """Mỗi điểm là một cửa sổ 5 phút (UTC). temp/hum là null nếu cửa sổ đó không có giá trị tương ứng; n là số lần đo trong cửa sổ."""
    room_id = _authorize(room_id, user)
    with engine().connect() as c:
        rows = c.execute(text("""WITH climate AS (
                                   SELECT window_start, avg_temp, avg_hum, min_temp, max_temp, min_hum, max_hum, sample_count
                                   FROM sensor_aggregates
                                   WHERE room_id=:r AND window_start >= date_bin('5 minutes',
                                         now() - make_interval(hours => :h), TIMESTAMPTZ 'epoch')
                                 ), recent AS (
                                   SELECT date_bin('5 minutes', recorded_at, TIMESTAMPTZ 'epoch') AS window_start,
                                          avg(temperature) AS avg_temp, min(temperature) AS min_temp,
                                          max(temperature) AS max_temp, avg(humidity) AS avg_hum,
                                          min(humidity) AS min_hum, max(humidity) AS max_hum,
                                          count(*) AS sample_count,
                                          avg(soil_moisture) AS avg_soil, min(soil_moisture) AS min_soil,
                                          max(soil_moisture) AS max_soil, count(soil_moisture) AS soil_count
                                   FROM sensor_readings
                                   WHERE room_id=:r
                                     AND recorded_at >= date_bin('5 minutes',
                                         now() - make_interval(hours => LEAST(:h, 168)), TIMESTAMPTZ 'epoch')
                                   GROUP BY 1
                                 ), windows AS (
                                   SELECT *, false AS use_recent
                                   FROM climate
                                   UNION ALL
                                   SELECT window_start, avg_temp, avg_hum, min_temp, max_temp, min_hum, max_hum,
                                          sample_count, true AS use_recent
                                   FROM recent
                                 ), best AS (
                                   SELECT DISTINCT ON (window_start) *
                                   FROM windows
                                   ORDER BY window_start, sample_count DESC, use_recent
                                 )
                                 SELECT window_start, best.avg_temp, best.avg_hum, best.min_temp, best.max_temp,
                                        best.min_hum, best.max_hum, best.sample_count, avg_soil, min_soil, max_soil,
                                        COALESCE(soil_count, 0) AS soil_count
                                 FROM best LEFT JOIN recent USING (window_start)
                                 ORDER BY window_start"""), {"r": room_id, "h": max(1, min(hours, 24 * 30))})
        f = lambda v: None if v is None else float(v)       # noqa: E731
        return [{"t": r.window_start.isoformat(), "temp": f(r.avg_temp), "hum": f(r.avg_hum),
                 "tempMin": f(r.min_temp), "tempMax": f(r.max_temp), "humMin": f(r.min_hum), "humMax": f(r.max_hum),
                 "n": r.sample_count,
                 **({"soil": f(r.avg_soil), "soilMin": f(r.min_soil), "soilMax": f(r.max_soil),
                     "soilN": r.soil_count} if includeSoil else {})} for r in rows]


class ThresholdIn(BaseModel):
    tempMin: float = Field(ge=-40, le=85)
    tempMax: float = Field(ge=-40, le=85)
    humMin: float = Field(ge=0, le=100)
    humMax: float = Field(ge=0, le=100)
    consecutiveN: int = Field(default=3, ge=1, le=100)


DEFAULT_THRESHOLDS = {"tempMin": 20.0, "tempMax": 30.0, "humMin": 70.0, "humMax": 95.0, "consecutiveN": 3}      # khớp DEFAULT của room_thresholds


@router.get("/{room_id}/thresholds", summary="Ngưỡng hiện tại của phòng, kèm việc phòng đang trong đợt cảnh báo hay không")
def get_thresholds(room_id: str, _=Depends(require_roles("OPERATOR"))):
    """`configured=false`: phòng chưa có dòng ngưỡng (chưa có thiết bị nào và chưa ai đặt), trả giá trị mặc định và CHƯA có cảnh báo nào
    được đánh giá cho phòng này. Lưu ngưỡng (PUT) hoặc thêm thiết bị vào phòng thì cảnh báo bắt đầu hoạt động."""
    room_id = snapshots.valid_room_id(room_id)
    with engine().connect() as c:
        r = c.execute(text("SELECT temp_min,temp_max,hum_min,hum_max,consecutive_n,temp_alerting,hum_alerting "
                           "FROM room_thresholds WHERE room_id=:r"), {"r": room_id}).first()
    if r is None:
        return {**DEFAULT_THRESHOLDS, "configured": False, "alerting": {"temp": False, "hum": False}}
    return {"tempMin": float(r.temp_min), "tempMax": float(r.temp_max), "humMin": float(r.hum_min), "humMax": float(r.hum_max),
            "consecutiveN": r.consecutive_n, "configured": True, "alerting": {"temp": r.temp_alerting, "hum": r.hum_alerting}}


@router.put("/{room_id}/thresholds", summary="FR-38: Operator/Admin đặt ngưỡng")
def set_thresholds(room_id: str, b: ThresholdIn, _=Depends(require_roles("OPERATOR"))):
    room_id = snapshots.valid_room_id(room_id)
    if b.tempMin >= b.tempMax or b.humMin >= b.humMax:
        raise AppError(422, "INVALID_THRESHOLD", "Giá trị nhỏ nhất phải nhỏ hơn giá trị lớn nhất")
    with engine().begin() as c:
        # Đổi ngưỡng thì xóa bộ đếm và cờ cảnh báo: các lần đọc trước đó được đánh giá theo ngưỡng cũ, không còn ý nghĩa
        c.execute(text("""INSERT INTO room_thresholds(room_id,temp_min,temp_max,hum_min,hum_max,consecutive_n)
                          VALUES (:r,:a,:b,:c,:d,:n) ON CONFLICT (room_id) DO UPDATE SET temp_min=:a,temp_max=:b,
                          hum_min=:c,hum_max=:d,consecutive_n=:n,temp_breach_cnt=0,hum_breach_cnt=0,
                          temp_alerting=false,hum_alerting=false"""),
                  {"r": room_id, "a": b.tempMin, "b": b.tempMax, "c": b.humMin, "d": b.humMax, "n": b.consecutiveN})
    return {"ok": True}

_SNAP_Q = """SELECT s.id, s.image_path, s.size_bytes, s.captured_at
              FROM camera_snapshots s JOIN devices d ON d.id=s.device_id
              WHERE s.room_id=:r AND d.room_id=:r AND d.type='CAMERA' AND d.deleted_at IS NULL
                AND (CAST(:since AS timestamptz) IS NULL OR s.captured_at >= :since)
                AND (CAST(:slot AS integer) IS NULL OR d.camera_slot=:slot)"""


def _image(row) -> FileResponse:
    path = snapshots.abs_path(row.image_path)
    if not path.exists():
        raise AppError(404, "NO_SNAPSHOT", "Ảnh không còn trên máy chủ")
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store", "X-Captured-At": row.captured_at.isoformat(),
                                 "X-Snapshot-Id": str(row.id)})


@router.get("/{room_id}/camera/latest", responses={200: {"content": {"image/jpeg": {}}}})
def camera_latest(room_id: str, cameraSlot: int | None = Query(default=None, ge=1, le=2),
                  user: CurrentUser = Depends(require_roles("OPERATOR"))):
    room_id, since = _access(room_id, user)
    with engine().connect() as c:
        row = c.execute(text(_SNAP_Q + " ORDER BY s.captured_at DESC, s.created_at DESC, s.id DESC LIMIT 1"),
                        {"r": room_id, "since": since, "slot": cameraSlot}).first()
    if not row:
        raise AppError(404, "NO_SNAPSHOT", "Camera chưa có ảnh")
    return _image(row)


def _cycle_snapshot_params(room_id: str, cycle_id: str, user: CurrentUser) -> dict:
    room_id = snapshots.valid_room_id(room_id)
    cycle_id = snapshots.valid_uuid(cycle_id, "Đợt nuôi")
    if user.role != "CUSTOMER":
        raise AppError(403, "CUSTOMER_ONLY", "Chỉ khách thuê được xem ảnh theo khay")
    access = core_client.cycle_camera_access(room_id, cycle_id, user.id)
    if not access.get("allowed") or access.get("cameraSlot") not in (1, 2):
        raise AppError(403, "NO_ACTIVE_RENTAL", "Bạn không có quyền xem camera của khay này")
    since = dt.datetime.fromisoformat(access["since"])
    if since.tzinfo is None:
        raise AppError(503, "CAMERA_ACCESS_UNAVAILABLE", "Chưa xác định được thời điểm bắt đầu thuê")
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=snapshots.retention_hours())
    return {"r": room_id, "since": max(since, cutoff), "slot": access["cameraSlot"]}


_SNAP_ORDER = " ORDER BY s.captured_at DESC, s.created_at DESC, s.id DESC"


@router.get("/{room_id}/camera/cycles/{cycle_id}/latest", responses={200: {"content": {"image/jpeg": {}}}},
            summary="Mobile: ảnh mới nhất của khu vực khay đang thuê")
def cycle_camera_latest(room_id: str, cycle_id: str, user: CurrentUser = Depends(current_user)):
    params = _cycle_snapshot_params(room_id, cycle_id, user)
    with engine().connect() as c:
        row = c.execute(text(_SNAP_Q + _SNAP_ORDER + " LIMIT 1"), params).first()
    if not row:
        raise AppError(404, "NO_SNAPSHOT", "Camera chưa có ảnh")
    return _image(row)


def _snapshot_page(params: dict, page: int, limit: int) -> dict:
    params = {**params, "n": limit, "offset": (page - 1) * limit}
    with engine().connect() as c:
        total = c.execute(text("SELECT count(*) FROM (" + _SNAP_Q + ") x"), params).scalar_one()
        rows = c.execute(text(_SNAP_Q + _SNAP_ORDER + " LIMIT :n OFFSET :offset"), params)
        items = [{"id": str(r.id), "capturedAt": r.captured_at.isoformat(), "sizeBytes": r.size_bytes} for r in rows]
    return {"items": items, "page": page, "total": total, "totalPages": max(1, (total+limit-1)//limit),
            "retentionHours": snapshots.retention_hours()}


def _snapshot_by_id(params: dict, snapshot_id: str) -> FileResponse:
    params = {**params, "i": snapshots.valid_uuid(snapshot_id, "Ảnh")}
    with engine().connect() as c:
        row = c.execute(text(_SNAP_Q + " AND s.id=:i"), params).first()
    if not row:
        raise AppError(404, "NO_SNAPSHOT", "Ảnh không tồn tại")
    return _image(row)


@router.get("/{room_id}/camera/cycles/{cycle_id}/snapshots", summary="Mobile: lịch sử ảnh khu vực khay đang thuê")
def cycle_camera_history(room_id: str, cycle_id: str, page: int = Query(default=1, ge=1),
                         limit: int = Query(default=16, ge=1, le=100), user: CurrentUser = Depends(current_user)):
    return _snapshot_page(_cycle_snapshot_params(room_id, cycle_id, user), page, limit)


@router.get("/{room_id}/camera/cycles/{cycle_id}/snapshots/{snapshot_id}",
            responses={200: {"content": {"image/jpeg": {}}}})
def cycle_camera_snapshot(room_id: str, cycle_id: str, snapshot_id: str,
                          user: CurrentUser = Depends(current_user)):
    return _snapshot_by_id(_cycle_snapshot_params(room_id, cycle_id, user), snapshot_id)


@router.get("/{room_id}/camera/snapshots", summary="Lịch sử ảnh theo camera; phân trang 16 ảnh")
def camera_history(room_id: str, cameraSlot: int | None = Query(default=None, ge=1, le=2),
                   page: int = Query(default=1, ge=1), limit: int = Query(default=16, ge=1, le=100),
                   user: CurrentUser = Depends(require_roles("OPERATOR"))):
    room_id, since = _access(room_id, user)
    return _snapshot_page({"r": room_id, "since": since, "slot": cameraSlot}, page, limit)


@router.get("/{room_id}/camera/snapshots/{snapshot_id}", responses={200: {"content": {"image/jpeg": {}}}})
def camera_snapshot(room_id: str, snapshot_id: str, user: CurrentUser = Depends(require_roles("OPERATOR"))):
    room_id, since = _access(room_id, user)
    return _snapshot_by_id({"r": room_id, "since": since, "slot": None}, snapshot_id)
