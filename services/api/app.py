"""HTTP entry point for Agent Platform."""
from fastapi import FastAPI

app = FastAPI(
    title="Agent Platform API",
    version="0.1.0",
    description="API for building and orchestrating collaborative AI agents.",
)


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    """Return service health."""
    return {"status": "ok", "service": "agent-platform"}
