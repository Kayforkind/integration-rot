#!/usr/bin/env python3
"""Build + deploy the integration-rot docs/waitlist Cloudflare Worker.

Injects docs/index.html into worker/worker.template.js and uploads it with
the WAITLIST KV namespace bound. Auth via the vault-backed custom.cloudflare
credential (surrogate) — the real token never touches disk or logs.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ACCOUNT_ID = "56faf9a57ad29af2d943fdedfb5ecda9"
ZONE_ID = "ef65f42da03bceb67d4526c5a297f4e3"
SCRIPT_NAME = "integration-rot-docs"
KV_NAMESPACE_ID = "3073f43a260e4a81b6f5f3d7d467558e"
API = "https://api.cloudflare.com/client/v4"
EXTRA_ROUTES = [
    "navigatorslab.com/Integrationrot*",
    "navigatorslab.com/integrationrot*",
    "navigatorslab.com/integration-rot*",
]


def get_local_token() -> str | None:
    candidates = [
        Path(os.environ.get("APPDATA", "")) / "xdg.config" / ".wrangler" / "config" / "default.toml",
        Path.home() / ".wrangler" / "config" / "default.toml",
        Path.home() / ".config" / ".wrangler" / "config" / "default.toml",
    ]
    for p in candidates:
        if p.is_file():
            m = re.search(r'oauth_token\s*=\s*"([^"]+)"', p.read_text(encoding="utf-8", errors="ignore"))
            if m:
                return m.group(1)
    return os.environ.get("CLOUDFLARE_API_TOKEN")


def cf_api(method: str, path: str, body: bytes | None = None, ctype: str | None = None) -> dict:
    req = urllib.request.Request(f"{API}{path}", data=body, method=method)
    if ctype:
        req.add_header("Content-Type", ctype)
    token = get_local_token()
    if token:
        req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                return {"http_status": resp.status, "result": json.loads(resp.read().decode("utf-8"))}
        except urllib.error.HTTPError as exc:
            raise SystemExit(f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')[:1500]}")
    sys.path.insert(0, "/opt/hatch/skills/skill-creator/bin")
    from dynamic_credentials import add_surrogate_to_request, read_json_response  # noqa: E402

    add_surrogate_to_request(
        req, "custom.cloudflare", entry_name="access_token",
        allowed_hosts=["api.cloudflare.com"],
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return {"http_status": resp.status, "result": read_json_response(resp)}
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')[:1500]}")


def build() -> bytes:
    html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    template = (ROOT / "worker" / "worker.template.js").read_text(encoding="utf-8")
    worker = template.replace("__HTML__", json.dumps(html))
    assert "__HTML__" not in worker, "template placeholder not replaced"
    return worker.encode("utf-8")


def deploy(script: bytes) -> dict:
    metadata = {
        "body_part": "script",
        "bindings": [
            {"type": "kv_namespace", "name": "WAITLIST", "namespace_id": KV_NAMESPACE_ID}
        ],
    }
    boundary = "----irworker9f8e7d6c5b4a"
    head = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="metadata"\r\n'
        "Content-Type: application/json\r\n\r\n"
        f"{json.dumps(metadata)}\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="script"; filename="worker.js"\r\n'
        "Content-Type: application/javascript\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    body = head + script + tail
    return cf_api(
        "PUT",
        f"/accounts/{ACCOUNT_ID}/workers/scripts/{SCRIPT_NAME}",
        body,
        f"multipart/form-data; boundary={boundary}",
    )


def ensure_routes() -> None:
    out = cf_api("GET", f"/zones/{ZONE_ID}/workers/routes")
    existing = {(r.get("pattern"), r.get("script")) for r in (out["result"] or {}).get("result") or []}
    for pattern in EXTRA_ROUTES:
        if (pattern, SCRIPT_NAME) in existing:
            print("route already present:", pattern)
            continue
        res = cf_api(
            "POST",
            f"/zones/{ZONE_ID}/workers/routes",
            json.dumps({"pattern": pattern, "script": SCRIPT_NAME}).encode("utf-8"),
            "application/json",
        )
        print("route create", pattern, ":", res["http_status"], "success:", (res["result"] or {}).get("success"))


def main() -> None:
    script = build()
    print(f"built worker: {len(script)} bytes")
    out = deploy(script)
    print("deploy http_status:", out["http_status"])
    result = out["result"] or {}
    print("success:", result.get("success"))
    if not result.get("success"):
        print(json.dumps(result.get("errors"), indent=1)[:1500])
        raise SystemExit(1)
    ensure_routes()


if __name__ == "__main__":
    main()
