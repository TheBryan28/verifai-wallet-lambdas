"""Checks against the deployed API: security headers, deletion (A3) and the /sessions limit (R1).

Uses only the standard library. It creates one analysis without uploading a document (it stays
PENDING, so no model is called) and deletes it; it consumes one analysis of the daily quota.

Usage (Git Bash):
    VERIFAI_API_URL=https://<api-id>.execute-api.eu-south-2.amazonaws.com \
    VERIFAI_APP_KEY=<app key> py -I api/tests/live_check.py [--burst 20]

The burst test sends the requests concurrently. The previous test (R1) sent 12 requests one after
another; at about one second each they never emptied API Gateway's bucket (1 request/s, burst 5),
so it could not show whether throttling worked.
"""
import argparse
import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

API = os.environ["VERIFAI_API_URL"].rstrip("/")
APP_KEY = os.environ["VERIFAI_APP_KEY"]
EXPECTED_HEADERS = {
    "strict-transport-security": "max-age=",
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "content-security-policy": "default-src 'none'",
}
failures = []


def check(name, condition, detail=""):
    print(f"{'OK ' if condition else 'BAD'} {name} {detail}")
    if not condition:
        failures.append(name)


def call(method, path, body=None, token=None, headers=None):
    request = urllib.request.Request(f"{API}{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=30) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def has_security_headers(headers):
    return all(expected in headers.get(name, "") for name, expected in EXPECTED_HEADERS.items())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--burst", type=int, default=20, help="concurrent POST /sessions requests")
    args = parser.parse_args()

    status, headers, body = call("POST", "/sessions", headers={"x-verifai-app-key": APP_KEY})
    check("POST /sessions is 201", status == 201, f"-> {status} {body[:80]!r}")
    check("H1-H4 security headers on /sessions", has_security_headers(headers), str(headers))
    if status != 201:
        return
    token = json.loads(body)["token"]

    digest = base64.b64encode(hashlib.sha256(b"live-check").digest()).decode()
    status, headers, body = call("POST", "/analyses", token=token, body={
        "country": "CO", "sha256": digest, "size_bytes": 10, "content_type": "application/pdf"})
    check("POST /analyses is 201", status == 201, f"-> {status} {body[:80]!r}")
    check("security headers on /analyses", has_security_headers(headers))
    if status == 201:
        analysis_id = json.loads(body)["id"]
        status, headers, body = call("DELETE", f"/analyses/{analysis_id}", token=token)
        check("A3 DELETE of an analysis is 204", status == 204, f"-> {status} {body[:120]!r}")
        status, _, _ = call("DELETE", f"/analyses/{analysis_id}", token=token)
        check("second DELETE is 404", status == 404, f"-> {status}")

    with ThreadPoolExecutor(max_workers=args.burst) as pool:
        results = list(pool.map(lambda _: call("POST", "/sessions", headers={"x-verifai-app-key": APP_KEY}),
                                range(args.burst)))
    counts = {}
    for status, _, body in results:
        code = json.loads(body).get("code", "") if status == 429 and body.startswith(b"{") else ""
        counts[f"{status} {code}".strip()] = counts.get(f"{status} {code}".strip(), 0) + 1
    check(f"R1 {args.burst} concurrent /sessions get some 429", any(k.startswith("429") for k in counts), str(counts))
    print("    429 without a code come from API Gateway throttling; SESSION_RATE_LIMITED from the per-IP limit")

    print(f"\n{'ALL PASSED' if not failures else 'FAILED: ' + ', '.join(failures)}")


if __name__ == "__main__":
    main()
    sys.exit(1 if failures else 0)
