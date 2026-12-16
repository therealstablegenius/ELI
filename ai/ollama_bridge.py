import json, urllib.request, os
from core.axiom0_kernel import proposal


def suggest():
    schema = {
        "type": "object",
        "properties": {
            k: {"type": "integer", "minimum": l, "maximum": h}
            for k, l, h in [("threshold", 5, 85), ("gap", 40, 600)]
        },
        "additionalProperties": False,
        "required": ["threshold", "gap"],
    }
    payload = {
        "model": os.getenv("ELI_MODEL", "llama3.2"),
        "format": schema,
        "stream": False,
        "prompt": "Propose RMS threshold percent and minimum gap in milliseconds for a drum break. Return threshold and gap only.",
    }
    req = urllib.request.Request(
        "http://127.0.0.1:11434/api/generate",
        json.dumps(payload).encode(),
        {"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return proposal(json.loads(json.load(r)["response"]))
