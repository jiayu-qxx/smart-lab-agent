from datetime import datetime
from sqlalchemy.orm import sessionmaker,DeclarativeBase,Mapped,mapped_column
from sqlalchemy import create_engine,DateTime
from app.config import settings


engine=create_engine(settings.DATABASE_URL)

SessionLocal=sessionmaker(bind=engine,autoflush=False)

def get_db():
    db=SessionLocal()
    try:
        yield db
    finally:
        db.close()

class Base(DeclarativeBase):
    id:Mapped[int]=mapped_column(
        primary_key=True,autoincrement=True,comment="主键id",sort_order=-1
    )
    create_time:Mapped[datetime]=mapped_column(
        DateTime,default=datetime.now,comment="创建时间",sort_order=1
    )
    update_time:Mapped[datetime]=mapped_column(
        DateTime,default=datetime.now,onupdate=datetime.now,comment="更新时间",sort_order=2
    )
