"""Light dynamic security tests against the deployed VerifAI audit API (owner-authorised, no load testing).

Reads the API URL and app key from wallet-android/local.properties and never prints them.
"""
import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
import uuid

PROPS = os.path.expanduser("~/projects/verifai-wallet/wallet-android/local.properties")
FIXTURE = os.path.expanduser("~/projects/verifai-wallet/lambdas/tests/fixtures/contrato-arrendamiento-prueba.pdf")
props = dict(line.strip().split("=", 1) for line in open(PROPS) if "=" in line and not line.startswith("#"))
BASE = props["VERIFAI_AUDIT_API_URL"].rstrip("/")
KEY = props["VERIFAI_AUDIT_APP_KEY"]
results = []


def call(method, path, body=None, token=None, headers=None, url=None):
    h = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    if token:
        h["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url or BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, dict(r.headers), raw
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def check(test_id, name, ok, detail):
    results.append((test_id, name, "OK" if ok else "FALLO", detail))
    print(f"{test_id} {'OK   ' if ok else 'FALLO'} {name} -> {detail}")


def b64(d):
    return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()


def new_session():
    st, _, raw = call("POST", "/sessions", body={}, headers={"x-verifai-app-key": KEY})
    assert st == 201, st
    return json.loads(raw)["token"]


rid = str(uuid.uuid4())
# --- authentication ----------------------------------------------------------------------------
st, _, _ = call("GET", f"/analyses/{rid}")
check("S1", "Sin token", st == 401, st)
st, _, _ = call("GET", f"/analyses/{rid}", token="abc.def.ghi")
check("S2", "Token mal formado", st == 401, st)
none_tok = b64({"alg": "none", "typ": "JWT"}) + "." + b64({"sub": "x", "exp": int(time.time()) + 3600,
                                                          "aud": "verifai-audit"}) + "."
st, _, _ = call("GET", f"/analyses/{rid}", token=none_tok)
check("S3", "JWT con alg=none", st == 401, st)
tok_a = new_session()
h, p, sig = tok_a.split(".")
claims = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
claims["exp"] = int(time.time()) + 10 * 365 * 86400
st, _, _ = call("GET", f"/analyses/{rid}", token=f"{h}.{b64(claims)}.{sig}")
check("S4", "JWT con payload alterado (exp ampliado)", st == 401, st)
st, _, _ = call("POST", "/sessions", body={})
check("S5", "Sesión sin clave de aplicación", st in (401, 403), st)
st, _, _ = call("POST", "/sessions", body={}, headers={"x-verifai-app-key": "wrong-key"})
check("S6", "Sesión con clave de aplicación incorrecta", st in (401, 403), st)
check("S7", "Algoritmo y vigencia del token emitido",
      json.loads(base64.urlsafe_b64decode(h + "=" * (-len(h) % 4))).get("alg") == "RS256"
      and claims.get("aud") == "verifai-audit", f"alg RS256, aud {claims.get('aud')}")

# --- input validation ----------------------------------------------------------------------------
pdf = open(FIXTURE, "rb").read()
sha = base64.b64encode(hashlib.sha256(pdf).digest()).decode()
st, _, raw = call("POST", "/analyses", token=tok_a, body={"sha256": sha, "size_bytes": 11 * 1024 * 1024,
                                                          "content_type": "application/pdf", "country": "CO"})
check("V1", "Tamaño declarado > 10 MB", st == 400, f"{st} {raw[:70]!r}")
st, _, raw = call("POST", "/analyses", token=tok_a, body={"sha256": sha, "size_bytes": len(pdf),
                                                          "content_type": "text/html", "country": "CO"})
check("V2", "Tipo de contenido no admitido (text/html)", st == 400, f"{st} {raw[:70]!r}")
st, _, raw = call("POST", "/analyses", token=tok_a, body={"sha256": "x", "size_bytes": len(pdf),
                                                          "content_type": "application/pdf", "country": "CO"})
check("V3", "SHA-256 mal formado", st == 400, f"{st} {raw[:70]!r}")
st, _, _ = call("GET", "/analyses/../sessions", token=tok_a)
check("V4", "Ruta con recorrido de directorios", st in (400, 403, 404), st)
st, _, _ = call("PUT", "/analyses", token=tok_a)
check("V5", "Método no permitido", st in (403, 404, 405), st)

# --- upload integrity, then object-level authorisation ------------------------------------------
st, _, raw = call("POST", "/analyses", token=tok_a, body={"sha256": sha, "size_bytes": len(pdf),
                                                          "content_type": "application/pdf", "country": "CO"})
assert st in (200, 201), (st, raw)
created = json.loads(raw)
aid, up = created["id"], created["upload"]
other = pdf + b"\n%tampered\n"  # still a valid PDF, different SHA-256
req = urllib.request.Request(up["url"], data=other, method="PUT", headers=up["headers"])
try:
    with urllib.request.urlopen(req, timeout=30) as r:
        st = r.status
except urllib.error.HTTPError as e:
    st = e.code
check("I1", "Subida de un documento distinto del declarado (SHA-256)", st in (400, 403), st)
tok_b = new_session()
st, _, raw = call("GET", f"/analyses/{aid}", token=tok_b)
check("A1", "Otra sesión consulta un análisis ajeno (debería denegarse)", st in (403, 404), st)
st, _, _ = call("GET", f"/analyses/{uuid.uuid4()}", token=tok_b)
check("A2", "Identificador inexistente", st == 404, st)
st, _, _ = call("DELETE", f"/analyses/{aid}", token=tok_a)
check("A3", "El propietario borra su análisis", st == 204, st)

# --- transport and headers --------------------------------------------------------------------------
st, hdrs, _ = call("GET", "/.well-known/jwks.json")
low = {k.lower(): v for k, v in hdrs.items()}
for hname in ("strict-transport-security", "cache-control", "x-content-type-options", "content-security-policy"):
    check("H" + str(["strict-transport-security", "cache-control", "x-content-type-options",
                     "content-security-policy"].index(hname) + 1),
          f"Cabecera {hname}", hname in low, low.get(hname, "ausente"))
try:
    urllib.request.urlopen(BASE.replace("https://", "http://") + "/.well-known/jwks.json", timeout=10)
    check("H5", "HTTP sin cifrar rechazado", False, "responde por HTTP")
except Exception as e:
    check("H5", "HTTP sin cifrar rechazado", True, type(e).__name__)

# --- throttling (12 requests, no load) --------------------------------------------------------------
codes = []
for _ in range(12):
    codes.append(call("POST", "/sessions", body={}, headers={"x-verifai-app-key": KEY})[0])
check("R1", "Límite de peticiones en /sessions (1 rps, ráfaga 5)", 429 in codes,
      f"{codes.count(201)}×201, {codes.count(429)}×429")

json.dump(results, open(os.path.join(os.path.dirname(__file__), "dast_results.json"), "w"), ensure_ascii=False,
          indent=1)
