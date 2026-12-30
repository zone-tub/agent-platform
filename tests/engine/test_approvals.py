import asyncio

import pytest

from engine.agents import Agent, AgentResult
from engine.tools.approvals import ApprovalManager
from engine.persistence import WorkflowRepository
from engine.workflows import WorkflowDefinition, WorkflowExecutionService


@pytest.mark.asyncio
async def test_approval_manager_waits_for_explicit_decision_and_records_result():
    manager = ApprovalManager()
    waiting = asyncio.create_task(
        manager.request("run-1", "publisher", "publish", {"title": "Report"})
    )
    for _ in range(20):
        requests = manager.list_for_execution("run-1")
        if requests:
            break
        await asyncio.sleep(0)

    assert len(requests) == 1
    assert requests[0].status == "pending"
    assert not waiting.done()

    decided = manager.decide(requests[0].approval_id, True)
    assert decided is not None
    assert decided.status == "approved"
    assert await waiting is True
    assert manager.list_for_execution("run-1")[0].status == "approved"
    assert manager.decide(requests[0].approval_id, False) is None


@pytest.mark.asyncio
async def test_workflow_pauses_until_approval_then_resumes():
    class ApprovalAwareRunner:
        async def run(self, agent, context):
            handler = context.state["approval_handler"]
            approved = await handler(agent.id, "publish", {"document": "final"})
            if not approved:
                raise PermissionError("Approval rejected.")
            return AgentResult(agent.id, "published")

    service = WorkflowExecutionService(ApprovalAwareRunner())
    execution_id = await service.start(
        WorkflowDefinition("Approval run", (Agent("publisher", "Publisher", "Publish"),)),
        "Publish the final document",
    )

    for _ in range(100):
        requests = service.approvals(execution_id)
        if requests:
            break
        await asyncio.sleep(0.005)

    assert requests is not None and len(requests) == 1
    assert service.get(execution_id).status == "waiting_for_approval"
    assert requests[0].status == "pending"
    assert "tool.approval.requested" in [
        event.name for event in service.events(execution_id)
    ]

    decision = await service.decide_approval(requests[0].approval_id, True)
    assert decision is not None and decision.status == "approved"
    assert service.get(execution_id).status == "running"

    for _ in range(100):
        snapshot = service.get(execution_id)
        if snapshot.status != "running":
            break
        await asyncio.sleep(0.005)

    assert snapshot.status == "completed"
    assert snapshot.results[0].output == "published"
    names = [event.name for event in service.events(execution_id)]
    assert "tool.approval.resolved" in names


@pytest.mark.asyncio
async def test_rejected_workflow_approval_never_runs_tool():
    called = False

    class ApprovalAwareRunner:
        async def run(self, agent, context):
            nonlocal called
            approved = await context.state["approval_handler"](
                agent.id, "delete", {"path": "important.txt"}
            )
            if not approved:
                raise PermissionError("Approval rejected.")
            called = True
            return AgentResult(agent.id, "deleted")

    service = WorkflowExecutionService(ApprovalAwareRunner())
    execution_id = await service.start(
        WorkflowDefinition("Rejected approval", (Agent("worker", "Worker", "Delete"),)),
        "Delete a file",
    )
    for _ in range(100):
        requests = service.approvals(execution_id)
        if requests:
            break
        await asyncio.sleep(0.005)

    await service.decide_approval(requests[0].approval_id, False)
    for _ in range(100):
        snapshot = service.get(execution_id)
        if snapshot.status != "running":
            break
        await asyncio.sleep(0.005)

    assert snapshot.status == "failed"
    assert called is False


@pytest.mark.asyncio
async def test_approval_api_requires_token_and_exposes_pending_decisions():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    class ApprovalAwareRunner:
        async def run(self, agent, context):
            approved = await context.state["approval_handler"](
                agent.id, "publish", {"item": "release"}
            )
            return AgentResult(agent.id, "published" if approved else "blocked")

    service = WorkflowExecutionService(ApprovalAwareRunner())
    execution_id = await service.start(
        WorkflowDefinition("API approval", (Agent("publisher", "Publisher", "Publish"),)),
        "Publish",
        owner_id="reviewer-1",
    )
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service, api_keys={"secret-token-that-is-at-least-32-characters": {"subject": "reviewer-1", "roles": ["approver"]}})),
        base_url="http://test",
    ) as client:
        unauthorized = await client.get(f"/workflows/runs/{execution_id}/approvals")
        assert unauthorized.status_code == 401

        for _ in range(100):
            approvals = service.approvals(execution_id)
            if approvals:
                break
            await asyncio.sleep(0.005)

        headers = {"Authorization": "Bearer secret-token-that-is-at-least-32-characters"}
        listed = await client.get(
            f"/workflows/runs/{execution_id}/approvals", headers=headers
        )
        assert listed.status_code == 200
        approval_id = listed.json()[0]["approval_id"]

        decided = await client.post(
            f"/workflows/approvals/{approval_id}/decision",
            headers=headers,
            json={"approved": True},
        )

    assert decided.status_code == 200
    assert decided.json()["status"] == "approved"
    assert decided.json()["decided_by"] == "reviewer-1"



def test_approval_argument_redaction_handles_nested_sensitive_fields():
    from services.api.app import redact_approval_arguments, DEFAULT_APPROVAL_REDACTED_FIELDS

    original = {
        "api_key": "top-secret",
        "nested": {
            "Authorization": "Bearer hidden",
            "safe_value": "visible",
            "items": [{"refreshToken": "refresh-secret", "label": "public"}],
        },
    }
    redacted = redact_approval_arguments(original, DEFAULT_APPROVAL_REDACTED_FIELDS)

    assert redacted == {
        "api_key": "[REDACTED]",
        "nested": {
            "Authorization": "[REDACTED]",
            "safe_value": "visible",
            "items": [{"refreshToken": "[REDACTED]", "label": "public"}],
        },
    }
    assert original["api_key"] == "top-secret"
    assert original["nested"]["items"][0]["refreshToken"] == "refresh-secret"


@pytest.mark.asyncio
async def test_approval_api_redacts_secrets_but_preserves_tool_arguments():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    supplied_arguments = {
        "api_key": "private-api-key",
        "settings": {"password": "private-password", "region": "west"},
    }

    class ApprovalAwareRunner:
        async def run(self, agent, context):
            approved = await context.state["approval_handler"](
                agent.id, "publish", supplied_arguments
            )
            return AgentResult(agent.id, "published" if approved else "blocked")

    service = WorkflowExecutionService(ApprovalAwareRunner())
    execution_id = await service.start(
        WorkflowDefinition("Redaction", (Agent("publisher", "Publisher", "Publish"),)),
        "Publish",
        owner_id="reviewer-redaction",
    )
    token = "redaction-test-key-with-more-than-32-characters"
    async with AsyncClient(
        transport=ASGITransport(app=create_app(
            service,
            api_keys={token: {"subject": "reviewer-redaction", "roles": ["approver"]}},
        )),
        base_url="http://test",
    ) as client:
        for _ in range(100):
            if service.approvals(execution_id):
                break
            await asyncio.sleep(0.005)
        response = await client.get(
            f"/workflows/runs/{execution_id}/approvals",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200
    displayed = response.json()[0]["arguments"]
    assert displayed == {
        "api_key": "[REDACTED]",
        "settings": {"password": "[REDACTED]", "region": "west"},
    }
    persisted = service.approvals(execution_id)[0].arguments
    assert persisted == supplied_arguments
    assert "private-api-key" not in response.text
    assert "private-password" not in response.text

    await service.cancel(execution_id)


@pytest.mark.asyncio
async def test_cancelled_approval_is_retained_in_history():
    manager = ApprovalManager()
    waiting = asyncio.create_task(
        manager.request("run-cancel", "worker", "publish", {"item": "draft"})
    )
    for _ in range(100):
        requests = manager.list_for_execution("run-cancel")
        if requests:
            break
        await asyncio.sleep(0)

    assert len(requests) == 1
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting

    history = manager.list_for_execution("run-cancel")
    assert len(history) == 1
    assert history[0].status == "cancelled"
    assert manager.decide(history[0].approval_id, True) is None



@pytest.mark.asyncio
async def test_approval_decision_survives_manager_recreation(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'approval-history.db'}")
    manager = ApprovalManager(repository)
    waiting = asyncio.create_task(
        manager.request("persisted-run", "publisher", "publish", {"title": "Report"})
    )
    for _ in range(100):
        requests = manager.list_for_execution("persisted-run")
        if requests:
            break
        await asyncio.sleep(0)

    assert len(requests) == 1
    decision = manager.decide(requests[0].approval_id, True)
    assert decision is not None
    assert await waiting is True

    recreated_manager = ApprovalManager(repository)
    restored = recreated_manager.list_for_execution("persisted-run")
    assert len(restored) == 1
    assert restored[0].status == "approved"
    assert restored[0].decided_by is None
    assert restored[0].arguments == {"title": "Report"}
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_approval_decision_persists_authenticated_actor(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'approval-actor.db'}")
    manager = ApprovalManager(repository)
    waiting = asyncio.create_task(
        manager.request("actor-run", "publisher", "publish", {"title": "Report"})
    )
    for _ in range(100):
        requests = manager.list_for_execution("actor-run")
        if requests:
            break
        await asyncio.sleep(0)

    decided = manager.decide(
        requests[0].approval_id, True, decided_by="release-manager-7"
    )
    assert decided is not None
    assert decided.decided_by == "release-manager-7"
    assert await waiting is True

    restored = ApprovalManager(repository).list_for_execution("actor-run")
    assert restored[0].decided_by == "release-manager-7"
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_pending_approval_is_marked_interrupted_after_manager_restart(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'interrupted-approval.db'}")
    manager = ApprovalManager(repository)
    waiting = asyncio.create_task(
        manager.request("interrupted-run", "publisher", "publish", {"title": "Draft"})
    )
    for _ in range(100):
        requests = manager.list_for_execution("interrupted-run")
        if requests:
            break
        await asyncio.sleep(0)

    assert len(requests) == 1
    restarted_manager = ApprovalManager(repository)
    restored = restarted_manager.list_for_execution("interrupted-run")
    assert len(restored) == 1
    assert restored[0].status == "interrupted"

    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    repository.engine.dispose()



@pytest.mark.asyncio
async def test_service_restart_marks_inflight_workflow_interrupted(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'interrupted-run.db'}")
    entered = asyncio.Event()

    class WaitingRunner:
        async def run(self, agent, context):
            entered.set()
            await asyncio.Event().wait()

    first_service = WorkflowExecutionService(WaitingRunner(), repository)
    execution_id = await first_service.start(
        WorkflowDefinition("Restart recovery", (Agent("worker", "Worker", "Wait"),)),
        "Wait for restart",
    )
    await entered.wait()
    assert first_service.get(execution_id).status == "running"

    still_live_service = WorkflowExecutionService(WaitingRunner(), repository)
    assert still_live_service.get(execution_id).status == "running"

    # Simulate an expired worker lease before constructing the replacement service.
    lease = repository.get_execution_lease(execution_id)
    assert lease is not None
    assert repository.release_execution_lease(execution_id, lease["worker_id"]) is True
    restarted_service = WorkflowExecutionService(WaitingRunner(), repository)
    recovered = restarted_service.get(execution_id)
    assert recovered is not None
    assert recovered.status == "interrupted"
    assert recovered.finished_at is not None
    assert recovered.error == "Execution interrupted because its worker lease expired or was missing."

    await first_service.cancel(execution_id)
    repository.engine.dispose()



@pytest.mark.asyncio
async def test_tool_specific_approval_roles_are_enforced():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    class ApprovalAwareRunner:
        async def run(self, agent, context):
            await context.state["approval_handler"](
                agent.id, "deploy_production", {"version": "1.0"}
            )
            return AgentResult(agent.id, "done")

    service = WorkflowExecutionService(ApprovalAwareRunner())
    execution_id = await service.start(
        WorkflowDefinition("Role approval", (Agent("deployer", "Deployer", "Deploy"),)),
        "Deploy release",
        owner_id="release-admin",
    )
    for _ in range(100):
        requests = service.approvals(execution_id)
        if requests:
            break
        await asyncio.sleep(0.005)

    app = create_app(
        service,
        api_keys={
            "analyst-key-with-more-than-32-characters": {
                "subject": "analyst-1",
                "roles": ["approver"],
            },
            "release-admin-key-with-more-than-32-chars": {
                "subject": "release-admin",
                "roles": ["release-manager"],
            },
        },
        tool_approval_roles={"deploy_production": ["release-manager"]},
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        analyst_headers = {"Authorization": "Bearer analyst-key-with-more-than-32-characters"}
        manager_headers = {"Authorization": "Bearer release-admin-key-with-more-than-32-chars"}
        hidden = await client.get(
            f"/workflows/runs/{execution_id}/approvals", headers=analyst_headers
        )
        visible = await client.get(
            f"/workflows/runs/{execution_id}/approvals", headers=manager_headers
        )
        denied = await client.post(
            f"/workflows/approvals/{requests[0].approval_id}/decision",
            headers={"Authorization": "Bearer analyst-key-with-more-than-32-characters"},
            json={"approved": True},
        )
        allowed = await client.post(
            f"/workflows/approvals/{requests[0].approval_id}/decision",
            headers={"Authorization": "Bearer release-admin-key-with-more-than-32-chars"},
            json={"approved": True},
        )

    assert hidden.status_code == 404
    assert visible.status_code == 200 and len(visible.json()) == 1
    assert denied.status_code == 404
    assert allowed.status_code == 200



@pytest.mark.asyncio
async def test_api_key_activation_and_expiration_windows():
    from datetime import datetime, timedelta, timezone

    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    class EmptyRunner:
        async def run(self, agent, context):
            return AgentResult(agent.id, "done")

    now = datetime.now(timezone.utc)
    active_key = "active-api-key-with-more-than-32-characters"
    future_key = "future-api-key-with-more-than-32-characters"
    expired_key = "expired-api-key-with-more-than-32-characters"
    app = create_app(
        WorkflowExecutionService(EmptyRunner()),
        api_keys={
            active_key: {"subject": "active-user", "roles": [], "not_before": (now - timedelta(minutes=1)).isoformat(), "expires_at": (now + timedelta(minutes=5)).isoformat()},
            future_key: {"subject": "future-user", "roles": [], "not_before": (now + timedelta(minutes=5)).isoformat()},
            expired_key: {"subject": "expired-user", "roles": [], "expires_at": (now - timedelta(minutes=1)).isoformat()},
        },
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        active = await client.get("/workflows/runs", headers={"Authorization": f"Bearer {active_key}"})
        future = await client.get("/workflows/runs", headers={"Authorization": f"Bearer {future_key}"})
        expired = await client.get("/workflows/runs", headers={"Authorization": f"Bearer {expired_key}"})

    assert active.status_code == 200
    assert future.status_code == 401
    assert expired.status_code == 401


@pytest.mark.parametrize(
    "validity",
    [
        {"not_before": "not-a-date"},
        {"expires_at": "2027-01-01T00:00:00"},
        {"not_before": "2027-01-02T00:00:00Z", "expires_at": "2027-01-01T00:00:00Z"},
        {"expires_at": None},
    ],
)
def test_api_key_rejects_invalid_lifecycle_configuration(validity):
    from services.api.app import create_app

    token = "invalid-lifecycle-key-with-more-than-32-chars"
    with pytest.raises(ValueError):
        create_app(api_keys={token: {"subject": "user-1", "roles": [], **validity}})



@pytest.mark.asyncio
async def test_api_key_rotation_accepts_new_key_and_rejects_revoked_key():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    old_key = "old-api-key-for-rotation-with-more-than-32-chars"
    new_key = "new-api-key-for-rotation-with-more-than-32-chars"
    app = create_app(
        WorkflowExecutionService(type("Runner", (), {"run": lambda self, agent, context: None})()),
        api_keys={
            old_key: {"subject": "service-user", "roles": [], "revoked": True},
            new_key: {"subject": "service-user", "roles": []},
        },
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        old_response = await client.get("/workflows/runs", headers={"Authorization": f"Bearer {old_key}"})
        new_response = await client.get("/workflows/runs", headers={"Authorization": f"Bearer {new_key}"})

    assert old_response.status_code == 401
    assert new_response.status_code == 200


@pytest.mark.parametrize("revoked", ["true", 1, None])
def test_api_key_revocation_flag_must_be_boolean(revoked):
    from services.api.app import create_app

    token = "invalid-revocation-key-with-more-than-32-chars"
    with pytest.raises(ValueError):
        create_app(api_keys={token: {"subject": "user-1", "roles": [], "revoked": revoked}})



@pytest.mark.asyncio
async def test_admin_can_create_list_and_revoke_api_keys_without_restart():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    admin_key = "runtime-admin-key-with-more-than-32-characters"
    app = create_app(
        WorkflowExecutionService(type("Runner", (), {"run": lambda self, agent, context: None})()),
        api_keys={
            admin_key: {"subject": "platform-admin", "roles": ["admin"]},
            "ordinary-user-key-with-more-than-32-characters": {"subject": "ordinary-user", "roles": []},
        },
    )
    admin_headers = {"Authorization": f"Bearer {admin_key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post(
            "/admin/api-keys",
            headers=admin_headers,
            json={"subject": "new-worker", "roles": ["workflow-runner"]},
        )
        assert created.status_code == 201
        payload = created.json()
        issued_key = payload["api_key"]
        key_id = payload["key_id"]

        listed = await client.get("/admin/api-keys", headers=admin_headers)
        assert listed.status_code == 200
        assert any(item["key_id"] == key_id for item in listed.json())
        assert all("api_key" not in item for item in listed.json())

        accepted = await client.get(
            "/workflows/runs", headers={"Authorization": f"Bearer {issued_key}"}
        )
        assert accepted.status_code == 200

        revoked = await client.delete(f"/admin/api-keys/{key_id}", headers=admin_headers)
        rejected = await client.get(
            "/workflows/runs", headers={"Authorization": f"Bearer {issued_key}"}
        )
        assert revoked.status_code == 200
        assert rejected.status_code == 401


@pytest.mark.asyncio
async def test_non_admin_cannot_manage_api_keys():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    token = "ordinary-key-cannot-manage-keys-32chars"
    app = create_app(api_keys={token: {"subject": "ordinary-user", "roles": ["approver"]}})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/admin/api-keys", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_runtime_api_key_creation_validates_lifecycle_dates():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    token = "runtime-admin-validation-key-32chars-long"
    app = create_app(api_keys={token: {"subject": "admin", "roles": ["admin"]}})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/admin/api-keys",
            headers={"Authorization": f"Bearer {token}"},
            json={"subject": "temporary", "roles": [], "expires_at": "2027-01-01T00:00:00"},
        )
    assert response.status_code == 422



@pytest.mark.asyncio
async def test_runtime_api_keys_survive_app_recreation_and_keep_revocation(tmp_path):
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    from engine.persistence import WorkflowRepository

    database = WorkflowRepository(f"sqlite:///{tmp_path / 'api-keys.db'}")
    service = WorkflowExecutionService(
        type("Runner", (), {"run": lambda self, agent, context: None})(),
        repository=database,
    )
    admin_key = "persistent-admin-key-with-more-than-32-characters"
    bootstrap = {admin_key: {"subject": "admin", "roles": ["admin"]}}
    first_app = create_app(service, api_keys=bootstrap)

    async with AsyncClient(transport=ASGITransport(app=first_app), base_url="http://test") as client:
        created = await client.post(
            "/admin/api-keys",
            headers={"Authorization": f"Bearer {admin_key}"},
            json={"subject": "persistent-worker", "roles": ["runner"]},
        )
        assert created.status_code == 201
        new_key = created.json()["api_key"]
        key_id = created.json()["key_id"]

    second_app = create_app(service, api_keys=bootstrap)
    async with AsyncClient(transport=ASGITransport(app=second_app), base_url="http://test") as client:
        accepted = await client.get(
            "/workflows/runs", headers={"Authorization": f"Bearer {new_key}"}
        )
        assert accepted.status_code == 200
        revoked = await client.delete(
            f"/admin/api-keys/{key_id}",
            headers={"Authorization": f"Bearer {admin_key}"},
        )
        assert revoked.status_code == 200

    third_app = create_app(service, api_keys=bootstrap)
    async with AsyncClient(transport=ASGITransport(app=third_app), base_url="http://test") as client:
        rejected = await client.get(
            "/workflows/runs", headers={"Authorization": f"Bearer {new_key}"}
        )
    assert rejected.status_code == 401
    database.engine.dispose()


@pytest.mark.asyncio
async def test_admin_can_update_api_key_and_read_persistent_audit_history(tmp_path):
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    class EmptyRunner:
        async def run(self, agent, context):
            return AgentResult(agent.id, "done")

    database_url = f"sqlite:///{tmp_path / 'api-key-audit.db'}"
    service = WorkflowExecutionService(
        EmptyRunner(), repository=WorkflowRepository(database_url)
    )
    admin_token = "audit-admin-token-with-more-than-32-characters"
    app = create_app(
        service,
        api_keys={admin_token: {"subject": "root-admin", "roles": ["admin"]}},
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {admin_token}"},
    ) as client:
        created = await client.post(
            "/admin/api-keys",
            json={"subject": "service-user", "roles": ["reader"]},
        )
        assert created.status_code == 201
        key_id = created.json()["key_id"]

        updated = await client.patch(
            f"/admin/api-keys/{key_id}",
            json={"roles": ["reader", "approver"], "expires_at": "2027-12-31T23:59:59Z"},
        )
        assert updated.status_code == 200
        assert updated.json()["roles"] == ["reader", "approver"]

        events = await client.get(f"/admin/api-keys/{key_id}/events")

    assert events.status_code == 200
    assert [event["action"] for event in events.json()] == ["created", "updated"]
    assert all(event["actor_subject"] == "root-admin" for event in events.json())
    assert events.json()[1]["details"]["after"]["roles"] == ["reader", "approver"]


@pytest.mark.asyncio
async def test_api_key_update_rejects_invalid_expiry_and_empty_patch():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    token = "patch-admin-token-with-more-than-32-characters"
    app = create_app(api_keys={token: {"subject": "admin", "roles": ["admin"]}})
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        created = await client.post(
            "/admin/api-keys",
            json={"subject": "target", "roles": ["reader"]},
        )
        key_id = created.json()["key_id"]
        empty = await client.patch(f"/admin/api-keys/{key_id}", json={})
        invalid = await client.patch(
            f"/admin/api-keys/{key_id}",
            json={"expires_at": "not-a-time"},
        )

    assert empty.status_code == 422
    assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_api_key_changes_propagate_between_app_instances(tmp_path):
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    class EmptyRunner:
        async def run(self, agent, context):
            return AgentResult(agent.id, "done")

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'shared-api-keys.db'}")
    service = WorkflowExecutionService(EmptyRunner(), repository=repository)
    admin_token = "shared-admin-token-with-more-than-32-characters"
    bootstrap = {admin_token: {"subject": "root-admin", "roles": ["admin"]}}
    writer_app = create_app(service, api_keys=bootstrap)
    reader_app = create_app(service, api_keys=bootstrap)

    async with (
        AsyncClient(transport=ASGITransport(app=writer_app), base_url="http://writer") as writer,
        AsyncClient(transport=ASGITransport(app=reader_app), base_url="http://reader") as reader,
    ):
        created = await writer.post(
            "/admin/api-keys",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"subject": "cross-worker-user", "roles": ["reader"]},
        )
        assert created.status_code == 201
        target_token = created.json()["api_key"]

        # The second app was created before this key existed and has an empty local cache.
        denied_before_promotion = await reader.get(
            "/admin/api-keys", headers={"Authorization": f"Bearer {target_token}"}
        )
        assert denied_before_promotion.status_code == 403

        key_id = created.json()["key_id"]
        updated = await writer.patch(
            f"/admin/api-keys/{key_id}",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"roles": ["admin"]},
        )
        assert updated.status_code == 200

        promoted = await reader.get(
            "/admin/api-keys", headers={"Authorization": f"Bearer {target_token}"}
        )
        assert promoted.status_code == 200
        assert any(item["key_id"] == key_id for item in promoted.json())

        revoked = await writer.delete(
            f"/admin/api-keys/{key_id}",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert revoked.status_code == 200
        rejected = await reader.get(
            "/admin/api-keys", headers={"Authorization": f"Bearer {target_token}"}
        )
        assert rejected.status_code == 401

    repository.engine.dispose()

@pytest.mark.asyncio
async def test_approval_manager_can_retrieve_a_request_by_id(tmp_path):
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'approval-lookup.db'}")
    manager = ApprovalManager(repository)
    waiting = asyncio.create_task(
        manager.request("lookup-run", "worker", "publish", {"item": "report"})
    )
    for _ in range(100):
        requests = manager.list_for_execution("lookup-run")
        if requests:
            break
        await asyncio.sleep(0.005)

    assert len(requests) == 1
    approval_id = requests[0].approval_id
    retrieved = manager.get(approval_id)
    assert retrieved is not None
    assert retrieved.status == "pending"
    assert retrieved.execution_id == "lookup-run"

    decision = manager.decide(approval_id, True, decided_by="reviewer")
    assert decision is not None
    assert await waiting is True


@pytest.mark.asyncio
async def test_approval_decision_from_another_manager_process_is_observed_by_waiter(tmp_path):
    from datetime import datetime, timezone

    from engine.workflows.service import ExecutionSnapshot

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'cross-process-approval.db'}")
    execution_id = "cross-process-approval"
    repository.save_execution(
        ExecutionSnapshot(
            execution_id=execution_id,
            workflow_name="Approval workflow",
            status="running",
            task="Wait for approval.",
            started_at=datetime.now(timezone.utc),
            finished_at=None,
        ),
        {"name": "Approval workflow", "agents": []},
        owner_id="owner",
    )
    assert repository.acquire_execution_lease(
        execution_id, "worker-a", 60
    ) is True

    worker_manager = ApprovalManager(repository, poll_interval_seconds=0.01)
    waiting = asyncio.create_task(
        worker_manager.request(
            execution_id, "publisher", "publish", {"title": "Report"}
        )
    )
    for _ in range(100):
        requests = worker_manager.list_for_execution(execution_id)
        if requests:
            break
        await asyncio.sleep(0.005)

    assert len(requests) == 1
    # A second API process must not interrupt an approval while the owning worker lease is live.
    api_manager = ApprovalManager(repository, poll_interval_seconds=0.01)
    assert api_manager.get(requests[0].approval_id).status == "pending"
    decision = api_manager.decide(
        requests[0].approval_id, True, decided_by="remote-reviewer"
    )
    assert decision is not None and decision.status == "approved"
    assert await asyncio.wait_for(waiting, timeout=1) is True
    assert worker_manager.get(requests[0].approval_id).decided_by == "remote-reviewer"

    repository.release_execution_lease(execution_id, "worker-a")
    repository.engine.dispose()
