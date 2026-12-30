class WorkflowError(Exception):
    pass


class WorkflowValidationError(WorkflowError):
    pass


class AgentExecutionError(WorkflowError):
    def __init__(self, agent_id: str, message: str):
        self.agent_id = agent_id
        super().__init__(f"Agent {agent_id!r} failed: {message}")
