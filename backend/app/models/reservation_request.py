from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ReservationRequest(Base):
    """与预约在同一事务提交，记录成功请求，支持重试返回原结果。"""

    __tablename__ = "reservation_requests"
    __table_args__ = (
        UniqueConstraint("user_id", "request_id", name="uq_reservation_request_user_key"),
        {"comment": "预约创建幂等记录", "mysql_engine": "InnoDB"},
    )

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    request_id: Mapped[str] = mapped_column(String(80), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    reservation_id: Mapped[int | None] = mapped_column(ForeignKey("reservations.id"))
