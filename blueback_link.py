"""Local status link. Never forward the operator's bearer credential to the page."""

import json, os, urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def status():
    token = os.environ.get("ELI_BLUEBACK_TOKEN")
    if not token:
        raise ValueError("Headend not configured")
    req = urllib.request.Request(
        "http://127.0.0.1:8787/api/state", headers={"Authorization": "Bearer " + token}
    )
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    with client.open(req, timeout=2) as response:
        d = json.loads(response.read(1024 * 1024))
    sources = [
        str(x.get("label", x.get("id", "camera")))[:48]
        + " "
        + str(x.get("tally", ""))[:12]
        for x in d.get("sources", [])[:16]
        if isinstance(x, dict)
    ]
    return dict(
        program=str(d.get("programSource", "—"))[:48],
        preview=str(d.get("previewSource", "—"))[:48],
        state=str(d.get("state", "connected"))[:40],
        sources=sources,
    )
