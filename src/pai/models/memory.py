"""Legacy standalone SQLAlchemy stub for memory records. NOT the application's schema (that is pai/storage/models.py); only
scripts/setup_db.py refers to it.
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String
from sqlalchemy.ext.declarative import declarative_base

Base = declarative_base()


class Memory(Base):
    __tablename__ = "memory"
    id = Column(Integer, primary_key=True)
    content = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.now)
