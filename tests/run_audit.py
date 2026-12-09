"""Runs a contract through the deployed audit API, the same way the app does, and saves the report.

Usage: python run_audit.py <file.pdf> <CO|ES> <output.json>
Reads VERIFAI_AUDIT_API_URL and VERIFAI_AUDIT_APP_KEY from the environment or from
../../wallet-android/local.properties. Only use fictitious or public documents.
"""
import base64
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PROPS = os.path.join(HERE, "..", "..", "wallet-android", "local.properties")


def config():
    values = {k: os.environ[k] for k in ("VERIFAI_AUDIT_API_URL", "VERIFAI_AUDIT_APP_KEY") if k in os.environ}
    if len(values) < 2 and os.path.exists(PROPS):
        for line in open(PROPS):
            if "=" in line and not line.startswith("#"):
                key, value = line.strip().split("=", 1)
                values.setdefault(key, value)
    return values["VERIFAI_AUDIT_API_URL"].rstrip("/"), values["VERIFAI_AUDIT_APP_KEY"]


BASE, APP_KEY = config()


def call(method, path, token=None, body=None, url=None, data=None, headers=None):
    h = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    if token:
        h["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url or BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw and r.headers.get("Content-Type", "").startswith("application/json") else raw
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def audit(pdf_path, country, timeout=600):
    pdf = open(pdf_path, "rb").read()
    sha = base64.b64encode(hashlib.sha256(pdf).digest()).decode()
    st, session = call("POST", "/sessions", body={}, headers={"x-verifai-app-key": APP_KEY})
    assert st == 201, (st, session)
    token = session["token"]
    st, created = call("POST", "/analyses", token=token, body={"sha256": sha, "size_bytes": len(pdf),
                                                                "content_type": "application/pdf", "country": country})
    assert st in (200, 201), (st, created)
    upload = created["upload"]
    st, _ = call("PUT", "", url=upload["url"], data=pdf, headers=upload["headers"])
    assert st == 200, st
    started = time.time()
    stages = []  # [stage, seconds since upload when it was first seen]
    while time.time() - started < timeout:
        st, status = call("GET", f"/analyses/{created['id']}", token=token)
        if not stages or stages[-1][0] != status.get("stage"):
            stages.append([status.get("stage"), round(time.time() - started, 1)])
        if status.get("status") in ("COMPLETED", "FAILED"):
            break
        time.sleep(3)
    elapsed = round(time.time() - started, 1)
    report = None
    if status.get("status") == "COMPLETED":
        with urllib.request.urlopen(status["report_url"], timeout=60) as r:
            report = json.loads(r.read())
    delete_status, _ = call("DELETE", f"/analyses/{created['id']}", token=token)
    return {"file": os.path.basename(pdf_path), "country": country, "status": status.get("status"),
            "error": status.get("error_message"), "seconds": elapsed, "pages": status.get("pages"),
            "clauses": status.get("clause_count"), "legal_sources": status.get("legal_sources"),
            "stages": stages, "delete_status": delete_status, "report": report}


if __name__ == "__main__":
    result = audit(sys.argv[1], sys.argv[2])
    json.dump(result, open(sys.argv[3], "w"), ensure_ascii=False, indent=1)
    print(result["file"], result["country"], result["status"], f"{result['seconds']} s",
          f"delete={result['delete_status']}")
