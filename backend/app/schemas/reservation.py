from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

class ReservationCreateRequest(BaseModel):
    lab_id: int = Field(gt=0)
    equipment_id: int | None = Field(default=None, gt=0)
    date: str
    start_time: str
    end_time: str
    remark: str | None = None
    request_id: str | None = Field(default=None, min_length=1, max_length=80)

    @field_validator("date")
    @classmethod
    def normalize_date(cls, value: str) -> str:
        return date.fromisoformat(value).isoformat()

    @field_validator("start_time", "end_time")
    @classmethod
    def normalize_time(cls, value: str) -> str:
        return datetime.strptime(value, "%H:%M").strftime("%H:%M")

    @field_validator("remark")
    @classmethod
    def normalize_remark(cls, value: str | None) -> str | None:
        return (value.strip() or None) if value is not None else None

class ReservationResponse(BaseModel):
    id: int
    user_id: int
    user_name: str | None = None
    lab_id: int
    lab_name: str | None = None
    equipment_id: int | None = None
    equipment_name: str | None = None
    type: str | None = None
    date: str
    start_time: str
    end_time: str
    remark: str | None = None
    status: int

    model_config = ConfigDict(from_attributes=True)

class AuditReservationRequest(BaseModel):
    status: int  #  1 | 2
