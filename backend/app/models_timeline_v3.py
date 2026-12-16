"""Non-destructive multi-track timeline (KNIFE-12) ORM models.

Three tables, one responsibility each:

1. ``TimelineCut`` - a *named* edit version within a project (e.g.
   ``rough_cut``, ``directors_cut``). ``version`` is the document revision
   used for optimistic locking: every clip/cut mutation bumps it.
2. ``TimelineClip`` - one non-destructive segment reference on one track.
   Clips store opaque source references (media/shot/clip identity plus the
   source revision they were cut from) and in/out points in milliseconds;
   they never copy or mutate source media files.
3. ``TimelinePin`` - an immutable export-pinning snapshot: the full cut
   content at pin time plus a SHA-256 digest over its canonical JSON. Pins
   are write-once (the service exposes no update/delete for them) and are
   the contract KNIFE-14 studio assembly/export must consume, so re-running
   an export locks the exact segment versions and in/out points even if the
   live cut keeps being edited afterwards.

Clean-room note: this module implements the local project's own timeline
concept (ARCREEL_GAP_MATRIX #11/#12, NEW_REQUIRED); no external editor
format is mirrored and no CapCut/Jianying/DaVinci exchange is claimed
(DEPENDENCY_GRAPH section 4 defers those).

``project_id`` is ``drama_projects.id``, the unified project key used by
Canvas / MCP / DramaAsset / DramaEpisode.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

TRACK_KINDS = ("video", "audio", "music", "subtitle")


class TimelineCut(Base):
    """One named edit version of a project's timeline."""

    __tablename__ = "timeline_v3_cuts"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_timeline_cut_project_name"),
        CheckConstraint("version >= 1", name="ck_timeline_cut_version_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("drama_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Stable slug identifier (rough_cut / directors_cut); display prose is title.
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    clips: Mapped[list["TimelineClip"]] = relationship(
        back_populates="cut", cascade="all, delete-orphan", order_by="TimelineClip.id"
    )
    pins: Mapped[list["TimelinePin"]] = relationship(back_populates="cut", order_by="TimelinePin.id")


class TimelineClip(Base):
    """One non-destructive segment on one track of a cut."""

    __tablename__ = "timeline_v3_clips"
    __table_args__ = (
        CheckConstraint(
            "track_kind IN ('video', 'audio', 'music', 'subtitle')",
            name="ck_timeline_clip_track_kind",
        ),
        CheckConstraint("track_index >= 1", name="ck_timeline_clip_track_index_positive"),
        CheckConstraint("source_in_ms >= 0", name="ck_timeline_clip_source_in_nonnegative"),
        CheckConstraint(
            "source_out_ms > source_in_ms", name="ck_timeline_clip_source_range_positive"
        ),
        CheckConstraint("timeline_start_ms >= 0", name="ck_timeline_clip_start_nonnegative"),
        CheckConstraint("transition_duration_ms >= 0", name="ck_timeline_clip_transition_nonnegative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cut_id: Mapped[int] = mapped_column(
        ForeignKey("timeline_v3_cuts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    track_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # 1-based index within the kind: video:1/video:2, audio:1, ...
    track_index: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # Opaque non-destructive source references. At least one must be set
    # (enforced by the service). The timeline never opens or writes these.
    media_ref: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    shot_ref: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    clip_ref: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    # Revision/version of the referenced source at cut time (shot version,
    # asset revision, content hash, ...). Captured into pins verbatim.
    source_version: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    source_in_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    source_out_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    timeline_start_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    transition: Mapped[str] = mapped_column(String(32), nullable=False, default="cut")
    transition_duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    label: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Free-form per-kind extras (subtitle text/style, audio gain, ...).
    properties: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    cut: Mapped["TimelineCut"] = relationship(back_populates="clips")

    @property
    def duration_ms(self) -> int:
        return int(self.source_out_ms) - int(self.source_in_ms)

    @property
    def timeline_end_ms(self) -> int:
        return int(self.timeline_start_ms) + self.duration_ms


class TimelinePin(Base):
    """Immutable pinned manifest of one cut revision, for export reproduction."""

    __tablename__ = "timeline_v3_pins"
    __table_args__ = (
        CheckConstraint("cut_version >= 1", name="ck_timeline_pin_cut_version_positive"),
        CheckConstraint("length(digest) = 64", name="ck_timeline_pin_digest_sha256"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("drama_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    cut_id: Mapped[int] = mapped_column(
        ForeignKey("timeline_v3_cuts.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    # Denormalized at pin time so the manifest stays self-describing even if
    # cut metadata columns are later renamed in application code.
    cut_name: Mapped[str] = mapped_column(String(64), nullable=False)
    cut_version: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    manifest: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    digest: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    cut: Mapped["TimelineCut"] = relationship(back_populates="pins")


__all__ = ["TRACK_KINDS", "TimelineClip", "TimelineCut", "TimelinePin"]
