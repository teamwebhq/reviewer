"""The database tables. Tables arrive with the features that use them.

Forge-owned rows always carry a `forge` column so several forges can coexist later.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    """Naive UTC: SQLite stores datetimes without a zone, so we keep them naive everywhere."""
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued|running|done|failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    # Jobs sharing a concurrency key never run at the same time (e.g. one job per PR).
    concurrency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # A queued job with the same dedupe key is not enqueued twice.
    dedupe_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.current_timestamp()
    )

    __table_args__ = (
        Index("ix_jobs_status_run_after", "status", "run_after"),
        Index("ix_jobs_concurrency_key", "concurrency_key"),
        Index("ix_jobs_dedupe_key", "dedupe_key"),
    )


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"

    forge: Mapped[str] = mapped_column(String(32), primary_key=True)
    delivery_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PluginSetting(Base):
    """Values collected by the setup wizard (tokens, keys), encrypted at rest."""

    __tablename__ = "plugin_settings"

    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    plugin: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_encrypted: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReviewSettingsRow(Base):
    """Settings from the web UI: the defaults (scope "") or one repository's."""

    __tablename__ = "review_settings"

    scope: Mapped[str] = mapped_column(String(320), primary_key=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SkillRow(Base):
    __tablename__ = "skills"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    description: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    on_by_default: Mapped[bool]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    files: Mapped[list[SkillFileRow]] = relationship(
        lazy="selectin", cascade="all, delete-orphan", order_by="SkillFileRow.path"
    )


class SkillFileRow(Base):
    """A file next to a skill's SKILL.md."""

    __tablename__ = "skill_files"

    skill: Mapped[str] = mapped_column(ForeignKey("skills.name"), primary_key=True)
    path: Mapped[str] = mapped_column(String(255), primary_key=True)
    content: Mapped[bytes] = mapped_column(LargeBinary)


class ReviewRow(Base):
    """A finished review of one commit of a pull request."""

    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    forge: Mapped[str] = mapped_column(String(32))
    repo: Mapped[str] = mapped_column(String(255))
    number: Mapped[int] = mapped_column(Integer)
    head_sha: Mapped[str] = mapped_column(String(64))
    own_work: Mapped[bool] = mapped_column(default=False)  # only looked at our own commits
    summary: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    model: Mapped[str | None] = mapped_column(String(100))  # unknown for the oldest
    cost_usd: Mapped[float | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    findings: Mapped[list[FindingRow]] = relationship()

    __table_args__ = (Index("ix_reviews_pr", "forge", "repo", "number"),)


class PullRequestRow(Base):
    """What we did to a pull request by ourselves."""

    __tablename__ = "pull_requests"

    forge: Mapped[str] = mapped_column(String(32), primary_key=True)
    repo: Mapped[str] = mapped_column(String(255), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Our latest commit, if all that isn't ours below it was reviewed. The review of this commit
    # only has to look at what we did.
    covered_head: Mapped[str | None] = mapped_column(String(64))
    automatic_fixes: Mapped[int] = mapped_column(Integer, default=0)
    own_rounds: Mapped[int] = mapped_column(Integer, default=0)  # pushes in a row, unprompted
    conflict_tried_head: Mapped[str | None] = mapped_column(String(64))
    app_comment: Mapped[bool] = mapped_column(default=False)  # it has one, to keep up to date
    report_comment: Mapped[bool] = mapped_column(default=False)  # its report's address is posted
    # When the cleanup of pictures first saw it closed.
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EnvironmentRow(Base):
    """A repository's app, set up and ready to start, kept as a snapshot of a sandbox."""

    __tablename__ = "environments"

    forge: Mapped[str] = mapped_column(String(32), primary_key=True)
    repo: Mapped[str] = mapped_column(String(255), primary_key=True)
    snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    snapshot_key: Mapped[str | None] = mapped_column(String(64))
    commit: Mapped[str | None] = mapped_column(String(64))
    resources: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    # Our own attempt at the file that says how to run it: {state, text, url}.
    draft: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    built_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    build_seconds: Mapped[int | None]
    # The last build, if it failed. An older snapshot stays in use meanwhile.
    failed_key: Mapped[str | None] = mapped_column(String(64))
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class FindingRow(Base):
    __tablename__ = "findings"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    review_id: Mapped[int] = mapped_column(ForeignKey("reviews.id"), index=True)
    file: Mapped[str] = mapped_column(Text)
    line: Mapped[int] = mapped_column(Integer)
    end_line: Mapped[int | None]
    severity: Mapped[int] = mapped_column(Integer)
    confidence: Mapped[int] = mapped_column(Integer)
    category: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    proposed_fix: Mapped[str | None] = mapped_column(Text)
    # Where the forge put it. A reply arrives with the thread's id.
    comment_id: Mapped[str | None] = mapped_column(String(64))
    thread_id: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), default="open")  # open|dismissed|fixed
    dismissed_because: Mapped[str | None] = mapped_column(Text)
    fixed_in: Mapped[str | None] = mapped_column(String(64))
    # Its comment says that we are fixing it, and we haven't said yet what came of that.
    promised: Mapped[bool] = mapped_column(default=False)
    # Only for what isn't a finding, but which someone asked to fix all the same: something from
    # trying out the app, recognized by this, or a request in their own words (REQUEST).
    origin: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReportLinkRow(Base):
    """Where people find the report of a pull request. Whoever has the address can read it."""

    __tablename__ = "report_links"

    forge: Mapped[str] = mapped_column(String(32), primary_key=True)
    repo: Mapped[str] = mapped_column(String(255), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    token: Mapped[str] = mapped_column(String(64), unique=True)
    url: Mapped[str] = mapped_column(Text)


class ReportSectionRow(Base):
    """The latest version of one part of a report, and the commit it is about."""

    __tablename__ = "report_sections"

    forge: Mapped[str] = mapped_column(String(32), primary_key=True)
    repo: Mapped[str] = mapped_column(String(255), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    head_sha: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16))  # working|done|failed|skipped
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    cost_usd: Mapped[float | None]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ActivityRow(Base):
    """One thing the reviewer did on a pull request, in words for people."""

    __tablename__ = "activity"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    forge: Mapped[str] = mapped_column(String(32))
    repo: Mapped[str] = mapped_column(String(255))
    number: Mapped[int] = mapped_column(Integer)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    text: Mapped[str] = mapped_column(Text)

    __table_args__ = (Index("ix_activity_pr", "forge", "repo", "number"),)
