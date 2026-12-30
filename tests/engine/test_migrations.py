from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect


def test_initial_migration_creates_workflow_tables(tmp_path):
    database_path = tmp_path / "migration.db"
    database_url = f"sqlite:///{database_path}"
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", database_url)

    command.upgrade(config, "head")

    engine = create_engine(database_url)
    try:
        inspector = inspect(engine)
        assert {"alembic_version", "workflow_definitions", "workflow_executions", "workflow_events", "tool_approvals", "api_keys", "api_key_events", "workflow_definition_versions", "workflow_agent_checkpoints", "workflow_tool_invocations", "workflow_agent_transcripts", "workflow_execution_leases", "workflow_agent_slots"}.issubset(
            set(inspector.get_table_names())
        )
        slot_columns = {item["name"] for item in inspector.get_columns("workflow_agent_slots")}
        assert {
            "slot_number", "execution_id", "agent_id", "worker_id",
            "heartbeat_at", "expires_at",
        }.issubset(slot_columns)
        assert {
            "ix_workflow_agent_slots_execution_id",
            "ix_workflow_agent_slots_worker_id",
            "ix_workflow_agent_slots_expires_at",
        }.issubset({item["name"] for item in inspector.get_indexes("workflow_agent_slots")})
        execution_columns = {item["name"] for item in inspector.get_columns("workflow_executions")}
        assert {"owner_id", "workflow_version", "cancel_requested_at"}.issubset(execution_columns)
        checkpoint_columns = {item["name"] for item in inspector.get_columns("workflow_agent_checkpoints")}
        assert {"execution_id", "agent_id", "output_json", "usage_json", "completed_at"}.issubset(checkpoint_columns)
        invocation_columns = {item["name"] for item in inspector.get_columns("workflow_tool_invocations")}
        assert "attempt_count" in invocation_columns
        assert {
            "invocation_id", "execution_id", "agent_id", "call_index", "tool_name",
            "arguments_fingerprint", "status", "idempotency_key", "output_json",
            "error", "created_at", "started_at", "finished_at", "approval_id",
            "tool_contract_fingerprint",
        }.issubset(invocation_columns)
        invocation_indexes = {item["name"] for item in inspector.get_indexes("workflow_tool_invocations")}
        assert {
            "ix_workflow_tool_invocations_execution_id",
            "ix_workflow_tool_invocations_status",
            "ix_workflow_tool_invocations_approval_id",
        }.issubset(invocation_indexes)
        transcript_columns = {item["name"] for item in inspector.get_columns("workflow_agent_transcripts")}
        assert {
            "transcript_id", "execution_id", "agent_id", "attempt_index",
            "sequence", "message_json", "created_at",
        }.issubset(transcript_columns)
        assert {"ix_workflow_agent_transcripts_execution_id"}.issubset(
            {item["name"] for item in inspector.get_indexes("workflow_agent_transcripts")}
        )
        version_columns = {item["name"] for item in inspector.get_columns("workflow_definition_versions")}
        assert {"name", "version", "owner_id", "definition_json", "created_at"}.issubset(version_columns)
        assert {"ix_workflow_definition_versions_owner_id"}.issubset(
            {item["name"] for item in inspector.get_indexes("workflow_definition_versions")}
        )
        assert {"ix_workflow_executions_workflow_name", "ix_workflow_executions_status", "ix_workflow_executions_owner_id"}.issubset(
            {item["name"] for item in inspector.get_indexes("workflow_executions")}
        )
        assert {"ix_api_key_events_key_id"}.issubset(
            {item["name"] for item in inspector.get_indexes("api_key_events")}
        )
        audit_columns = {item["name"] for item in inspector.get_columns("api_key_events")}
        assert {"event_id", "key_id", "actor_subject", "action", "details_json", "created_at"}.issubset(audit_columns)
    finally:
        engine.dispose()


def test_initial_migration_can_be_downgraded(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'downgrade.db'}"
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", database_url)

    command.upgrade(config, "head")
    command.downgrade(config, "base")

    engine = create_engine(database_url)
    try:
        assert not {"workflow_definitions", "workflow_executions", "workflow_events", "tool_approvals", "api_keys", "api_key_events", "workflow_definition_versions", "workflow_agent_checkpoints", "workflow_tool_invocations", "workflow_agent_transcripts", "workflow_execution_leases", "workflow_agent_slots"}.intersection(
            set(inspect(engine).get_table_names())
        )
    finally:
        engine.dispose()



def test_approval_migration_adds_expected_columns(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'approvals.db'}"
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", database_url)

    command.upgrade(config, "head")

    engine = create_engine(database_url)
    try:
        inspector = inspect(engine)
        columns = {item["name"] for item in inspector.get_columns("tool_approvals")}
        assert {
            "approval_id",
            "execution_id",
            "agent_id",
            "tool_name",
            "arguments_json",
            "status",
            "created_at",
            "resolved_at",
            "decided_by",
            "call_index",
            "arguments_fingerprint",
        }.issubset(columns)
        assert {"ix_tool_approvals_execution_id", "ix_tool_approvals_status"}.issubset(
            {item["name"] for item in inspector.get_indexes("tool_approvals")}
        )
    finally:
        engine.dispose()

def test_legacy_workflow_version_ownership_is_backfilled_only_when_unambiguous(tmp_path):
    from datetime import datetime, timezone
    from sqlalchemy import text

    database_url = f"sqlite:///{tmp_path / 'legacy-version-owners.db'}"
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "0006_api_key_events")

    engine = create_engine(database_url)
    try:
        now = datetime.now(timezone.utc).isoformat()
        with engine.begin() as connection:
            for name in ("Legacy unique", "Legacy shared"):
                connection.execute(
                    text(
                        "INSERT INTO workflow_definitions (name, definition_json, updated_at) "
                        "VALUES (:name, :definition, :updated_at)"
                    ),
                    {"name": name, "definition": '{"name":"legacy"}', "updated_at": now},
                )
            executions = [
                ("unique-a", "Legacy unique", "owner-a"),
                ("shared-a", "Legacy shared", "owner-a"),
                ("shared-b", "Legacy shared", "owner-b"),
            ]
            for execution_id, workflow_name, owner_id in executions:
                connection.execute(
                    text(
                        "INSERT INTO workflow_executions "
                        "(execution_id, workflow_name, status, task, started_at, "
                        "definition_json, results_json, owner_id) "
                        "VALUES (:execution_id, :workflow_name, 'completed', 'task', "
                        ":started_at, '{}', '[]', :owner_id)"
                    ),
                    {
                        "execution_id": execution_id,
                        "workflow_name": workflow_name,
                        "started_at": now,
                        "owner_id": owner_id,
                    },
                )

        command.upgrade(config, "head")
        with engine.connect() as connection:
            unique_owner = connection.scalar(
                text(
                    "SELECT owner_id FROM workflow_definition_versions "
                    "WHERE name = 'Legacy unique' AND version = 1"
                )
            )
            ambiguous_owner = connection.scalar(
                text(
                    "SELECT owner_id FROM workflow_definition_versions "
                    "WHERE name = 'Legacy shared' AND version = 1"
                )
            )
        assert unique_owner == "owner-a"
        assert ambiguous_owner is None
    finally:
        engine.dispose()


def test_execution_lease_is_exclusive_renewable_and_reclaimable(tmp_path):
    from datetime import datetime, timedelta, timezone

    from engine.persistence import WorkflowRepository

    database_url = f"sqlite:///{tmp_path / 'execution-leases.db'}"
    first = WorkflowRepository(database_url)
    second = WorkflowRepository(database_url)
    now = datetime.now(timezone.utc)
    from engine.workflows.service import ExecutionSnapshot
    first.save_execution(
        ExecutionSnapshot(
            execution_id="run-1", workflow_name="Lease test", status="running",
            task="Lease lifecycle.", started_at=now, finished_at=None,
        ),
        {"name": "Lease test", "agents": []},
        owner_id="owner",
    )

    assert first.acquire_execution_lease("run-1", "worker-a", 30, now) is True
    assert second.acquire_execution_lease("run-1", "worker-b", 30, now) is False
    assert first.renew_execution_lease("run-1", "worker-a", 30, now + timedelta(seconds=10)) is True
    lease = first.get_execution_lease("run-1")
    assert lease is not None
    assert lease["worker_id"] == "worker-a"
    assert lease["expires_at"] == now + timedelta(seconds=40)

    assert second.release_execution_lease("run-1", "worker-b") is False
    assert first.release_execution_lease("run-1", "worker-a") is True
    assert second.acquire_execution_lease("run-1", "worker-b", 30, now) is True
    assert second.get_execution_lease("run-1")["worker_id"] == "worker-b"

    assert first.acquire_execution_lease(
        "run-2", "worker-a", 30, now
    ) is True
    assert second.acquire_execution_lease(
        "run-2", "worker-b", 30, now + timedelta(seconds=31)
    ) is True
    assert first.renew_execution_lease("run-2", "worker-a", 30) is False

    first.engine.dispose()
    second.engine.dispose()


def test_execution_cancel_request_is_durable_and_only_applies_to_active_runs(tmp_path):
    from datetime import datetime, timezone

    from engine.persistence import WorkflowRepository
    from engine.workflows.service import ExecutionSnapshot

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'cancel-request.db'}")
    started = datetime.now(timezone.utc)
    repository.save_execution(
        ExecutionSnapshot(
            execution_id="cancel-run",
            workflow_name="Cancellation",
            status="running",
            task="Cancel me.",
            started_at=started,
            finished_at=None,
        ),
        {"name": "Cancellation", "agents": []},
        owner_id="owner",
    )

    assert repository.request_execution_cancel("cancel-run") is True
    assert repository.is_execution_cancel_requested("cancel-run") is True

    repository.save_execution(
        ExecutionSnapshot(
            execution_id="cancel-run",
            workflow_name="Cancellation",
            status="completed",
            task="Cancel me.",
            started_at=started,
            finished_at=datetime.now(timezone.utc),
        ),
        {"name": "Cancellation", "agents": []},
        owner_id="owner",
    )
    assert repository.request_execution_cancel("cancel-run") is False
    repository.engine.dispose()
