import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Integer, String, Text, UniqueConstraint, create_engine, select, update, delete, exists
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from engine.agents.base import AgentResult
from engine.events import RuntimeEvent


class Base(DeclarativeBase):
    pass


class WorkflowDefinitionRecord(Base):
    __tablename__ = "workflow_definitions"

    name: Mapped[str] = mapped_column(String(255), primary_key=True)
    definition_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WorkflowDefinitionVersionRecord(Base):
    __tablename__ = "workflow_definition_versions"

    name: Mapped[str] = mapped_column(String(255), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[str | None] = mapped_column(String(255), index=True)
    definition_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WorkflowExecutionRecord(Base):
    __tablename__ = "workflow_executions"

    execution_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    workflow_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    workflow_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    owner_id: Mapped[str | None] = mapped_column(String(255), index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    task: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    definition_json: Mapped[str] = mapped_column(Text, nullable=False)
    results_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    error: Mapped[str | None] = mapped_column(Text)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkflowExecutionLeaseRecord(Base):
    __tablename__ = "workflow_execution_leases"

    execution_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    worker_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)




class WorkflowAgentSlotRecord(Base):
    __tablename__ = "workflow_agent_slots"

    slot_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    execution_id: Mapped[str | None] = mapped_column(String(36), index=True)
    agent_id: Mapped[str | None] = mapped_column(String(255))
    worker_id: Mapped[str | None] = mapped_column(String(36), index=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)


class WorkflowAgentCheckpointRecord(Base):
    __tablename__ = "workflow_agent_checkpoints"

    execution_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    output_json: Mapped[str] = mapped_column(Text, nullable=False)
    usage_json: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WorkflowToolInvocationRecord(Base):
    __tablename__ = "workflow_tool_invocations"
    __table_args__ = (
        UniqueConstraint(
            "execution_id", "agent_id", "call_index",
            name="uq_workflow_tool_invocation_position",
        ),
        CheckConstraint(
            "status IN ('prepared', 'running', 'succeeded', 'failed')",
            name="ck_workflow_tool_invocation_status",
        ),
    )

    invocation_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    execution_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    agent_id: Mapped[str] = mapped_column(String(255), nullable=False)
    call_index: Mapped[int] = mapped_column(Integer, nullable=False)
    tool_name: Mapped[str] = mapped_column(String(255), nullable=False)
    arguments_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_contract_fingerprint: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    idempotency_key: Mapped[str | None] = mapped_column(String(255), unique=True)
    approval_id: Mapped[str | None] = mapped_column(String(36), index=True)
    output_json: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkflowAgentTranscriptRecord(Base):
    __tablename__ = "workflow_agent_transcripts"
    __table_args__ = (
        UniqueConstraint(
            "execution_id", "agent_id", "attempt_index", "sequence",
            name="uq_workflow_agent_transcript_position",
        ),
        CheckConstraint(
            "attempt_index >= 0 AND sequence >= 0",
            name="ck_workflow_agent_transcript_position",
        ),
    )

    transcript_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    execution_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    agent_id: Mapped[str] = mapped_column(String(255), nullable=False)
    attempt_index: Mapped[int] = mapped_column(Integer, nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    message_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WorkflowEventRecord(Base):
    __tablename__ = "workflow_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    workflow_id: Mapped[str | None] = mapped_column(String(36))
    agent_id: Mapped[str | None] = mapped_column(String(255))
    data_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class ToolApprovalRecord(Base):
    __tablename__ = "tool_approvals"

    approval_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    execution_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    agent_id: Mapped[str] = mapped_column(String(255), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(255), nullable=False)
    arguments_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(String(255))
    call_index: Mapped[int | None] = mapped_column(Integer)
    arguments_fingerprint: Mapped[str | None] = mapped_column(String(64))


class ApiKeyRecord(Base):
    __tablename__ = "api_keys"

    key_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    token_digest: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    subject: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    roles_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    not_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(nullable=False, default=False)
    managed: Mapped[bool] = mapped_column(nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ApiKeyEventRecord(Base):
    __tablename__ = "api_key_events"

    event_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    key_id: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    actor_subject: Mapped[str] = mapped_column(String(255), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WorkflowRepository:
    """SQLAlchemy-backed persistence for workflow definitions, runs, and events."""

    def __init__(self, database_url: str | None = None):
        url = database_url or os.getenv("AGENT_PLATFORM_DATABASE_URL", "sqlite:///./agent_platform.db")
        options: dict[str, Any] = {"pool_pre_ping": True}
        if url.startswith("sqlite"):
            options["connect_args"] = {"check_same_thread": False}
        self.engine = create_engine(url, **options)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        Base.metadata.create_all(self.engine)

    def save_api_key(self, record: dict[str, Any], *, only_if_missing: bool = False) -> None:
        with self.sessions.begin() as session:
            item = session.get(ApiKeyRecord, record["key_id"])
            if item is not None and only_if_missing:
                return
            values = {
                "token_digest": record["token_digest"],
                "subject": record["principal"]["subject"],
                "roles_json": json.dumps(record["principal"]["roles"]),
                "not_before": record["not_before"],
                "expires_at": record["expires_at"],
                "revoked": record["revoked"],
                "managed": record["managed"],
                "created_at": record.get("created_at", datetime.now(timezone.utc)),
            }
            if item is None:
                session.add(ApiKeyRecord(key_id=record["key_id"], **values))
            else:
                for key, value in values.items():
                    setattr(item, key, value)

    def get_api_key(self, key_id: str) -> dict[str, Any] | None:
        with self.sessions() as session:
            item = session.get(ApiKeyRecord, key_id)
            if item is None:
                return None

            def as_utc(value: datetime | None) -> datetime | None:
                if value is not None and value.tzinfo is None:
                    return value.replace(tzinfo=timezone.utc)
                return value.astimezone(timezone.utc) if value is not None else None

            return {
                "key_id": item.key_id,
                "token_digest": item.token_digest,
                "principal": {"subject": item.subject, "roles": json.loads(item.roles_json)},
                "not_before": as_utc(item.not_before),
                "expires_at": as_utc(item.expires_at),
                "revoked": item.revoked,
                "managed": item.managed,
                "created_at": as_utc(item.created_at),
            }

    def get_api_key_by_digest(self, token_digest: str) -> dict[str, Any] | None:
        with self.sessions() as session:
            item = session.scalar(
                select(ApiKeyRecord).where(ApiKeyRecord.token_digest == token_digest)
            )
            if item is None:
                return None

            def as_utc(value: datetime | None) -> datetime | None:
                if value is not None and value.tzinfo is None:
                    return value.replace(tzinfo=timezone.utc)
                return value.astimezone(timezone.utc) if value is not None else None

            return {
                "key_id": item.key_id,
                "token_digest": item.token_digest,
                "principal": {"subject": item.subject, "roles": json.loads(item.roles_json)},
                "not_before": as_utc(item.not_before),
                "expires_at": as_utc(item.expires_at),
                "revoked": item.revoked,
                "managed": item.managed,
                "created_at": as_utc(item.created_at),
            }

    def list_api_keys(self) -> list[dict[str, Any]]:
        with self.sessions() as session:
            records = session.scalars(select(ApiKeyRecord).order_by(ApiKeyRecord.created_at)).all()

            def as_utc(value: datetime | None) -> datetime | None:
                if value is not None and value.tzinfo is None:
                    # SQLite does not preserve timezone metadata for DateTime columns.
                    return value.replace(tzinfo=timezone.utc)
                return value.astimezone(timezone.utc) if value is not None else None

            return [
                {
                    "key_id": item.key_id,
                    "token_digest": item.token_digest,
                    "principal": {"subject": item.subject, "roles": json.loads(item.roles_json)},
                    "not_before": as_utc(item.not_before),
                    "expires_at": as_utc(item.expires_at),
                    "revoked": item.revoked,
                    "managed": item.managed,
                    "created_at": as_utc(item.created_at),
                }
                for item in records
            ]

    def revoke_api_key(self, key_id: str) -> bool:
        with self.sessions.begin() as session:
            item = session.get(ApiKeyRecord, key_id)
            if item is None:
                return False
            item.revoked = True
            return True

    def add_api_key_event(
        self, key_id: str, actor_subject: str, action: str, details: dict[str, Any]
    ) -> None:
        with self.sessions.begin() as session:
            session.add(ApiKeyEventRecord(
                event_id=uuid.uuid4().hex,
                key_id=key_id,
                actor_subject=actor_subject,
                action=action,
                details_json=json.dumps(details),
                created_at=datetime.now(timezone.utc),
            ))

    def list_api_key_events(self, key_id: str) -> list[dict[str, Any]]:
        with self.sessions() as session:
            records = session.scalars(
                select(ApiKeyEventRecord)
                .where(ApiKeyEventRecord.key_id == key_id)
                .order_by(ApiKeyEventRecord.created_at, ApiKeyEventRecord.event_id)
            ).all()
            return [
                {
                    "event_id": item.event_id,
                    "key_id": item.key_id,
                    "actor_subject": item.actor_subject,
                    "action": item.action,
                    "details": json.loads(item.details_json),
                    "created_at": (
                        item.created_at.replace(tzinfo=timezone.utc)
                        if item.created_at.tzinfo is None
                        else item.created_at.astimezone(timezone.utc)
                    ).isoformat(),
                }
                for item in records
            ]

    def save_definition(self, name: str, definition: dict[str, Any], updated_at: datetime, owner_id: str | None = None) -> int:
        serialized = json.dumps(definition)
        with self.sessions.begin() as session:
            latest = session.scalar(
                select(WorkflowDefinitionVersionRecord.version)
                .where(WorkflowDefinitionVersionRecord.name == name)
                .order_by(WorkflowDefinitionVersionRecord.version.desc())
                .limit(1)
            )
            version = (latest or 0) + 1
            session.add(WorkflowDefinitionVersionRecord(
                name=name, version=version, owner_id=owner_id, definition_json=serialized, created_at=updated_at
            ))
            record = session.get(WorkflowDefinitionRecord, name)
            if record is None:
                session.add(WorkflowDefinitionRecord(
                    name=name, definition_json=serialized, updated_at=updated_at
                ))
            else:
                record.definition_json = serialized
                record.updated_at = updated_at
            return version

    def list_definitions(self, owner_id: str | None = None) -> list[dict[str, Any]]:
        """Return each owner's latest immutable workflow definition."""
        with self.sessions() as session:
            latest_versions = (
                select(
                    WorkflowDefinitionVersionRecord.name,
                    WorkflowDefinitionVersionRecord.owner_id,
                    # The maximum version is global per name; filtering by owner
                    # after selecting it would hide an owner's earlier versions.
                    WorkflowDefinitionVersionRecord.version,
                )
                .where(WorkflowDefinitionVersionRecord.owner_id == owner_id)
                .order_by(
                    WorkflowDefinitionVersionRecord.name,
                    WorkflowDefinitionVersionRecord.version.desc(),
                )
            )
            records = session.scalars(
                select(WorkflowDefinitionVersionRecord)
                .where(WorkflowDefinitionVersionRecord.owner_id == owner_id)
                .order_by(
                    WorkflowDefinitionVersionRecord.name,
                    WorkflowDefinitionVersionRecord.version.desc(),
                )
            ).all()
            latest_by_name: dict[str, WorkflowDefinitionVersionRecord] = {}
            for record in records:
                latest_by_name.setdefault(record.name, record)
            return [
                {
                    "name": item.name,
                    "version": item.version,
                    "definition": json.loads(item.definition_json),
                    "created_at": item.created_at,
                }
                for item in latest_by_name.values()
            ]

    def get_latest_definition(
        self, name: str, owner_id: str | None = None
    ) -> dict[str, Any] | None:
        with self.sessions() as session:
            record = session.scalar(
                select(WorkflowDefinitionVersionRecord)
                .where(
                    WorkflowDefinitionVersionRecord.name == name,
                    WorkflowDefinitionVersionRecord.owner_id == owner_id,
                )
                .order_by(WorkflowDefinitionVersionRecord.version.desc())
                .limit(1)
            )
            if record is None:
                return None
            return {
                "name": record.name,
                "version": record.version,
                "definition": json.loads(record.definition_json),
                "created_at": record.created_at,
            }

    def get_definition_version(self, name: str, version: int, owner_id: str | None = None) -> dict[str, Any] | None:
        with self.sessions() as session:
            record = session.get(WorkflowDefinitionVersionRecord, (name, version))
            if record is None or record.owner_id != owner_id:
                return None
            return json.loads(record.definition_json)

    def list_definition_versions(self, name: str, owner_id: str | None = None) -> list[dict[str, Any]]:
        with self.sessions() as session:
            records = session.scalars(
                select(WorkflowDefinitionVersionRecord)
                .where(
                    WorkflowDefinitionVersionRecord.name == name,
                    WorkflowDefinitionVersionRecord.owner_id == owner_id,
                )
                .order_by(WorkflowDefinitionVersionRecord.version.desc())
            ).all()
            return [
                {"name": item.name, "version": item.version, "created_at": item.created_at, "owner_id": item.owner_id}
                for item in records
            ]

    def save_execution(
        self,
        snapshot: Any,
        definition: dict[str, Any],
        owner_id: str | None = None,
        *,
        lease_worker_id: str | None = None,
    ) -> None:
        with self.sessions.begin() as session:
            if lease_worker_id is not None:
                self._validate_execution_lease(
                    session, snapshot.execution_id, lease_worker_id, datetime.now(timezone.utc)
                )
            record = session.get(WorkflowExecutionRecord, snapshot.execution_id)
            values = {
                "workflow_name": snapshot.workflow_name,
                "workflow_version": snapshot.workflow_version,
                "owner_id": owner_id if owner_id is not None else (record.owner_id if record is not None else None),
                "status": snapshot.status,
                "task": snapshot.task,
                "started_at": snapshot.started_at,
                "finished_at": snapshot.finished_at,
                "definition_json": json.dumps(definition),
                "results_json": json.dumps(
                    [{"agent_id": item.agent_id, "output": item.output, "usage": item.usage} for item in snapshot.results],
                    default=str,
                ),
                "error": snapshot.error,
            }
            if snapshot.status == "queued":
                values["cancel_requested_at"] = None
            if record is None:
                session.add(WorkflowExecutionRecord(execution_id=snapshot.execution_id, **values))
            else:
                for key, value in values.items():
                    setattr(record, key, value)

    def request_execution_cancel(
        self, execution_id: str, requested_at: datetime | None = None
    ) -> bool:
        timestamp = requested_at or datetime.now(timezone.utc)
        with self.sessions.begin() as session:
            result = session.execute(
                update(WorkflowExecutionRecord)
                .where(
                    WorkflowExecutionRecord.execution_id == execution_id,
                    WorkflowExecutionRecord.status.in_(
                        ("queued", "running", "waiting_for_approval")
                    ),
                )
                .values(cancel_requested_at=timestamp)
            )
            return result.rowcount == 1

    def is_execution_cancel_requested(self, execution_id: str) -> bool:
        with self.sessions() as session:
            record = session.get(WorkflowExecutionRecord, execution_id)
            return record is not None and record.cancel_requested_at is not None


    def ensure_agent_concurrency_slots(self, capacity: int) -> None:
        """Create the shared slot pool once and require a consistent cluster capacity."""
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError("capacity must be a positive integer.")
        try:
            with self.sessions.begin() as session:
                existing = session.scalar(
                    select(WorkflowAgentSlotRecord.slot_number).limit(1)
                )
                if existing is None:
                    session.add_all(
                        WorkflowAgentSlotRecord(slot_number=index)
                        for index in range(capacity)
                    )
                else:
                    count = session.query(WorkflowAgentSlotRecord).count()
                    if count != capacity:
                        raise ValueError(
                            "Configured max_concurrent_agents must match the shared "
                            f"database slot capacity ({count}); all API processes must "
                            "use the same cluster-wide limit."
                        )
        except IntegrityError:
            # Concurrent first-start attempts may race while creating the same pool.
            with self.sessions() as session:
                count = session.query(WorkflowAgentSlotRecord).count()
            if count != capacity:
                raise ValueError(
                    "Concurrent initialization produced an unexpected shared agent slot capacity."
                )

    def acquire_agent_slot(
        self,
        execution_id: str,
        agent_id: str,
        worker_id: str,
        ttl_seconds: float,
        now: datetime | None = None,
    ) -> int | None:
        """Atomically claim one shared agent slot, or return None when saturated."""
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive.")
        timestamp = now or datetime.now(timezone.utc)
        expires_at = timestamp + timedelta(seconds=ttl_seconds)
        with self.sessions.begin() as session:
            self._validate_execution_lease(session, execution_id, worker_id, timestamp)
            existing = session.scalar(
                select(WorkflowAgentSlotRecord).where(
                    WorkflowAgentSlotRecord.execution_id == execution_id,
                    WorkflowAgentSlotRecord.agent_id == agent_id,
                    WorkflowAgentSlotRecord.worker_id == worker_id,
                )
            )
            if existing is not None:
                existing.heartbeat_at = timestamp
                existing.expires_at = expires_at
                return existing.slot_number

            candidates = session.scalars(
                select(WorkflowAgentSlotRecord)
                .where(
                    (WorkflowAgentSlotRecord.worker_id.is_(None))
                    | (WorkflowAgentSlotRecord.expires_at <= timestamp)
                )
                .order_by(WorkflowAgentSlotRecord.slot_number)
            ).all()
            for candidate in candidates:
                claimed = session.execute(
                    update(WorkflowAgentSlotRecord)
                    .where(
                        WorkflowAgentSlotRecord.slot_number == candidate.slot_number,
                        (WorkflowAgentSlotRecord.worker_id.is_(None))
                        | (WorkflowAgentSlotRecord.expires_at <= timestamp),
                    )
                    .execution_options(synchronize_session=False)
                    .values(
                        execution_id=execution_id,
                        agent_id=agent_id,
                        worker_id=worker_id,
                        heartbeat_at=timestamp,
                        expires_at=expires_at,
                    )
                )
                if claimed.rowcount == 1:
                    return candidate.slot_number
            return None

    def renew_agent_slots(
        self,
        execution_id: str,
        worker_id: str,
        ttl_seconds: float,
        now: datetime | None = None,
    ) -> int:
        timestamp = now or datetime.now(timezone.utc)
        with self.sessions.begin() as session:
            result = session.execute(
                update(WorkflowAgentSlotRecord)
                .where(
                    WorkflowAgentSlotRecord.execution_id == execution_id,
                    WorkflowAgentSlotRecord.worker_id == worker_id,
                )
                .values(
                    heartbeat_at=timestamp,
                    expires_at=timestamp + timedelta(seconds=ttl_seconds),
                )
            )
            return result.rowcount or 0

    def release_agent_slot(self, slot_number: int, worker_id: str) -> bool:
        with self.sessions.begin() as session:
            result = session.execute(
                update(WorkflowAgentSlotRecord)
                .where(
                    WorkflowAgentSlotRecord.slot_number == slot_number,
                    WorkflowAgentSlotRecord.worker_id == worker_id,
                )
                .values(
                    execution_id=None,
                    agent_id=None,
                    worker_id=None,
                    heartbeat_at=None,
                    expires_at=None,
                )
            )
            return result.rowcount == 1

    def list_agent_slots(self) -> tuple[dict[str, Any], ...]:
        with self.sessions() as session:
            records = session.scalars(
                select(WorkflowAgentSlotRecord).order_by(
                    WorkflowAgentSlotRecord.slot_number
                )
            ).all()
            def as_utc(value: datetime | None) -> datetime | None:
                if value is None:
                    return None
                return (
                    value.replace(tzinfo=timezone.utc)
                    if value.tzinfo is None
                    else value.astimezone(timezone.utc)
                )

            return tuple(
                {
                    "slot_number": item.slot_number,
                    "execution_id": item.execution_id,
                    "agent_id": item.agent_id,
                    "worker_id": item.worker_id,
                    "heartbeat_at": as_utc(item.heartbeat_at),
                    "expires_at": as_utc(item.expires_at),
                }
                for item in records
            )

    def acquire_execution_lease(
        self,
        execution_id: str,
        worker_id: str,
        ttl_seconds: float,
        now: datetime | None = None,
    ) -> bool:
        """Acquire an absent/expired lease, or renew the caller's existing lease."""
        if not worker_id.strip():
            raise ValueError("worker_id must not be empty.")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive.")
        timestamp = now or datetime.now(timezone.utc)
        expires_at = timestamp + timedelta(seconds=ttl_seconds)
        try:
            with self.sessions.begin() as session:
                result = session.execute(
                    update(WorkflowExecutionLeaseRecord)
                    .where(
                        WorkflowExecutionLeaseRecord.execution_id == execution_id,
                        WorkflowExecutionLeaseRecord.expires_at <= timestamp,
                    )
                    .values(
                        worker_id=worker_id,
                        heartbeat_at=timestamp,
                        expires_at=expires_at,
                    )
                )
                if result.rowcount == 1:
                    return True
                current = session.get(WorkflowExecutionLeaseRecord, execution_id)
                if current is not None:
                    if current.worker_id != worker_id:
                        return False
                    current.heartbeat_at = timestamp
                    current.expires_at = expires_at
                    return True
                session.add(WorkflowExecutionLeaseRecord(
                    execution_id=execution_id,
                    worker_id=worker_id,
                    heartbeat_at=timestamp,
                    expires_at=expires_at,
                ))
                session.flush()
                return True
        except IntegrityError:
            # Another worker inserted the first lease concurrently.
            return False

    def renew_execution_lease(
        self,
        execution_id: str,
        worker_id: str,
        ttl_seconds: float,
        now: datetime | None = None,
    ) -> bool:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive.")
        timestamp = now or datetime.now(timezone.utc)
        with self.sessions.begin() as session:
            execution = session.get(WorkflowExecutionRecord, execution_id, with_for_update=True)
            if execution is None or execution.status not in (
                "queued", "running", "waiting_for_approval"
            ):
                return False
            result = session.execute(
                update(WorkflowExecutionLeaseRecord)
                .where(
                    WorkflowExecutionLeaseRecord.execution_id == execution_id,
                    WorkflowExecutionLeaseRecord.worker_id == worker_id,
                )
                .values(
                    heartbeat_at=timestamp,
                    expires_at=timestamp + timedelta(seconds=ttl_seconds),
                )
            )
            return result.rowcount == 1

    def release_execution_lease(self, execution_id: str, worker_id: str) -> bool:
        with self.sessions.begin() as session:
            result = session.execute(
                delete(WorkflowExecutionLeaseRecord).where(
                    WorkflowExecutionLeaseRecord.execution_id == execution_id,
                    WorkflowExecutionLeaseRecord.worker_id == worker_id,
                )
            )
            return result.rowcount == 1

    def get_execution_lease(self, execution_id: str) -> dict[str, Any] | None:
        with self.sessions() as session:
            item = session.get(WorkflowExecutionLeaseRecord, execution_id)
            if item is None:
                return None
            def as_utc(value: datetime) -> datetime:
                return (
                    value.replace(tzinfo=timezone.utc)
                    if value.tzinfo is None
                    else value.astimezone(timezone.utc)
                )
            return {
                "execution_id": item.execution_id,
                "worker_id": item.worker_id,
                "heartbeat_at": as_utc(item.heartbeat_at),
                "expires_at": as_utc(item.expires_at),
            }

    def save_agent_checkpoint(
        self,
        execution_id: str,
        result: AgentResult,
        completed_at: datetime | None = None,
        *,
        lease_worker_id: str | None = None,
    ) -> None:
        """Persist one successful agent result as a durable workflow checkpoint."""
        timestamp = completed_at or datetime.now(timezone.utc)
        values = {
            "output_json": json.dumps(result.output, default=str),
            "usage_json": json.dumps(result.usage) if result.usage is not None else None,
            "completed_at": timestamp,
        }
        with self.sessions.begin() as session:
            if lease_worker_id is not None:
                self._validate_execution_lease(
                    session, execution_id, lease_worker_id, timestamp
                )
            record = session.get(
                WorkflowAgentCheckpointRecord, (execution_id, result.agent_id)
            )
            if record is None:
                session.add(WorkflowAgentCheckpointRecord(
                    execution_id=execution_id, agent_id=result.agent_id, **values
                ))
            else:
                for key, value in values.items():
                    setattr(record, key, value)

    def get_agent_checkpoints(self, execution_id: str) -> tuple[dict[str, Any], ...]:
        """Return successful agent checkpoints in the order they were persisted."""
        with self.sessions() as session:
            records = session.scalars(
                select(WorkflowAgentCheckpointRecord)
                .where(WorkflowAgentCheckpointRecord.execution_id == execution_id)
                .order_by(
                    WorkflowAgentCheckpointRecord.completed_at,
                    WorkflowAgentCheckpointRecord.agent_id,
                )
            ).all()
            return tuple(
                {
                    "execution_id": item.execution_id,
                    "agent_id": item.agent_id,
                    "output": json.loads(item.output_json),
                    "usage": json.loads(item.usage_json) if item.usage_json is not None else None,
                    "completed_at": (
                        item.completed_at.replace(tzinfo=timezone.utc)
                        if item.completed_at.tzinfo is None
                        else item.completed_at.astimezone(timezone.utc)
                    ),
                }
                for item in records
            )

    def append_agent_transcript_message(
        self,
        execution_id: str,
        agent_id: str,
        attempt_index: int,
        sequence: int,
        message: dict[str, Any],
        created_at: datetime | None = None,
        approval_id: str | None = None,
    ) -> dict[str, Any]:
        """Append one immutable model/tool message at a stable transcript position."""
        if isinstance(attempt_index, bool) or not isinstance(attempt_index, int) or attempt_index < 0:
            raise ValueError("attempt_index must be a non-negative integer.")
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise ValueError("sequence must be a non-negative integer.")
        serialized = json.dumps(
            message, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False, default=str,
        )
        with self.sessions.begin() as session:
            record = session.scalar(
                select(WorkflowAgentTranscriptRecord).where(
                    WorkflowAgentTranscriptRecord.execution_id == execution_id,
                    WorkflowAgentTranscriptRecord.agent_id == agent_id,
                    WorkflowAgentTranscriptRecord.attempt_index == attempt_index,
                    WorkflowAgentTranscriptRecord.sequence == sequence,
                )
            )
            if record is not None:
                if record.message_json != serialized:
                    raise ValueError(
                        "Transcript position already exists with different message content."
                    )
                return {
                    "transcript_id": record.transcript_id,
                    "execution_id": record.execution_id,
                    "agent_id": record.agent_id,
                    "attempt_index": record.attempt_index,
                    "sequence": record.sequence,
                    "message": json.loads(record.message_json),
                    "created_at": record.created_at,
                }
            record = WorkflowAgentTranscriptRecord(
                transcript_id=str(uuid.uuid4()),
                execution_id=execution_id,
                agent_id=agent_id,
                attempt_index=attempt_index,
                sequence=sequence,
                message_json=serialized,
                created_at=created_at or datetime.now(timezone.utc),
            )
            session.add(record)
            session.flush()
            return {
                "transcript_id": record.transcript_id,
                "execution_id": record.execution_id,
                "agent_id": record.agent_id,
                "attempt_index": record.attempt_index,
                "sequence": record.sequence,
                "message": json.loads(record.message_json),
                "created_at": record.created_at,
            }

    def list_agent_transcript_attempts(
        self, execution_id: str, agent_id: str
    ) -> tuple[int, ...]:
        """List durable transcript attempts in ascending order."""
        with self.sessions() as session:
            attempts = session.scalars(
                select(WorkflowAgentTranscriptRecord.attempt_index)
                .where(
                    WorkflowAgentTranscriptRecord.execution_id == execution_id,
                    WorkflowAgentTranscriptRecord.agent_id == agent_id,
                )
                .distinct()
                .order_by(WorkflowAgentTranscriptRecord.attempt_index)
            ).all()
            return tuple(attempts)

    def list_agent_transcript(
        self, execution_id: str, agent_id: str, attempt_index: int
    ) -> tuple[dict[str, Any], ...]:
        if isinstance(attempt_index, bool) or not isinstance(attempt_index, int) or attempt_index < 0:
            raise ValueError("attempt_index must be a non-negative integer.")
        with self.sessions() as session:
            records = session.scalars(
                select(WorkflowAgentTranscriptRecord)
                .where(
                    WorkflowAgentTranscriptRecord.execution_id == execution_id,
                    WorkflowAgentTranscriptRecord.agent_id == agent_id,
                    WorkflowAgentTranscriptRecord.attempt_index == attempt_index,
                )
                .order_by(WorkflowAgentTranscriptRecord.sequence)
            ).all()
            return tuple({
                "transcript_id": item.transcript_id,
                "execution_id": item.execution_id,
                "agent_id": item.agent_id,
                "attempt_index": item.attempt_index,
                "sequence": item.sequence,
                "message": json.loads(item.message_json),
                "created_at": (
                    item.created_at.replace(tzinfo=timezone.utc)
                    if item.created_at.tzinfo is None
                    else item.created_at.astimezone(timezone.utc)
                ),
            } for item in records)

    @staticmethod
    def _tool_invocation_data(record: WorkflowToolInvocationRecord) -> dict[str, Any]:
        def as_utc(value: datetime | None) -> datetime | None:
            if value is None:
                return None
            return (
                value.replace(tzinfo=timezone.utc)
                if value.tzinfo is None
                else value.astimezone(timezone.utc)
            )

        return {
            "invocation_id": record.invocation_id,
            "execution_id": record.execution_id,
            "agent_id": record.agent_id,
            "call_index": record.call_index,
            "tool_name": record.tool_name,
            "arguments_fingerprint": record.arguments_fingerprint,
            "tool_contract_fingerprint": record.tool_contract_fingerprint,
            "status": record.status,
            "attempt_count": record.attempt_count,
            "idempotency_key": record.idempotency_key,
            "approval_id": record.approval_id,
            "output": json.loads(record.output_json) if record.output_json is not None else None,
            "error": record.error,
            "created_at": as_utc(record.created_at),
            "started_at": as_utc(record.started_at),
            "finished_at": as_utc(record.finished_at),
        }

    def prepare_tool_invocation(
        self,
        execution_id: str,
        agent_id: str,
        call_index: int,
        tool_name: str,
        arguments_fingerprint: str,
        *,
        tool_contract_fingerprint: str | None = None,
        idempotency_key: str | None = None,
        approval_id: str | None = None,
        created_at: datetime | None = None,
    ) -> dict[str, Any]:
        """Create or retrieve a prepared invocation without permitting identity drift."""
        if isinstance(call_index, bool) or not isinstance(call_index, int) or call_index < 0:
            raise ValueError("call_index must be a non-negative integer.")
        if not tool_name.strip():
            raise ValueError("tool_name must not be empty.")
        if (
            len(arguments_fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in arguments_fingerprint)
        ):
            raise ValueError("arguments_fingerprint must be a lowercase SHA-256 hex digest.")
        if tool_contract_fingerprint is not None and (
            len(tool_contract_fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in tool_contract_fingerprint)
        ):
            raise ValueError("tool_contract_fingerprint must be a lowercase SHA-256 hex digest.")

        with self.sessions.begin() as session:
            if approval_id is not None:
                approval = session.get(ToolApprovalRecord, approval_id)
                if approval is None or (
                    approval.status != "approved"
                    or approval.execution_id != execution_id
                    or approval.agent_id != agent_id
                    or approval.call_index != call_index
                    or approval.tool_name != tool_name
                    or approval.arguments_fingerprint != arguments_fingerprint
                ):
                    raise ValueError(
                        "Approval does not authorize this exact tool invocation identity."
                    )
            record = session.scalar(
                select(WorkflowToolInvocationRecord).where(
                    WorkflowToolInvocationRecord.execution_id == execution_id,
                    WorkflowToolInvocationRecord.agent_id == agent_id,
                    WorkflowToolInvocationRecord.call_index == call_index,
                )
            )
            if record is not None:
                identity = (
                    record.tool_name,
                    record.arguments_fingerprint,
                    record.tool_contract_fingerprint,
                    record.idempotency_key,
                    record.approval_id,
                )
                requested = (
                    tool_name, arguments_fingerprint, tool_contract_fingerprint,
                    idempotency_key, approval_id,
                )
                if identity != requested:
                    raise ValueError(
                        "Tool invocation position already exists with a different identity."
                    )
                return self._tool_invocation_data(record)

            record = WorkflowToolInvocationRecord(
                invocation_id=str(uuid.uuid4()),
                execution_id=execution_id,
                agent_id=agent_id,
                call_index=call_index,
                tool_name=tool_name,
                arguments_fingerprint=arguments_fingerprint,
                tool_contract_fingerprint=tool_contract_fingerprint,
                status="prepared",
                attempt_count=0,
                idempotency_key=idempotency_key,
                approval_id=approval_id,
                created_at=created_at or datetime.now(timezone.utc),
            )
            session.add(record)
            session.flush()
            return self._tool_invocation_data(record)

    def _validate_execution_lease(
        self, session, execution_id: str, worker_id: str, timestamp: datetime
    ) -> None:
        session.get(WorkflowExecutionRecord, execution_id, with_for_update=True)
        lease = session.get(WorkflowExecutionLeaseRecord, execution_id, with_for_update=True)
        expires_at = (
            lease.expires_at.replace(tzinfo=timezone.utc)
            if lease is not None and lease.expires_at.tzinfo is None
            else lease.expires_at.astimezone(timezone.utc)
            if lease is not None else None
        )
        if (
            lease is None
            or lease.worker_id != worker_id
            or expires_at <= timestamp
        ):
            raise ValueError("Execution worker lease is not valid for this tool invocation.")

    def mark_tool_invocation_running(
        self,
        invocation_id: str,
        started_at: datetime | None = None,
        *,
        lease_worker_id: str | None = None,
    ) -> dict[str, Any]:
        with self.sessions.begin() as session:
            timestamp = started_at or datetime.now(timezone.utc)
            record = session.get(WorkflowToolInvocationRecord, invocation_id)
            if record is None:
                raise KeyError(f"Unknown tool invocation {invocation_id!r}.")
            if record.status != "prepared":
                raise ValueError(
                    f"Cannot start tool invocation from status {record.status!r}."
                )
            if lease_worker_id is not None:
                self._validate_execution_lease(
                    session, record.execution_id, lease_worker_id, timestamp
                )
                execution = session.get(WorkflowExecutionRecord, record.execution_id, with_for_update=True)
                if execution is None or execution.status not in ("queued", "running", "waiting_for_approval"):
                    raise ValueError("Execution is not active for this tool invocation.")
            record.status = "running"
            record.attempt_count += 1
            record.started_at = timestamp
            session.flush()
            return self._tool_invocation_data(record)

    def retry_tool_invocation(
        self,
        invocation_id: str,
        started_at: datetime | None = None,
        *,
        lease_worker_id: str | None = None,
    ) -> dict[str, Any]:
        """Record another attempt using the same registered idempotency contract."""
        with self.sessions.begin() as session:
            timestamp = started_at or datetime.now(timezone.utc)
            record = session.get(WorkflowToolInvocationRecord, invocation_id)
            if record is None:
                raise KeyError(f"Unknown tool invocation {invocation_id!r}.")
            if record.status not in ("running", "failed"):
                raise ValueError(
                    f"Cannot retry tool invocation from status {record.status!r}."
                )
            if not record.idempotency_key:
                raise ValueError(
                    "A tool invocation without an idempotency key cannot be retried."
                )
            if lease_worker_id is not None:
                self._validate_execution_lease(
                    session, record.execution_id, lease_worker_id, timestamp
                )
            record.status = "running"
            record.attempt_count += 1
            record.started_at = timestamp
            record.finished_at = None
            record.error = None
            session.flush()
            return self._tool_invocation_data(record)

    def complete_tool_invocation(
        self,
        invocation_id: str,
        output: Any,
        finished_at: datetime | None = None,
    ) -> dict[str, Any]:
        with self.sessions.begin() as session:
            record = session.get(WorkflowToolInvocationRecord, invocation_id)
            if record is None:
                raise KeyError(f"Unknown tool invocation {invocation_id!r}.")
            if record.status != "running":
                raise ValueError(
                    f"Cannot complete tool invocation from status {record.status!r}."
                )
            record.status = "succeeded"
            record.output_json = json.dumps(output, default=str)
            record.finished_at = finished_at or datetime.now(timezone.utc)
            session.flush()
            return self._tool_invocation_data(record)

    def fail_tool_invocation(
        self,
        invocation_id: str,
        error: str,
        finished_at: datetime | None = None,
    ) -> dict[str, Any]:
        with self.sessions.begin() as session:
            record = session.get(WorkflowToolInvocationRecord, invocation_id)
            if record is None:
                raise KeyError(f"Unknown tool invocation {invocation_id!r}.")
            if record.status != "running":
                raise ValueError(
                    f"Cannot fail tool invocation from status {record.status!r}."
                )
            record.status = "failed"
            record.error = error
            record.finished_at = finished_at or datetime.now(timezone.utc)
            session.flush()
            return self._tool_invocation_data(record)

    def get_tool_invocation(self, invocation_id: str) -> dict[str, Any] | None:
        with self.sessions() as session:
            record = session.get(WorkflowToolInvocationRecord, invocation_id)
            return self._tool_invocation_data(record) if record is not None else None

    def get_tool_invocation_at_position(
        self, execution_id: str, agent_id: str, call_index: int
    ) -> dict[str, Any] | None:
        """Return the invocation occupying one stable per-agent call position."""
        if isinstance(call_index, bool) or not isinstance(call_index, int) or call_index < 0:
            raise ValueError("call_index must be a non-negative integer.")
        with self.sessions() as session:
            record = session.scalar(
                select(WorkflowToolInvocationRecord).where(
                    WorkflowToolInvocationRecord.execution_id == execution_id,
                    WorkflowToolInvocationRecord.agent_id == agent_id,
                    WorkflowToolInvocationRecord.call_index == call_index,
                )
            )
            return self._tool_invocation_data(record) if record is not None else None

    def list_tool_invocations(
        self, execution_id: str, agent_id: str | None = None
    ) -> tuple[dict[str, Any], ...]:
        with self.sessions() as session:
            query = select(WorkflowToolInvocationRecord).where(
                WorkflowToolInvocationRecord.execution_id == execution_id
            )
            if agent_id is not None:
                query = query.where(WorkflowToolInvocationRecord.agent_id == agent_id)
            records = session.scalars(
                query.order_by(
                    WorkflowToolInvocationRecord.agent_id,
                    WorkflowToolInvocationRecord.call_index,
                )
            ).all()
            return tuple(self._tool_invocation_data(record) for record in records)

    def save_approval(self, approval: Any) -> None:
        with self.sessions.begin() as session:
            record = session.get(ToolApprovalRecord, approval.approval_id)
            values = {
                "execution_id": approval.execution_id,
                "agent_id": approval.agent_id,
                "tool_name": approval.tool_name,
                "arguments_json": json.dumps(approval.arguments, default=str),
                "status": approval.status,
                "created_at": approval.created_at,
                "resolved_at": approval.resolved_at,
                "decided_by": approval.decided_by,
                "call_index": approval.call_index,
                "arguments_fingerprint": approval.arguments_fingerprint,
            }
            if record is None:
                session.add(ToolApprovalRecord(approval_id=approval.approval_id, **values))
            else:
                for key, value in values.items():
                    setattr(record, key, value)

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self.sessions() as session:
            item = session.get(ToolApprovalRecord, approval_id)
            if item is None:
                return None
            return {
                "approval_id": item.approval_id,
                "execution_id": item.execution_id,
                "agent_id": item.agent_id,
                "tool_name": item.tool_name,
                "arguments": json.loads(item.arguments_json),
                "status": item.status,
                "created_at": item.created_at,
                "resolved_at": item.resolved_at,
                "decided_by": item.decided_by,
                "call_index": item.call_index,
                "arguments_fingerprint": item.arguments_fingerprint,
            }

    def get_approvals(self, execution_id: str) -> tuple[dict[str, Any], ...]:
        with self.sessions() as session:
            records = session.scalars(
                select(ToolApprovalRecord)
                .where(ToolApprovalRecord.execution_id == execution_id)
                .order_by(ToolApprovalRecord.created_at, ToolApprovalRecord.approval_id)
            ).all()
            return tuple(
                {
                    "approval_id": item.approval_id,
                    "execution_id": item.execution_id,
                    "agent_id": item.agent_id,
                    "tool_name": item.tool_name,
                    "arguments": json.loads(item.arguments_json),
                    "status": item.status,
                    "created_at": item.created_at,
                    "resolved_at": item.resolved_at,
                    "decided_by": item.decided_by,
                    "call_index": item.call_index,
                    "arguments_fingerprint": item.arguments_fingerprint,
                }
                for item in records
            )

    def interrupt_incomplete_executions(self) -> int:
        """Interrupt only active executions with no live worker lease."""
        with self.sessions.begin() as session:
            records = session.scalars(
                select(WorkflowExecutionRecord).where(
                    WorkflowExecutionRecord.status.in_(
                        ("queued", "running", "waiting_for_approval")
                    )
                )
            ).all()
            now = datetime.now(timezone.utc)
            interrupted = 0
            for record in records:
                session.get(WorkflowExecutionRecord, record.execution_id, with_for_update=True)
                lease = session.get(
                    WorkflowExecutionLeaseRecord,
                    record.execution_id,
                    with_for_update=True,
                )
                if lease is not None:
                    expires_at = (
                        lease.expires_at.replace(tzinfo=timezone.utc)
                        if lease.expires_at.tzinfo is None
                        else lease.expires_at.astimezone(timezone.utc)
                    )
                    if expires_at > now:
                        continue
                record.status = "interrupted"
                record.finished_at = now
                record.error = "Execution interrupted because its worker lease expired or was missing."
                interrupted += 1
            return interrupted

    def interrupt_pending_approvals(self) -> int:
        with self.sessions.begin() as session:
            active_execution = exists(
                select(WorkflowExecutionRecord.execution_id).where(
                    WorkflowExecutionRecord.execution_id == ToolApprovalRecord.execution_id,
                    WorkflowExecutionRecord.status.in_(
                        ("queued", "running", "waiting_for_approval")
                    ),
                )
            )
            records = session.scalars(
                select(ToolApprovalRecord).where(
                    ToolApprovalRecord.status == "pending",
                    ~active_execution,
                )
            ).all()
            now = datetime.now(timezone.utc)
            for record in records:
                record.status = "interrupted"
                record.resolved_at = now
            return len(records)

    def resolve_approval(
        self,
        approval_id: str,
        approved: bool,
        decided_by: str | None = None,
        resolved_at: datetime | None = None,
        status: str | None = None,
    ) -> dict[str, Any] | None:
        """Atomically resolve a pending approval from any API process."""
        if not isinstance(approved, bool):
            raise ValueError("approved must be a boolean.")
        timestamp = resolved_at or datetime.now(timezone.utc)
        status = status or ("approved" if approved else "rejected")
        if status not in {"approved", "rejected", "cancelled"}:
            raise ValueError("Unsupported approval resolution status.")
        with self.sessions.begin() as session:
            result = session.execute(
                update(ToolApprovalRecord)
                .where(
                    ToolApprovalRecord.approval_id == approval_id,
                    ToolApprovalRecord.status == "pending",
                )
                .values(
                    status=status,
                    resolved_at=timestamp,
                    decided_by=decided_by,
                )
            )
            if result.rowcount != 1:
                return None
            item = session.get(ToolApprovalRecord, approval_id)
            return {
                "approval_id": item.approval_id,
                "execution_id": item.execution_id,
                "agent_id": item.agent_id,
                "tool_name": item.tool_name,
                "arguments": json.loads(item.arguments_json),
                "status": item.status,
                "created_at": item.created_at,
                "resolved_at": item.resolved_at,
                "decided_by": item.decided_by,
                "call_index": item.call_index,
                "arguments_fingerprint": item.arguments_fingerprint,
            }

    def save_event(
        self, execution_id: str, event: RuntimeEvent, *, lease_worker_id: str | None = None
    ) -> None:
        with self.sessions.begin() as session:
            if lease_worker_id is not None:
                self._validate_execution_lease(
                    session, execution_id, lease_worker_id, event.timestamp
                )
            session.add(
                WorkflowEventRecord(
                    execution_id=execution_id,
                    name=event.name,
                    timestamp=event.timestamp,
                    workflow_id=event.workflow_id,
                    agent_id=event.agent_id,
                    data_json=json.dumps(event.data, default=str),
                )
            )

    def get_execution(self, execution_id: str) -> dict[str, Any] | None:
        with self.sessions() as session:
            record = session.get(WorkflowExecutionRecord, execution_id)
            if record is None:
                return None
            return {
                "execution_id": record.execution_id,
                "workflow_name": record.workflow_name,
                "workflow_version": record.workflow_version,
                "owner_id": record.owner_id,
                "status": record.status,
                "task": record.task,
                "started_at": record.started_at,
                "finished_at": record.finished_at,
                "results": json.loads(record.results_json),
                "error": record.error,
                "definition": json.loads(record.definition_json),
            }

    def list_interrupted_executions(self) -> list[dict[str, Any]]:
        """Return interrupted executions in oldest-first order for recovery."""
        with self.sessions() as session:
            records = session.scalars(
                select(WorkflowExecutionRecord)
                .where(WorkflowExecutionRecord.status == "interrupted")
                .order_by(WorkflowExecutionRecord.started_at.asc())
            ).all()
            return [
                {"execution_id": item.execution_id, "owner_id": item.owner_id}
                for item in records
            ]

    def list_executions(self, limit: int = 50, owner_id: str | None = None) -> list[dict[str, Any]]:
        with self.sessions() as session:
            query = select(WorkflowExecutionRecord)
            if owner_id is not None:
                query = query.where(WorkflowExecutionRecord.owner_id == owner_id)
            records = session.scalars(
                query.order_by(WorkflowExecutionRecord.started_at.desc()).limit(limit)
            ).all()
            return [
                {
                    "execution_id": item.execution_id,
                    "workflow_name": item.workflow_name,
                    "workflow_version": item.workflow_version,
                    "owner_id": item.owner_id,
                    "status": item.status,
                    "task": item.task,
                    "started_at": item.started_at,
                    "finished_at": item.finished_at,
                    "results": json.loads(item.results_json),
                    "error": item.error,
                }
                for item in records
            ]

    def get_events(self, execution_id: str, after: int = 0) -> tuple[RuntimeEvent, ...] | None:
        with self.sessions() as session:
            exists = session.get(WorkflowExecutionRecord, execution_id)
            if exists is None:
                return None
            records = session.scalars(
                select(WorkflowEventRecord)
                .where(WorkflowEventRecord.execution_id == execution_id)
                .order_by(WorkflowEventRecord.id)
                .offset(after)
            ).all()
            return tuple(
                RuntimeEvent(
                    name=item.name,
                    timestamp=item.timestamp,
                    workflow_id=item.workflow_id,
                    agent_id=item.agent_id,
                    data=json.loads(item.data_json),
                )
                for item in records
            )
