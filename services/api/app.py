import asyncio
import json
import hmac
import os
import hashlib
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from engine.agents.base import Agent, AgentCondition
from engine.runtime import create_default_workflow_service
from engine.execution.errors import WorkflowValidationError
from engine.workflows import WorkflowDefinition, WorkflowExecutionService, WorkflowMode


class AgentConditionRequest(BaseModel):
    source_agent_id: str = Field(min_length=1)
    field_path: str = Field(min_length=1)
    equals: Any


class AgentRequest(BaseModel):
    id: str
    name: str
    instructions: str
    model: str | None = None
    tools: list[str] = Field(default_factory=list)
    max_retries: int = Field(default=0, ge=0)
    timeout_seconds: float | None = Field(default=None, gt=0)
    condition: AgentConditionRequest | None = None
    depends_on: list[str] = Field(default_factory=list)


DEFAULT_APPROVAL_REDACTED_FIELDS = frozenset({
    "password",
    "passwd",
    "secret",
    "clientsecret",
    "apikey",
    "token",
    "accesstoken",
    "refreshtoken",
    "authorization",
    "privatekey",
    "credential",
    "credentials",
})


def redact_approval_arguments(
    value: Any, sensitive_fields: set[str] | frozenset[str]
) -> Any:
    """Return a display-safe copy without changing the arguments used by tools."""
    normalized_fields = {
        "".join(character for character in field.casefold() if character.isalnum())
        for field in sensitive_fields
    }
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            normalized_key = "".join(
                character for character in str(key).casefold() if character.isalnum()
            )
            redacted[key] = (
                "[REDACTED]"
                if normalized_key in normalized_fields
                else redact_approval_arguments(item, sensitive_fields)
            )
        return redacted
    if isinstance(value, list):
        return [redact_approval_arguments(item, sensitive_fields) for item in value]
    if isinstance(value, tuple):
        return [redact_approval_arguments(item, sensitive_fields) for item in value]
    return value


class ApprovalDecisionRequest(BaseModel):
    approved: bool


class ApiKeyCreateRequest(BaseModel):
    subject: str = Field(min_length=1, max_length=255)
    roles: list[str] = Field(default_factory=list)
    not_before: str | None = None
    expires_at: str | None = None


class ApiKeyUpdateRequest(BaseModel):
    subject: str | None = Field(default=None, min_length=1, max_length=255)
    roles: list[str] | None = None
    not_before: str | None = None
    expires_at: str | None = None


class WorkflowDefinitionRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    mode: WorkflowMode = WorkflowMode.SEQUENTIAL
    agents: list[AgentRequest] = Field(min_length=1)
    max_concurrency: int = Field(default=10, ge=1)
    timeout_seconds: float | None = Field(default=None, gt=0)
    canvas: dict[str, Any] | None = None


class WorkflowRunRequest(BaseModel):
    name: str
    task: str
    mode: WorkflowMode = WorkflowMode.SEQUENTIAL
    agents: list[AgentRequest]
    max_concurrency: int = Field(default=10, ge=1)
    timeout_seconds: float | None = Field(default=None, gt=0)


def _parse_api_key_timestamp(principal: dict[str, Any], field: str) -> datetime | None:
    if field not in principal:
        return None
    raw_timestamp = principal[field]
    if not isinstance(raw_timestamp, str):
        raise ValueError(f"API key {field} must be an ISO 8601 timestamp string.")
    try:
        parsed = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"API key {field} must be a valid ISO 8601 timestamp.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"API key {field} must include a timezone.")
    return parsed.astimezone(timezone.utc)


def create_app(
    workflow_service: WorkflowExecutionService | None = None,
    *,
    api_keys: dict[str, dict[str, Any]] | None = None,
    tool_approval_roles: dict[str, list[str]] | None = None,
    approval_redacted_fields: set[str] | None = None,
    auto_resume_interrupted: bool = True,
    cors_origins: list[str] | None = None,
) -> FastAPI:
    application = FastAPI(
        title="Agent Platform API",
        version="0.2.0",
        description="Build and orchestrate collaborative AI agents.",
    )
    configured_origins = cors_origins
    if configured_origins is None:
        raw_origins = os.environ.get(
            "AGENT_PLATFORM_CORS_ORIGINS",
            "http://localhost:5173,http://127.0.0.1:5173",
        )
        configured_origins = [origin.strip() for origin in raw_origins.split(",") if origin.strip()]
    if not isinstance(configured_origins, list) or not all(
        isinstance(origin, str) and origin.strip() and origin != "*"
        for origin in configured_origins
    ):
        raise ValueError("CORS origins must be a list of explicit, non-empty origins; wildcard origins are not allowed.")
    application.add_middleware(
        CORSMiddleware,
        allow_origins=configured_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )
    application.state.workflow_service = workflow_service
    application.state.auto_resume_interrupted = auto_resume_interrupted

    @application.on_event("startup")
    async def start_interrupted_workflow_recovery() -> None:
        service = application.state.workflow_service
        if service is None or not application.state.auto_resume_interrupted:
            return

        async def recovery_loop() -> None:
            while True:
                try:
                    application.state.workflow_recovery_report = (
                        await service.recover_interrupted_executions()
                    )
                except Exception as exc:
                    application.state.workflow_recovery_report = {"error": str(exc)}
                await asyncio.sleep(service.lease_heartbeat_interval_seconds)

        application.state.workflow_recovery_task = asyncio.create_task(
            recovery_loop(), name="agent-platform-workflow-recovery"
        )

    @application.on_event("shutdown")
    async def stop_interrupted_workflow_recovery() -> None:
        task = getattr(application.state, "workflow_recovery_task", None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    configured_keys = api_keys
    if configured_keys is None:
        raw_keys = os.environ.get("AGENT_PLATFORM_API_KEYS", "{}")
        try:
            configured_keys = json.loads(raw_keys)
        except json.JSONDecodeError as exc:
            raise ValueError("AGENT_PLATFORM_API_KEYS must be valid JSON.") from exc
    if not isinstance(configured_keys, dict):
        raise ValueError("AGENT_PLATFORM_API_KEYS must be a JSON object.")
    key_records: dict[str, dict[str, Any]] = {}
    for token, principal in configured_keys.items():
        if not isinstance(token, str) or len(token) < 32:
            raise ValueError("Every API key must be a string of at least 32 characters.")
        if (
            not isinstance(principal, dict)
            or not isinstance(principal.get("subject"), str)
            or not principal["subject"].strip()
            or not isinstance(principal.get("roles"), list)
            or not all(isinstance(role, str) and role for role in principal["roles"])
        ):
            raise ValueError("Each API key must map to a subject and a list of roles.")
        if "revoked" in principal and not isinstance(principal["revoked"], bool):
            raise ValueError("API key revoked must be a boolean.")
        key_id = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
        key_records[key_id] = {
            "key_id": key_id,
            "token_digest": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "principal": {key: value for key, value in principal.items() if key not in {"revoked", "not_before", "expires_at"}},
            "not_before": _parse_api_key_timestamp(principal, "not_before"),
            "expires_at": _parse_api_key_timestamp(principal, "expires_at"),
            "revoked": principal.get("revoked", False),
            "managed": False,
        }
        record = key_records[key_id]
        if record["not_before"] is not None and record["expires_at"] is not None and record["not_before"] >= record["expires_at"]:
            raise ValueError("API key not_before must be earlier than expires_at.")
    repository = workflow_service.repository if workflow_service is not None else None
    if repository is not None:
        for record in key_records.values():
            repository.save_api_key(record, only_if_missing=True)
        persisted_records = repository.list_api_keys()
        key_records = {record["key_id"]: record for record in persisted_records}
    application.state.api_key_repository = repository
    application.state.api_key_records = key_records

    configured_tool_roles = tool_approval_roles
    if configured_tool_roles is None:
        raw_roles = os.environ.get("AGENT_PLATFORM_TOOL_APPROVAL_ROLES", "{}")
        try:
            configured_tool_roles = json.loads(raw_roles)
        except json.JSONDecodeError as exc:
            raise ValueError("AGENT_PLATFORM_TOOL_APPROVAL_ROLES must be valid JSON.") from exc
    if not isinstance(configured_tool_roles, dict) or not all(
        isinstance(tool, str) and isinstance(roles, list)
        and all(isinstance(role, str) and role for role in roles)
        for tool, roles in configured_tool_roles.items()
    ):
        raise ValueError("Tool approval roles must map tool names to lists of role names.")
    application.state.tool_approval_roles = configured_tool_roles
    configured_redacted_fields = approval_redacted_fields or set(DEFAULT_APPROVAL_REDACTED_FIELDS)
    if not isinstance(configured_redacted_fields, set) or not all(
        isinstance(field, str) and field.strip() for field in configured_redacted_fields
    ):
        raise ValueError("approval_redacted_fields must be a set of non-empty field names.")
    application.state.approval_redacted_fields = configured_redacted_fields

    def authenticate_api_key(provided: str | None) -> dict[str, Any]:
        if not provided or not provided.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="A Bearer API key is required.")
        candidate_digest = hashlib.sha256(provided[7:].encode("utf-8")).hexdigest()
        repository = application.state.api_key_repository
        if repository is not None:
            matched = repository.get_api_key_by_digest(candidate_digest)
            if matched is not None:
                application.state.api_key_records[matched["key_id"]] = matched
        else:
            if not application.state.api_key_records:
                raise HTTPException(status_code=503, detail="API-key authentication is not configured.")
            matched = next(
                (
                    record for record in application.state.api_key_records.values()
                    if hmac.compare_digest(candidate_digest, record["token_digest"])
                ),
                None,
            )
        if matched is None or matched["revoked"]:
            raise HTTPException(status_code=401, detail="Invalid or inactive API key.")
        now = datetime.now(timezone.utc)
        if (matched["not_before"] is not None and now < matched["not_before"]) or (
            matched["expires_at"] is not None and now >= matched["expires_at"]
        ):
            raise HTTPException(status_code=401, detail="Invalid or inactive API key.")
        return matched["principal"]

    def authenticate_approver(provided: str | None) -> dict[str, Any]:
        principal = authenticate_api_key(provided)
        roles = set(principal["roles"])
        configured_roles = {
            role
            for required_roles in application.state.tool_approval_roles.values()
            for role in required_roles
        }
        if not ({"approver", "admin"} | configured_roles) & roles:
            raise HTTPException(status_code=403, detail="An approval role is required.")
        return principal

    def require_tool_approval_role(principal: dict[str, Any], tool_name: str) -> None:
        required = set(application.state.tool_approval_roles.get(tool_name, ["approver"]))
        roles = set(principal["roles"])
        if "admin" not in roles and not (required & roles):
            raise HTTPException(status_code=403, detail="You are not authorized to approve this tool.")

    def require_execution_owner(service: WorkflowExecutionService, execution_id: str, principal: dict[str, Any]) -> dict[str, Any]:
        record = service.repository.get_execution(execution_id)
        if record is None or record.get("owner_id") != principal["subject"]:
            # Do not reveal whether another user's execution ID exists.
            raise HTTPException(status_code=404, detail="Workflow execution not found.")
        return record

    @application.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    def require_api_key_admin(principal: dict[str, Any]) -> None:
        if "admin" not in set(principal["roles"]):
            raise HTTPException(status_code=403, detail="An admin role is required.")

    @application.get("/admin/api-keys", tags=["admin"])
    async def list_api_keys(authorization: str | None = Header(default=None)) -> list[dict[str, Any]]:
        principal = authenticate_api_key(authorization)
        require_api_key_admin(principal)
        records = (
            application.state.api_key_repository.list_api_keys()
            if application.state.api_key_repository is not None
            else list(application.state.api_key_records.values())
        )
        return [
            {
                "key_id": record["key_id"],
                "subject": record["principal"]["subject"],
                "roles": record["principal"]["roles"],
                "not_before": record["not_before"].isoformat() if record["not_before"] else None,
                "expires_at": record["expires_at"].isoformat() if record["expires_at"] else None,
                "revoked": record["revoked"],
                "managed": record["managed"],
            }
            for record in records
        ]

    @application.post("/admin/api-keys", tags=["admin"], status_code=201)
    async def create_api_key(
        request: ApiKeyCreateRequest,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        principal = authenticate_api_key(authorization)
        require_api_key_admin(principal)
        if not all(isinstance(role, str) and role.strip() for role in request.roles):
            raise HTTPException(status_code=422, detail="Roles must be non-empty strings.")
        try:
            not_before = _parse_api_key_timestamp({"not_before": request.not_before}, "not_before") if request.not_before is not None else None
            expires_at = _parse_api_key_timestamp({"expires_at": request.expires_at}, "expires_at") if request.expires_at is not None else None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not_before is not None and expires_at is not None and not_before >= expires_at:
            raise HTTPException(status_code=422, detail="not_before must be earlier than expires_at.")
        token = secrets.token_urlsafe(48)
        key_id = uuid.uuid4().hex[:16]
        record = {
            "key_id": key_id,
            "token_digest": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "principal": {"subject": request.subject.strip(), "roles": request.roles},
            "not_before": not_before,
            "expires_at": expires_at,
            "revoked": False,
            "managed": True,
        }
        application.state.api_key_records[key_id] = record
        if application.state.api_key_repository is not None:
            application.state.api_key_repository.save_api_key(record)
            application.state.api_key_repository.add_api_key_event(
                key_id, principal["subject"], "created",
                {"subject": record["principal"]["subject"], "roles": record["principal"]["roles"]},
            )
        return {
            "key_id": key_id,
            "api_key": token,
            "subject": request.subject.strip(),
            "roles": request.roles,
            "not_before": not_before.isoformat() if not_before else None,
            "expires_at": expires_at.isoformat() if expires_at else None,
        }

    @application.patch("/admin/api-keys/{key_id}", tags=["admin"])
    async def update_api_key(
        key_id: str,
        request: ApiKeyUpdateRequest,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        principal = authenticate_api_key(authorization)
        require_api_key_admin(principal)
        repository = application.state.api_key_repository
        record = repository.get_api_key(key_id) if repository is not None else application.state.api_key_records.get(key_id)
        if record is None:
            raise HTTPException(status_code=404, detail="API key not found.")
        application.state.api_key_records[key_id] = record
        changes = request.model_dump(exclude_unset=True)
        if not changes:
            raise HTTPException(status_code=422, detail="At least one API-key field must be supplied.")
        if "subject" in changes and (
            not isinstance(changes["subject"], str) or not changes["subject"].strip()
        ):
            raise HTTPException(status_code=422, detail="Subject must be a non-empty string.")
        if "roles" in changes and (
            changes["roles"] is None
            or not all(isinstance(role, str) and role.strip() for role in changes["roles"])
        ):
            raise HTTPException(status_code=422, detail="Roles must be non-empty strings.")
        try:
            not_before = (
                _parse_api_key_timestamp({"not_before": changes["not_before"]}, "not_before")
                if changes.get("not_before") is not None
                else None if "not_before" in changes else record["not_before"]
            )
            expires_at = (
                _parse_api_key_timestamp({"expires_at": changes["expires_at"]}, "expires_at")
                if changes.get("expires_at") is not None
                else None if "expires_at" in changes else record["expires_at"]
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not_before is not None and expires_at is not None and not_before >= expires_at:
            raise HTTPException(status_code=422, detail="not_before must be earlier than expires_at.")
        before = {
            "subject": record["principal"]["subject"],
            "roles": list(record["principal"]["roles"]),
            "not_before": record["not_before"].isoformat() if record["not_before"] else None,
            "expires_at": record["expires_at"].isoformat() if record["expires_at"] else None,
        }
        if "subject" in changes:
            record["principal"]["subject"] = changes["subject"].strip()
        if "roles" in changes:
            record["principal"]["roles"] = changes["roles"]
        record["not_before"] = not_before
        record["expires_at"] = expires_at
        if application.state.api_key_repository is not None:
            application.state.api_key_repository.save_api_key(record)
            application.state.api_key_repository.add_api_key_event(
                key_id, principal["subject"], "updated",
                {"before": before, "after": {
                    "subject": record["principal"]["subject"],
                    "roles": record["principal"]["roles"],
                    "not_before": not_before.isoformat() if not_before else None,
                    "expires_at": expires_at.isoformat() if expires_at else None,
                }},
            )
        return {
            "key_id": key_id,
            "subject": record["principal"]["subject"],
            "roles": record["principal"]["roles"],
            "not_before": not_before.isoformat() if not_before else None,
            "expires_at": expires_at.isoformat() if expires_at else None,
        }

    @application.get("/admin/api-keys/{key_id}/events", tags=["admin"])
    async def api_key_events(
        key_id: str,
        authorization: str | None = Header(default=None),
    ) -> list[dict[str, Any]]:
        principal = authenticate_api_key(authorization)
        require_api_key_admin(principal)
        repository = application.state.api_key_repository
        exists = (
            repository.get_api_key(key_id) is not None
            if repository is not None
            else key_id in application.state.api_key_records
        )
        if not exists:
            raise HTTPException(status_code=404, detail="API key not found.")
        if repository is None:
            return []
        return repository.list_api_key_events(key_id)

    @application.delete("/admin/api-keys/{key_id}", tags=["admin"])
    async def revoke_api_key(
        key_id: str,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        principal = authenticate_api_key(authorization)
        require_api_key_admin(principal)
        repository = application.state.api_key_repository
        record = repository.get_api_key(key_id) if repository is not None else application.state.api_key_records.get(key_id)
        if record is None:
            raise HTTPException(status_code=404, detail="API key not found.")
        application.state.api_key_records[key_id] = record
        record["revoked"] = True
        if application.state.api_key_repository is not None:
            application.state.api_key_repository.revoke_api_key(key_id)
            application.state.api_key_repository.add_api_key_event(
                key_id, principal["subject"], "revoked", {}
            )
        return {"key_id": key_id, "revoked": True}

    @application.post("/workflows/runs", tags=["workflows"], status_code=202)
    async def start_workflow(
        request: WorkflowRunRequest,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        principal = authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        try:
            definition = WorkflowDefinition(
                name=request.name,
                agents=tuple(
                    Agent(
                        id=item.id,
                        name=item.name,
                        instructions=item.instructions,
                        model=item.model,
                        tools=tuple(item.tools),
                        depends_on=tuple(item.depends_on),
                        max_retries=item.max_retries,
                        timeout_seconds=item.timeout_seconds,
                        condition=(
                            AgentCondition(
                                source_agent_id=item.condition.source_agent_id,
                                field_path=item.condition.field_path,
                                equals=item.condition.equals,
                            )
                            if item.condition is not None else None
                        ),
                    )
                    for item in request.agents
                ),
                mode=request.mode,
                max_concurrency=request.max_concurrency,
                timeout_seconds=request.timeout_seconds,
            )
            execution_id = await service.start(definition, request.task, owner_id=principal["subject"])
        except (ValueError, WorkflowValidationError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"execution_id": execution_id, "status": "queued", "workflow_version": service.get(execution_id).workflow_version}

    def build_workflow_definition(request: WorkflowDefinitionRequest) -> WorkflowDefinition:
        return WorkflowDefinition(
            name=request.name,
            agents=tuple(
                Agent(
                    id=item.id,
                    name=item.name,
                    instructions=item.instructions,
                    model=item.model,
                    tools=tuple(item.tools),
                    depends_on=tuple(item.depends_on),
                    max_retries=item.max_retries,
                    timeout_seconds=item.timeout_seconds,
                    condition=(
                        AgentCondition(
                            source_agent_id=item.condition.source_agent_id,
                            field_path=item.condition.field_path,
                            equals=item.condition.equals,
                        )
                        if item.condition is not None else None
                    ),
                )
                for item in request.agents
            ),
            mode=request.mode,
            max_concurrency=request.max_concurrency,
            timeout_seconds=request.timeout_seconds,
        )

    @application.get("/tools", tags=["tools"])
    async def list_available_tools(
        authorization: str | None = Header(default=None),
    ) -> list[dict[str, Any]]:
        authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        runner = service.runner
        registry = getattr(runner, "tool_registry", None)
        permissions = getattr(runner, "permissions", None)
        if registry is None or permissions is None:
            return []
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
                "requires_approval": tool.requires_approval,
            }
            for tool in registry.list()
            if permissions.allows(tool.name)
        ]

    @application.get("/workflows/definitions", tags=["workflows"])
    async def list_workflow_definitions(
        authorization: str | None = Header(default=None),
    ) -> list[dict[str, Any]]:
        principal = authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        return [
            {
                "name": item["name"],
                "version": item["version"],
                "created_at": item["created_at"].isoformat(),
                "definition": item["definition"],
            }
            for item in service.list_definitions(owner_id=principal["subject"])
        ]

    @application.post("/workflows/definitions", tags=["workflows"], status_code=201)
    async def create_workflow_definition(
        request: WorkflowDefinitionRequest,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        principal = authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        try:
            definition = build_workflow_definition(request)
            version = service.save_definition(
                definition, owner_id=principal["subject"], canvas=request.canvas
            )
        except (ValueError, WorkflowValidationError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        definition_data = service._definition_data(definition)
        if request.canvas is not None:
            definition_data["canvas"] = request.canvas
        return {"name": definition.name, "version": version, "definition": definition_data}

    @application.get("/workflows/definitions/{name}", tags=["workflows"])
    async def get_workflow_definition(
        name: str,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        principal = authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        item = service.get_latest_definition(name, owner_id=principal["subject"])
        if item is None:
            raise HTTPException(status_code=404, detail="Workflow definition not found.")
        return {
            "name": item["name"],
            "version": item["version"],
            "created_at": item["created_at"].isoformat(),
            "definition": item["definition"],
        }

    @application.put("/workflows/definitions/{name}", tags=["workflows"])
    async def update_workflow_definition(
        name: str,
        request: WorkflowDefinitionRequest,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        principal = authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        if request.name != name:
            raise HTTPException(status_code=422, detail="Definition name must match the URL name.")
        try:
            definition = build_workflow_definition(request)
            version = service.save_definition(
                definition, owner_id=principal["subject"], canvas=request.canvas
            )
        except (ValueError, WorkflowValidationError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        definition_data = service._definition_data(definition)
        if request.canvas is not None:
            definition_data["canvas"] = request.canvas
        return {"name": definition.name, "version": version, "definition": definition_data}

    @application.get("/workflows/definitions/{name}/versions", tags=["workflows"])
    async def list_workflow_versions(
        name: str,
        authorization: str | None = Header(default=None),
    ) -> list[dict[str, Any]]:
        principal = authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        return [
            {
                "name": item["name"],
                "version": item["version"],
                "created_at": item["created_at"].isoformat(),
            }
            for item in service.list_definition_versions(name, owner_id=principal["subject"])
        ]

    @application.get("/workflows/definitions/{name}/versions/{version}", tags=["workflows"])
    async def get_workflow_version(
        name: str,
        version: int,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        principal = authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        if version < 1:
            raise HTTPException(status_code=422, detail="Workflow version must be positive.")
        definition = service.get_definition_version(
            name, version, owner_id=principal["subject"]
        )
        if definition is None:
            raise HTTPException(status_code=404, detail="Workflow version not found.")
        return {"name": name, "version": version, "definition": definition}

    @application.get("/workflows/runs", tags=["workflows"])
    async def list_workflows(
        limit: int = 50,
        authorization: str | None = Header(default=None),
    ) -> list[dict[str, Any]]:
        principal = authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        if limit < 1 or limit > 200:
            raise HTTPException(status_code=422, detail="Limit must be between 1 and 200.")
        return [
            {
                "execution_id": item["execution_id"],
                "workflow_name": item["workflow_name"],
                "workflow_version": item["workflow_version"],
                "status": item["status"],
                "task": item["task"],
                "started_at": item["started_at"].isoformat(),
                "finished_at": item["finished_at"].isoformat() if item["finished_at"] else None,
                "results": [
                    {key: value for key, value in result.items() if key != "usage" or value is not None}
                    for result in item["results"]
                ],
                "error": item["error"],
            }
            for item in service.list_executions(limit, owner_id=principal["subject"])
        ]

    @application.get("/workflows/runs/{execution_id}", tags=["workflows"])
    async def get_workflow(
        execution_id: str,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        principal = authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        require_execution_owner(service, execution_id, principal)
        snapshot = service.get(execution_id)
        return {
            "execution_id": snapshot.execution_id,
            "workflow_name": snapshot.workflow_name,
            "workflow_version": snapshot.workflow_version,
            "definition": service.definition_for_execution(execution_id),
            "status": snapshot.status,
            "task": snapshot.task,
            "started_at": snapshot.started_at.isoformat(),
            "finished_at": snapshot.finished_at.isoformat() if snapshot.finished_at else None,
            "results": [
                {**{"agent_id": result.agent_id, "output": result.output}, **({"usage": result.usage} if result.usage is not None else {})}
                for result in snapshot.results
            ],
            "error": snapshot.error,
        }

    @application.post("/workflows/runs/{execution_id}/resume", tags=["workflows"], status_code=202)
    async def resume_workflow(
        execution_id: str,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        principal = authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        require_execution_owner(service, execution_id, principal)
        try:
            resumed = await service.resume(
                execution_id, owner_id=principal["subject"]
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not resumed:
            raise HTTPException(
                status_code=409,
                detail="Only interrupted workflows can be resumed, and the workflow must not already be active.",
            )
        return {"execution_id": execution_id, "status": "queued"}

    @application.get("/workflows/runs/{execution_id}/events/history", tags=["workflows"])
    async def get_workflow_event_history(
        execution_id: str,
        authorization: str | None = Header(default=None),
    ) -> list[dict[str, Any]]:
        principal = authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        require_execution_owner(service, execution_id, principal)
        return [
            {
                "name": event.name,
                "timestamp": event.timestamp.isoformat(),
                "workflow_id": event.workflow_id,
                "agent_id": event.agent_id,
                "data": event.data,
            }
            for event in (service.events(execution_id) or ())
        ]

    @application.get("/workflows/runs/{execution_id}/events", tags=["workflows"])
    async def stream_workflow_events(
        execution_id: str,
        authorization: str | None = Header(default=None),
    ) -> StreamingResponse:
        principal = authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        require_execution_owner(service, execution_id, principal)

        async def event_stream():
            async for event in service.stream(execution_id):
                payload = {
                    "name": event.name,
                    "timestamp": event.timestamp.isoformat(),
                    "workflow_id": event.workflow_id,
                    "agent_id": event.agent_id,
                    "data": event.data,
                }
                yield f"data: {json.dumps(payload, default=str)}\n\n"

        return StreamingResponse(event_stream(), media_type="text/event-stream")


    @application.get("/workflows/runs/{execution_id}/approvals", tags=["approvals"])
    async def list_workflow_approvals(
        execution_id: str,
        authorization: str | None = Header(default=None),
    ) -> list[dict[str, Any]]:
        principal = authenticate_approver(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        require_execution_owner(service, execution_id, principal)
        approvals = service.approvals(execution_id)
        visible = []
        for item in approvals:
            required = set(application.state.tool_approval_roles.get(item.tool_name, ["approver"]))
            roles = set(principal["roles"])
            if "admin" in roles or required & roles:
                visible.append(item)
        return [
            {
                "approval_id": item.approval_id,
                "execution_id": item.execution_id,
                "agent_id": item.agent_id,
                "tool_name": item.tool_name,
                "arguments": redact_approval_arguments(
                    item.arguments, application.state.approval_redacted_fields
                ),
                "status": item.status,
                "created_at": item.created_at.isoformat(),
                "resolved_at": item.resolved_at.isoformat() if item.resolved_at else None,
                "decided_by": item.decided_by,
            }
            for item in visible
        ]

    @application.post("/workflows/approvals/{approval_id}/decision", tags=["approvals"])
    async def decide_workflow_approval(
        approval_id: str,
        request: ApprovalDecisionRequest,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        principal = authenticate_approver(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        target = service.get_approval(approval_id)
        if target is None or target.status != "pending":
            raise HTTPException(status_code=404, detail="Pending approval not found or already decided.")
        require_execution_owner(service, target.execution_id, principal)
        require_tool_approval_role(principal, target.tool_name)
        approval = await service.decide_approval(
            approval_id, request.approved, decided_by=principal["subject"]
        )
        if approval is None:
            raise HTTPException(status_code=404, detail="Pending approval not found or already decided.")
        return {
            "approval_id": approval.approval_id,
            "execution_id": approval.execution_id,
            "status": approval.status,
            "decided_by": approval.decided_by,
            "resolved_at": approval.resolved_at.isoformat() if approval.resolved_at else None,
        }

    @application.delete("/workflows/runs/{execution_id}", tags=["workflows"])
    async def cancel_workflow(
        execution_id: str,
        authorization: str | None = Header(default=None),
    ) -> dict[str, bool]:
        principal = authenticate_api_key(authorization)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        require_execution_owner(service, execution_id, principal)
        return {"cancelled": await service.cancel(execution_id)}

    return application


app = create_app(create_default_workflow_service())
