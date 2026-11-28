"""Tables for weekly blind trials and their shared reviewer readings."""

from sqlalchemy import JSON, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class BlindSchedule(Base):
    """A single row that serializes enrollment against the publication boundary."""

    __tablename__ = 'blind_schedule'

    id: Mapped[int] = mapped_column(primary_key=True)


class BlindWeek(Base):
    """A seven-day window whose actuals are shared by every trial enrolled into it."""

    __tablename__ = 'blind_weeks'

    week_start: Mapped[str] = mapped_column(String(10), primary_key=True)
    week_end: Mapped[str] = mapped_column(String(10))
    actuals: Mapped[list | None] = mapped_column(JSON, nullable=True)
    actuals_by: Mapped[int | None] = mapped_column(ForeignKey('accounts.id'), nullable=True)
    actuals_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    published_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    first_score_trial_id: Mapped[int | None] = mapped_column(nullable=True)


class BlindTrial(Base):
    """An enrollment whose parameters and pre-week training rows are locked at sign-up."""

    __tablename__ = 'blind_trials'

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(140))
    requested_week_start: Mapped[str] = mapped_column(String(10))
    week_start: Mapped[str] = mapped_column(ForeignKey('blind_weeks.week_start'), index=True)
    dataset_id: Mapped[int] = mapped_column(ForeignKey('datasets.id'), index=True)
    created_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    created_at: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), index=True)
    settings: Mapped[dict] = mapped_column(JSON)
    training: Mapped[list] = mapped_column(JSON)
    training_through: Mapped[str] = mapped_column(String(10))
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
