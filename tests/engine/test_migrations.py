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
        assert {"alembic_version", "workflow_definitions", "workflow_executions", "workflow_events", "tool_approvals", "api_keys", "api_key_events", "workflow_definition_versions"}.issubset(
            set(inspector.get_table_names())
        )
        execution_columns = {item["name"] for item in inspector.get_columns("workflow_executions")}
        assert {"owner_id", "workflow_version"}.issubset(execution_columns)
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
        assert not {"workflow_definitions", "workflow_executions", "workflow_events", "tool_approvals", "api_keys", "api_key_events", "workflow_definition_versions"}.intersection(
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
        }.issubset(columns)
        assert {"ix_tool_approvals_execution_id", "ix_tool_approvals_status"}.issubset(
            {item["name"] for item in inspector.get_indexes("tool_approvals")}
        )
    finally:
        engine.dispose()
