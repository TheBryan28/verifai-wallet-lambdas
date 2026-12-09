"""Prueba local de verifai-api con clientes AWS falsos (sin tocar AWS).

Ejecuta los eventos de api/events/ y comprueba la transaccion de cuotas, los 429,
los 401/403 y la firma RS256 del JWT contra el JWKS, con una clave RSA de prueba de openssl.

Uso (desde la raíz del repositorio, en Git Bash):
    py -I api/tests/check_api.py api api/events
"""
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import types

sys.dont_write_bytecode = True
api_dir, events_dir = sys.argv[1], sys.argv[2]
tmp = tempfile.mkdtemp()
key_pem = os.path.join(tmp, "key.pem")
pub_der = os.path.join(tmp, "pub.der")
subprocess.run(["openssl", "genrsa", "-out", key_pem, "2048"], check=True, capture_output=True)
subprocess.run(["openssl", "rsa", "-in", key_pem, "-pubout", "-outform", "DER", "-out", pub_der], check=True, capture_output=True)


class ClientError(Exception):
    def __init__(self, response):
        self.response = response


class FakeDynamo:
    fail_index = None
    last_transaction = None
    analyses = {}    # id -> item
    counters = {}    # session-quotas key -> used
    deleted = []

    def get_item(self, TableName, Key, ConsistentRead=False):
        if Key == {"id": {"S": "GLOBAL"}}:
            return {"Item": {
                "max_daily": {"N": "100"},
                "max_per_session": {"N": "5"},
                "countries": {"L": [{"S": "CO"}, {"S": "ES"}]},
            }}
        item = FakeDynamo.analyses.get(Key.get("id", {}).get("S"))
        return {"Item": item} if item else {}

    def delete_item(self, TableName, Key):
        FakeDynamo.deleted.append(Key["id"]["S"])
        FakeDynamo.analyses.pop(Key["id"]["S"], None)

    def update_item(self, TableName, Key, ConditionExpression, ExpressionAttributeValues, **kw):
        assert TableName == "verifai-session-quotas"
        key = Key["session_id"]["S"]
        used = FakeDynamo.counters.get(key, 0)
        if used >= int(ExpressionAttributeValues[":max"]["N"]):
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}})
        FakeDynamo.counters[key] = used + 1

    def transact_write_items(self, TransactItems):
        FakeDynamo.last_transaction = TransactItems
        if FakeDynamo.fail_index is not None:
            reasons = [{"Code": "None"} for _ in TransactItems]
            reasons[FakeDynamo.fail_index] = {"Code": "ConditionalCheckFailed"}
            raise ClientError({"Error": {"Code": "TransactionCanceledException"}, "CancellationReasons": reasons})
        return {}


class FakeS3:
    delete_calls = []
    delete_errors = []

    def generate_presigned_url(self, op, Params, ExpiresIn):
        return f"https://bucket.s3.eu-south-2.amazonaws.com/{Params['Key']}?X-Amz-Signature=fake"

    def delete_objects(self, Bucket, Delete):
        FakeS3.delete_calls.append([o["Key"] for o in Delete["Objects"]])
        return {"Errors": FakeS3.delete_errors} if FakeS3.delete_errors else {}

    def list_objects_v2(self, **kw):
        raise AssertionError("delete must not list the bucket (needs s3:ListBucket)")


class FakeKms:
    public_key_calls = 0

    def sign(self, KeyId, Message, MessageType, SigningAlgorithm):
        assert KeyId == "test-key-id" and MessageType == "RAW"
        assert SigningAlgorithm == "RSASSA_PKCS1_V1_5_SHA_256"
        result = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key_pem], input=Message, check=True, capture_output=True)
        return {"Signature": result.stdout}

    def get_public_key(self, KeyId):
        FakeKms.public_key_calls += 1
        with open(pub_der, "rb") as f:
            return {"PublicKey": f.read()}


clients = {"dynamodb": FakeDynamo(), "s3": FakeS3(), "kms": FakeKms()}
boto3 = types.ModuleType("boto3")
boto3.client = lambda name, **kw: clients[name]
config_mod = types.ModuleType("botocore.config")
config_mod.Config = lambda **kw: None
exc_mod = types.ModuleType("botocore.exceptions")
exc_mod.ClientError = ClientError
sys.modules.update({"boto3": boto3, "botocore": types.ModuleType("botocore"), "botocore.config": config_mod, "botocore.exceptions": exc_mod})
ISSUER = "https://test.execute-api.eu-south-2.amazonaws.com"
os.environ.update(
    CONFIG_TABLE="verifai-config", ANALYSES_TABLE="verifai-analyses", SESSION_QUOTAS_TABLE="verifai-session-quotas",
    BUCKET="test-bucket", SIGNING_KEY_ID="test-key-id", TOKEN_ISSUER=ISSUER, TOKEN_AUDIENCE="verifai-audit",
    APP_PUBLIC_KEY="REPLACE_WITH_APP_PUBLIC_KEY", IP_HASH_SECRET="test-secret",
    SESSIONS_PER_IP_PER_MINUTE="5", SESSIONS_PER_IP_PER_DAY="30",
)
sys.path.insert(0, api_dir)
import lambda_function as api

failures = []


def check(name, condition, detail=""):
    print(f"{'OK ' if condition else 'BAD'} {name} {detail}")
    if not condition:
        failures.append(name)


def b64url_decode(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def load(name):
    with open(os.path.join(events_dir, name), encoding="utf-8") as f:
        return json.load(f)


expected = {"01": 201, "02": 400, "03": 400, "04": 404, "05": 404, "06": 404, "07": 404,
            "08": 201, "09": 403, "10": 200, "11": 200, "12": 401}
responses = {}
for name in sorted(os.listdir(events_dir)):
    r = api.lambda_handler(load(name), None)
    responses[name[:2]] = r
    check(f"event {name}", r["statusCode"] == expected[name[:2]], f"-> {r['statusCode']} {r['body'][:70]}")
check("all expected events exist", set(responses) == set(expected))

# Transaction contents
responses_01 = api.lambda_handler(load("01-create-analysis.json"), None)
items = FakeDynamo.last_transaction
check("transaction has 3 operations", len(items) == 3)
check("[0] is the daily quota", items[0]["Update"]["Key"]["id"]["S"].startswith("QUOTA#"))
check("[1] is the session quota", items[1]["Update"]["TableName"] == "verifai-session-quotas"
      and items[1]["Update"]["Key"] == {"session_id": {"S": "11111111-1111-4111-8111-111111111111"}})
check("[1] uses max_per_session", items[1]["Update"]["ExpressionAttributeValues"][":max"] == {"N": "5"})
check("[1] ttl is exp + 1 day", items[1]["Update"]["ExpressionAttributeValues"][":ttl"] == {"N": str(1893456000 + 86400)})
check("[2] is the PENDING analysis", items[2]["Put"]["Item"]["status"]["S"] == "PENDING")
check("the analysis does not store the session", "11111111-1111-4111-8111-111111111111" not in json.dumps(items[2]))

# Limit errors
for index, code in ((0, "DAILY_LIMIT_REACHED"), (1, "SESSION_LIMIT_REACHED")):
    FakeDynamo.fail_index = index
    r = api.lambda_handler(load("01-create-analysis.json"), None)
    check(f"429 {code}", r["statusCode"] == 429 and json.loads(r["body"])["code"] == code, r["body"])
FakeDynamo.fail_index = 2
r = api.lambda_handler(load("01-create-analysis.json"), None)
check("id collision is a retryable 503", r["statusCode"] == 503, r["body"])
FakeDynamo.fail_index = None

# Every analysis route rejects a request without claims
for method, route in (("GET", "/analyses/00000000-0000-0000-0000-000000000000"),
                      ("DELETE", "/analyses/00000000-0000-0000-0000-000000000000"),
                      ("POST", "/analyses/00000000-0000-0000-0000-000000000000/upload-url")):
    event = load("12-analysis-without-token.json")
    event["rawPath"] = route
    event["requestContext"]["http"].update(method=method, path=route)
    check(f"{method} {route[:18]}... without token is 401", api.lambda_handler(event, None)["statusCode"] == 401)

wrong_key = load("08-create-session.json")
wrong_key["headers"]["x-verifai-app-key"] = "wrong"
check("wrong app key is 403", api.lambda_handler(wrong_key, None)["statusCode"] == 403)

# Session token
body = json.loads(responses["08"]["body"])
check("token_type is Bearer", body["token_type"] == "Bearer")
check("expires_at is ISO 8601 with Z", re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", body["expires_at"]) is not None, body["expires_at"])
header_b64, claims_b64, signature_b64 = body["token"].split(".")
header = json.loads(b64url_decode(header_b64))
claims = json.loads(b64url_decode(claims_b64))
check("JWT header", header == {"alg": "RS256", "typ": "JWT", "kid": "test-key-id"}, str(header))
check("iss and aud", claims["iss"] == ISSUER and claims["aud"] == "verifai-audit")
check("sub is a UUID v4", re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", claims["sub"]) is not None)
check("exp is 24 h after iat", claims["exp"] - claims["iat"] == 86400)
check("iat is now", abs(claims["iat"] - time.time()) < 60)

# Signature, verified only with the n and e published in the JWKS
jwk = json.loads(responses["11"]["body"])["keys"][0]
check("JWKS kid matches the token", jwk["kid"] == header["kid"] and jwk["kty"] == "RSA")
n = int.from_bytes(b64url_decode(jwk["n"]), "big")
e = int.from_bytes(b64url_decode(jwk["e"]), "big")
check("modulus is 2048 bits, exponent 65537", n.bit_length() == 2048 and e == 65537)
signature = int.from_bytes(b64url_decode(signature_b64), "big")
decoded = pow(signature, e, n).to_bytes(256, "big")
digest_info = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(f"{header_b64}.{claims_b64}".encode()).digest()
padded = b"\x00\x01" + b"\xff" * (256 - len(digest_info) - 3) + b"\x00" + digest_info
check("RS256 signature verifies with the JWKS", decoded == padded)
tampered = json.dumps({**claims, "sub": "other"}, separators=(",", ":")).encode()
tampered_info = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(f"{header_b64}.{api.base64url(tampered)}".encode()).digest()
check("a tampered token does not verify", decoded[-len(tampered_info):] != tampered_info)

api.lambda_handler(load("11-jwks.json"), None)
check("the public key is cached", FakeKms.public_key_calls == 1, f"calls={FakeKms.public_key_calls}")

# Security headers on every response produced by the Lambda (H1 to H4)
for code, r in responses.items():
    h = r["headers"]
    check(f"event {code} has security headers",
          h.get("Strict-Transport-Security", "").startswith("max-age=") and h.get("Cache-Control") == "no-store"
          and h.get("X-Content-Type-Options") == "nosniff" and "default-src 'none'" in h.get("Content-Security-Policy", ""))

# Deletion (A3): fixed keys, no listing, the record survives a failed S3 deletion
ANALYSIS = "22222222-2222-4222-8222-222222222222"
def delete_event():
    event = load("06-delete-analysis.json")
    event["rawPath"] = f"/analyses/{ANALYSIS}"
    event["requestContext"]["http"]["path"] = f"/analyses/{ANALYSIS}"
    return event
def stored(status):
    FakeDynamo.analyses[ANALYSIS] = {"id": {"S": ANALYSIS}, "status": {"S": status},
                                     "document_key": {"S": f"uploads/{ANALYSIS}/document"},
                                     "report_key": {"S": f"reports/{ANALYSIS}/report.json"}}

stored("PROCESSING")
r = api.lambda_handler(delete_event(), None)
check("delete while PROCESSING is 409", r["statusCode"] == 409 and json.loads(r["body"])["code"] == "ANALYSIS_IN_PROGRESS")
check("nothing deleted while PROCESSING", not FakeS3.delete_calls and ANALYSIS in FakeDynamo.analyses)

stored("COMPLETED")
FakeS3.delete_errors = [{"Key": f"reports/{ANALYSIS}/report.json", "Code": "AccessDenied"}]
r = api.lambda_handler(delete_event(), None)
check("S3 error is 500 DELETE_FAILED", r["statusCode"] == 500 and json.loads(r["body"])["code"] == "DELETE_FAILED")
check("record kept after a failed deletion", ANALYSIS in FakeDynamo.analyses)

FakeS3.delete_errors = []
r = api.lambda_handler(delete_event(), None)
check("delete of a COMPLETED analysis is 204", r["statusCode"] == 204, r["body"])
check("deletes document, text and report", FakeS3.delete_calls[-1] == sorted([
    f"uploads/{ANALYSIS}/document", f"processed/{ANALYSIS}/text.json", f"reports/{ANALYSIS}/report.json"]),
    str(FakeS3.delete_calls[-1]))
check("record deleted after S3", ANALYSIS not in FakeDynamo.analyses)
check("repeated delete is 404", api.lambda_handler(delete_event(), None)["statusCode"] == 404)

# Per-client limit on POST /sessions (R1)
FakeDynamo.counters.clear()
statuses = [api.lambda_handler(load("08-create-session.json"), None)["statusCode"] for _ in range(7)]
check("5 sessions per minute from one IP, then 429", statuses == [201] * 5 + [429] * 2, str(statuses))
limited = api.lambda_handler(load("08-create-session.json"), None)
check("429 code is SESSION_RATE_LIMITED", json.loads(limited["body"])["code"] == "SESSION_RATE_LIMITED")
other_ip = load("08-create-session.json")
other_ip["requestContext"]["http"]["sourceIp"] = "203.0.113.7"
check("another IP is not limited", api.lambda_handler(other_ip, None)["statusCode"] == 201)
check("the IP is not stored in clear", not any("127.0.0.1" in k or "203.0.113.7" in k for k in FakeDynamo.counters))

openid = json.loads(responses["10"]["body"])
check("openid-configuration", openid == {"issuer": ISSUER, "jwks_uri": f"{ISSUER}/.well-known/jwks.json"})

print(f"\n{'ALL PASSED' if not failures else 'FAILED: ' + ', '.join(failures)}")
sys.exit(1 if failures else 0)
