"""Project Memory (KNIFE-13, 精選縮減版) ORM models.

Only three durable memory kinds are stored here:

1. Character Bible - per-project character anchors/traits/costume/invariants.
2. Episode Recap - per-episode structured story state for later episodes.
3. Relationship Lock - pairwise relationship/addressing rules per project.

Deliberately out of scope (deferred, see docs/architecture-upgrade/
DEPENDENCY_GRAPH.md section 4): scene coordinates and gaze/eyeline
dimensions (KNIFE-15), any second Agent Runtime or Canvas (roadmap iron
rule), and touching Character Identity metadata. A bible row may point at a
DramaAsset by id, but this module never writes ``DramaAsset.params`` -
``services/drama/character_identity.py`` remains the only writer of identity
metadata (COMPONENT_OWNERSHIP section 2/3).

``project_id`` is the unified project key already used across studio/drama:
``drama_projects.id`` (Canvas documents, MCP ``allowed_project_ids``,
``DramaAsset.project_id`` and ``DramaEpisode.project_id`` all reference it).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class CharacterBible(Base):
    """One character's durable bible entry within a project (versioned)."""

    __tablename__ = "project_character_bibles"
    __table_args__ = (
        UniqueConstraint("project_id", "character_key", name="uq_character_bible_project_key"),
        CheckConstraint("version >= 1", name="ck_character_bible_version_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("drama_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Stable identifier shared with RelationshipLock keys and caller-supplied
    # character references; display prose lives in display_name.
    character_key: Mapped[str] = mapped_column(String(64), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    # {anchor_name: description} e.g. {"face": "...", "hair": "..."}.
    appearance_anchors: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    personality_traits: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    default_costume: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Non-negotiable constraints that later generation must not violate.
    invariants: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Optional link to a drama character asset in the same project. Reference
    # only: identity metadata itself is owned by character_identity service.
    drama_asset_id: Mapped[int | None] = mapped_column(
        ForeignKey("drama_assets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    revisions: Mapped[list["CharacterBibleRevision"]] = relationship(
        back_populates="bible", cascade="all, delete-orphan", order_by="CharacterBibleRevision.version"
    )


class CharacterBibleRevision(Base):
    """Append-only snapshot of a CharacterBible row at each version."""

    __tablename__ = "project_character_bible_revisions"
    __table_args__ = (
        UniqueConstraint("bible_id", "version", name="uq_character_bible_revision_version"),
        CheckConstraint("version >= 1", name="ck_character_bible_revision_version_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bible_id: Mapped[int] = mapped_column(
        ForeignKey("project_character_bibles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    change_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    bible: Mapped["CharacterBible"] = relationship(back_populates="revisions")


class EpisodeRecap(Base):
    """Structured recap/story-state for one episode number within a project."""

    __tablename__ = "project_episode_recaps"
    __table_args__ = (
        UniqueConstraint("project_id", "episode_no", name="uq_episode_recap_project_episode"),
        CheckConstraint("episode_no >= 1", name="ck_episode_recap_episode_no_positive"),
        CheckConstraint("version >= 1", name="ck_episode_recap_version_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("drama_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    episode_no: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    key_events: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # Unresolved foreshadowing threads carried into later episodes.
    open_threads: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # Free-form structured story state (factions, locations, crosses, ...).
    story_state: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    drama_episode_id: Mapped[int | None] = mapped_column(
        ForeignKey("drama_episodes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RelationshipLock(Base):
    """Pairwise relationship/addressing lock; the key pair is stored canonically sorted."""

    __tablename__ = "project_relationship_locks"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "character_a_key", "character_b_key", name="uq_relationship_lock_project_pair"
        ),
        # No "a_key < b_key" check constraint: text ordering differs between
        # SQLite (binary) and PostgreSQL collations. Canonical ordering is
        # enforced by the service (sorted pair) plus this unique constraint.
        CheckConstraint("version >= 1", name="ck_relationship_lock_version_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("drama_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Canonically ordered (character_a_key < character_b_key) so (A, B) and
    # (B, A) are the same lock and can never drift into two rows.
    character_a_key: Mapped[str] = mapped_column(String(64), nullable=False)
    character_b_key: Mapped[str] = mapped_column(String(64), nullable=False)
    relation_status: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    # {character_key: how that character addresses the other}, keys subset of the pair.
    address_rules: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    evolution_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


__all__ = [
    "CharacterBible",
    "CharacterBibleRevision",
    "EpisodeRecap",
    "RelationshipLock",
]
