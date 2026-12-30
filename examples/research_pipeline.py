"""Start a three-agent research pipeline through the HTTP API.

Run the API with model configuration, then execute this file with Python.
"""

import asyncio
import json
import os

import httpx


API_URL = "http://127.0.0.1:8000"
API_KEY = os.environ.get("AGENT_PLATFORM_CLIENT_API_KEY", "").strip()


async def main() -> None:
    if not API_KEY:
        raise RuntimeError(
            "Set AGENT_PLATFORM_CLIENT_API_KEY to an API key configured by the server."
        )
    headers = {"Authorization": f"Bearer {API_KEY}"}
    payload = {
        "name": "Research and writing pipeline",
        "task": "Explain how multi-agent AI systems can improve software testing.",
        "mode": "sequential",
        "agents": [
            {
                "id": "researcher",
                "name": "Researcher",
                "instructions": (
                    "Identify key approaches, benefits, limitations, and concrete "
                    "examples. Return concise, evidence-oriented findings."
                ),
            },
            {
                "id": "analyst",
                "name": "Analyst",
                "instructions": (
                    "Use the researcher's findings and the original task. Compare "
                    "the approaches, identify trade-offs, and produce a structured "
                    "analysis with recommendations."
                ),
            },
            {
                "id": "writer",
                "name": "Writer",
                "instructions": (
                    "Turn the research and analysis into a clear report with a "
                    "title, summary, main sections, and conclusion. Do not invent "
                    "sources or facts."
                ),
            },
        ],
    }

    async with httpx.AsyncClient(base_url=API_URL, timeout=180) as client:
        response = await client.post("/workflows/runs", json=payload, headers=headers)
        response.raise_for_status()
        execution_id = response.json()["execution_id"]
        print(f"Execution: {execution_id}")

        while True:
            status_response = await client.get(f"/workflows/runs/{execution_id}", headers=headers)
            status_response.raise_for_status()
            snapshot = status_response.json()
            print(f"Status: {snapshot['status']}")
            if snapshot["status"] in {"completed", "failed", "cancelled", "timed_out", "interrupted"}:
                break
            await asyncio.sleep(1)

        if snapshot["status"] != "completed":
            raise RuntimeError(snapshot.get("error") or snapshot["status"])

        for result in snapshot["results"]:
            print(f"\n--- {result['agent_id']} ---")
            output = result["output"]
            print(json.dumps(output, indent=2, ensure_ascii=False) if isinstance(output, (dict, list)) else output)


if __name__ == "__main__":
    asyncio.run(main())
