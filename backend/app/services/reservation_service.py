import asyncio
import hashlib
import json

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from datetime import datetime

from app.common.exceptions import BusinessException
from app.common.response import PageResponse
from app.database import SessionLocal
from app.models.equipment import Equipment
from app.models.lab import Lab
from app.models.reservation import Reservation
from app.models.reservation_request import ReservationRequest
from app.models.user import User
from app.schemas.reservation import ReservationCreateRequest, ReservationResponse

def get_reservation_page_list(
    db: Session,
    current_user: User,
    page: int,
    page_size: int,
    status: int | None = None,
):
    """查询预约的记录"""
    query = db.query(Reservation)
    if current_user.role != "admin":
        query = query.filter(Reservation.user_id == current_user.id)
    if status is not None:
        query = query.filter(Reservation.status == status)
    total = query.count()
    items = (
        query.order_by(Reservation.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    result = []
    for item in items:
        res = ReservationResponse.model_validate(item)
        res.user_name = item.user.name if item.user else None
        res.lab_name = item.lab.name if item.lab else None
        res.equipment_name = item.equipment.name if item.equipment else None
        res.type = "设备" if item.equipment_id else "实验室"
        result.append(res)

    return PageResponse(list=result, total=total)

def cancel_reservation(db: Session, current_user: User, reservation_id: int):
    """学生取消预约"""
    user_id = current_user.id
    try:
        item = db.query(Reservation).filter(
            Reservation.id == reservation_id
        ).populate_existing().with_for_update().first()
        if not item:
            raise BusinessException(message="预约记录不存在")
        if item.user_id != user_id:
            raise BusinessException(message="无权限", code=403)
        if item.status not in (0, 3):
            raise BusinessException(message="当前状态无法取消")
        # 重试取消已取消的记录，仍视为成功。
        item.status = 3
        db.commit()
    except Exception:
        db.rollback()
        raise

def audit_reservation(db: Session, reservation_id: int, status: int):
    """管理员审核预约"""
    if status not in [1, 2]:
        raise BusinessException(message="审核状态错误")
    try:
        item = db.query(Reservation).filter(
            Reservation.id == reservation_id
        ).populate_existing().with_for_update().first()
        if not item:
            raise BusinessException(message="预约记录不存在")
        if item.status not in (0, status):
            raise BusinessException(message="当前状态不支持审核")
        item.status = status
        db.commit()
    except Exception:
        db.rollback()
        raise



def _reservation_result(item: Reservation) -> dict:
    return {
        "reservation_id": item.id,
        "status": item.status,
        "lab_id": item.lab_id,
        "equipment_id": item.equipment_id,
        "date": item.date,
        "start_time": item.start_time,
        "end_time": item.end_time,
    }


def create_reservation(db: Session, current_user: User, data: ReservationCreateRequest):
    """请求占位、资源锁、冲突检查、预约和幂等记录在同一事务提交。"""
    user_id = current_user.id
    try:
        data = ReservationCreateRequest.model_validate(data, from_attributes=True)
        payload_hash = hashlib.sha256(json.dumps(
            data.model_dump(exclude={"request_id"}), sort_keys=True, ensure_ascii=False
        ).encode("utf-8")).hexdigest()
        operation = None
        if data.request_id:
            operation = ReservationRequest(
                user_id=user_id, request_id=data.request_id, payload_hash=payload_hash
            )
            db.add(operation)
            try:
                # 唯一约束协调不同进程中的同一请求，失败事务不会留下占位。
                db.flush()
            except IntegrityError:
                db.rollback()
                operation = db.query(ReservationRequest).filter(
                    ReservationRequest.user_id == user_id,
                    ReservationRequest.request_id == data.request_id,
                ).with_for_update().first()
                if operation is None:
                    raise
                if operation.payload_hash != payload_hash:
                    raise BusinessException(message="同一请求ID不能用于不同的预约参数", code=409)
                item = db.get(Reservation, operation.reservation_id)
                if item is None:
                    raise BusinessException(message="预约结果不存在，请联系管理员", code=409)
                result = _reservation_result(item)
                db.commit()
                return result

        item = _create_locked_reservation(db, user_id, data)
        db.flush()
        if operation is not None:
            operation.reservation_id = item.id
        result = _reservation_result(item)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def _create_locked_reservation(
    db: Session, user_id: int, data: ReservationCreateRequest
) -> Reservation:
    # 统一先锁实验室、后锁设备。同一实验室内的创建串行化，避免锁顺序相反。
    lab = db.query(Lab).filter(Lab.id == data.lab_id).populate_existing().with_for_update().first()
    if not lab:
        raise BusinessException(message="实验室不存在")
    now = datetime.now()
    current_date = now.strftime("%Y-%m-%d")
    current_time = now.strftime("%H:%M")
    if data.date < current_date:
        raise BusinessException(message="预约日期不能小于当前的日期")
    if data.end_time <= data.start_time:
        raise BusinessException(message="预约的结束时间必须晚于开始时间")
    if data.date == current_date and data.start_time < current_time:
        raise BusinessException(message="预约开始时间不能小于当前的时间")
    if lab.status != 1:
        raise BusinessException(message="实验室已关闭")
    if lab.open_time and data.start_time < lab.open_time:
        raise BusinessException(message="预约时间不能早于实验室的开放时间")
    if lab.close_time and data.end_time > lab.close_time:
        raise BusinessException(message="预约时间不能晚于实验室的关闭时间")

    # equipment_id 不为空 则表示这次是预约的实验室设备
    if data.equipment_id:
        equipment = (
            db.query(Equipment).filter(Equipment.id == data.equipment_id)
            .populate_existing().with_for_update().first()
        )
        if not equipment:
            raise BusinessException(message="实验室设备不存在")
        if equipment.lab_id != data.lab_id:
            raise BusinessException(message="设备不属于当前实验室")
        if equipment.status != 1:
            raise BusinessException(message="实验室设备正在维修")

    # 实验室或者设备是否是可预约的状态
    query = db.query(Reservation).filter(
        Reservation.lab_id == data.lab_id,
        Reservation.date == data.date,
        Reservation.status.in_([0, 1]),  # 0表示待审核  1已通过
        Reservation.start_time < data.end_time,
        Reservation.end_time > data.start_time,
    )
    if data.equipment_id:
        query = query.filter(
            Reservation.equipment_id == data.equipment_id
        )  # 预约实验室设备
    else:
        query = query.filter(Reservation.equipment_id.is_(None))  # 只预约实验室
    # 锁定读获取最新已提交结果，避免 MySQL 可重复读事务中的旧快照。
    res = query.populate_existing().with_for_update().first()
    if res:
        # 兼容未携带请求ID的旧客户端，只复用本人完全相同的有效预约。
        if (not data.request_id and res.user_id == user_id
                and res.start_time == data.start_time and res.end_time == data.end_time
                and (res.remark or "") == (data.remark or "")):
            return res
        raise BusinessException(message="该时段已预约")

    reservation_model = Reservation(
        user_id=user_id,
        lab_id=data.lab_id,
        equipment_id=data.equipment_id,
        date=data.date,
        start_time=data.start_time,
        end_time=data.end_time,
        remark=data.remark,
        status=0,
    )
    db.add(reservation_model)
    return reservation_model


def expire_pending_reservations():
    with SessionLocal.begin() as db:
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        now_time = now.strftime("%H:%M")
        # 单条条件更新，避免扫描出的旧对象覆盖刚完成的审核或取消结果。
        db.query(Reservation).filter(
            Reservation.status == 0,
            or_(Reservation.date < today, and_(
                Reservation.date == today, Reservation.end_time <= now_time
            )),
        ).update({Reservation.status: 3}, synchronize_session=False)

async def run_expire_scan():
    while True:
        await asyncio.to_thread(expire_pending_reservations)
        await asyncio.sleep(60)
