import json, urllib.request, os
from core.axiom0_kernel import proposal


def suggest():
    try:
        from pydantic import BaseModel, Field, ConfigDict
    except ImportError:
        raise ValueError(
            "Install Pydantic 2 for Ollama. Manual controls remain available."
        )

    class ChopProposal(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid")
        threshold: int = Field(ge=5, le=85)
        gap: int = Field(ge=40, le=600)

    schema = ChopProposal.model_json_schema()
    payload = {
        "model": os.getenv("ELI_MODEL", "llama3.2"),
        "format": schema,
        "options": {"temperature": 0},
        "stream": False,
        "prompt": "Propose RMS threshold percent and minimum gap in milliseconds for a drum break. Return threshold and gap only.",
    }
    req = urllib.request.Request(
        "http://127.0.0.1:11434/api/generate",
        json.dumps(payload).encode(),
        {"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return proposal(
            ChopProposal.model_validate_json(json.load(r)["response"]).model_dump()
        )
