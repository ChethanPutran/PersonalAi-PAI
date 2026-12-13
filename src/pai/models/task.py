"""Legacy standalone SQLAlchemy stub for tasks. NOT the application's schema (that is pai/storage/models.py); only
scripts/setup_db.py refers to it.
"""

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, String

from pai.models.user import Base


class Task(Base):
    __tablename__ = "tasks"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    goal = Column(String)
    plan = Column(JSON)
    status = Column(String, default="pending")
    created_at = Column(DateTime)
    completed_at = Column(DateTime, nullable=True)
