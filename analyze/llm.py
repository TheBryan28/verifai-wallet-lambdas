"""Language model providers for analyze: Amazon Bedrock and Google Vertex AI behind one interface.

    provider = get_provider("bedrock", "eu.anthropic.claude-sonnet-4-6")
    provider = get_provider("vertex", "google/gemini-3.8-flash")
    result = provider.call(system, prompt, tool, max_tokens)

`tool` is {"name", "description", "schema"} (JSON Schema). Every provider forces or asks for that
tool and returns an LlmResult with the tool input (or None), whether the answer was cut by the
output limit, and the token usage under the same keys for every provider.

Vertex AI is called through its REST API with google-auth, without the google-genai SDK, to keep
the Lambda package small. The publisher in the model name chooses the API:
    google/...      generateContent (Gemini)
    anthropic/...   rawPredict with the Anthropic Messages format (Claude on Vertex)
    anything else   the OpenAI-compatible Chat Completions endpoint (Mistral, Llama, Qwen... MaaS)

Authentication with Vertex uses Workload Identity Federation: GCP_WIF_CONFIG holds the credential
configuration created with `gcloud iam workload-identity-pools create-cred-config --aws`. Google
checks the Lambda's temporary AWS credentials and returns a short-lived token, so no Google key is
stored. Without GCP_WIF_CONFIG, Application Default Credentials are used (for local tests).

Gemini reasons before answering, and those thinking tokens are billed as output and take time:
with the model's default level, a 22-clause contract did not finish within analyze's 8 minutes.
VERTEX_THINKING_LEVEL limits it: minimal, low (default), medium or high go to thinkingLevel; a
number goes to thinkingBudget (models that take a budget); "default" sends nothing.

LLM_TEMPERATURE sets the sampling temperature for every provider (0 to 2). Unset or "default" sends
nothing, so each model keeps its own default: 1.0 for Claude and Gemini, which makes repeated runs of
the same contract differ. Google recommends keeping Gemini 3 at its default, so measure before
lowering it there.
"""
import json
import os
import random
import time
from dataclasses import dataclass, field

import boto3
from botocore.config import Config

USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_write_input_tokens")
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
EU_MULTI_REGION = "eu"


class ProviderConfigError(Exception):
    pass


class ProviderCallError(Exception):
    pass


@dataclass
class LlmResult:
    tool_input: dict = None
    truncated: bool = False
    usage: dict = field(default_factory=dict)


def temperature_setting():
    """LLM_TEMPERATURE as a float, or None to leave each model's default."""
    value = os.environ.get("LLM_TEMPERATURE", "").strip().lower()
    if value in ("", "default"):
        return None
    try:
        temperature = float(value)
    except ValueError:
        raise ProviderConfigError(f"LLM_TEMPERATURE={value!r}: use a number from 0 to 2 or 'default'") from None
    if not 0 <= temperature <= 2:
        raise ProviderConfigError(f"LLM_TEMPERATURE={value!r}: use a number from 0 to 2 or 'default'")
    return temperature


def with_temperature(config):
    """config plus the temperature, when one is set."""
    temperature = temperature_setting()
    return config if temperature is None else {**config, "temperature": temperature}


def empty_usage():
    return {key: 0 for key in USAGE_KEYS}


_providers = {}


def get_provider(name, model):
    """Providers are cached while the Lambda container stays warm (clients, tokens)."""
    key = (name, model)
    if key not in _providers:
        if name == "bedrock":
            _providers[key] = BedrockProvider(model)
        elif name == "vertex":
            _providers[key] = VertexProvider(model)
        else:
            raise ProviderConfigError(f"Unknown LLM provider {name!r}: use 'bedrock' or 'vertex'")
    return _providers[key]


# ---------- Amazon Bedrock ----------

class BedrockProvider:
    name = "bedrock"

    def __init__(self, model_id, client=None):
        if not model_id:
            raise ProviderConfigError("MODEL_ID is required with LLM_PROVIDER=bedrock")
        self.model = model_id
        self.client = client or boto3.client(
            "bedrock-runtime",
            region_name=os.environ.get("BEDROCK_REGION", os.environ.get("AWS_REGION")),
            config=Config(retries={"max_attempts": 8, "mode": "adaptive"}, read_timeout=780),
        )
        self.guardrail_id = os.environ.get("GUARDRAIL_ID")
        self.guardrail_version = os.environ.get("GUARDRAIL_VERSION", "DRAFT")

    def call(self, system, prompt, tool, max_tokens):
        request = {
            "modelId": self.model,
            "system": [{"text": system}, {"cachePoint": {"type": "default"}}],
            "messages": [{"role": "user", "content": [{"text": prompt}]}],
            "inferenceConfig": with_temperature({"maxTokens": max_tokens}),
            "toolConfig": {
                "tools": [{"toolSpec": {"name": tool["name"], "description": tool["description"],
                                        "inputSchema": {"json": tool["schema"]}}}],
                "toolChoice": {"auto": {}},
            },
        }
        if self.guardrail_id:
            request["guardrailConfig"] = {"guardrailIdentifier": self.guardrail_id,
                                          "guardrailVersion": self.guardrail_version}
        response = self.client.converse(**request)
        usage = response.get("usage", {})
        tool_input = next(
            (block["toolUse"]["input"] for block in response["output"]["message"]["content"]
             if "toolUse" in block and block["toolUse"]["name"] == tool["name"]),
            None,
        )
        return LlmResult(
            tool_input=tool_input,
            truncated=response.get("stopReason") == "max_tokens",
            usage={
                "input_tokens": usage.get("inputTokens", 0),
                "output_tokens": usage.get("outputTokens", 0),
                "cache_read_input_tokens": usage.get("cacheReadInputTokens", 0),
                "cache_write_input_tokens": usage.get("cacheWriteInputTokens", 0),
            },
        )


# ---------- Google Vertex AI ----------

def vertex_host(location):
    """Multi-region 'eu' uses the regional endpoint with data residency; 'europe-west4' its own."""
    if location in (EU_MULTI_REGION, "us"):
        return f"aiplatform.{location}.rep.googleapis.com"
    return f"{location}-aiplatform.googleapis.com"


def check_location(location):
    allow_non_eu = os.environ.get("VERTEX_ALLOW_NON_EU", "false").lower() == "true"
    if location == EU_MULTI_REGION or location.startswith("europe-") or allow_non_eu:
        return
    raise ProviderConfigError(
        f"VERTEX_LOCATION={location!r} would process contracts outside the EU: use 'eu' or a 'europe-*' region"
    )


def to_gemini_schema(schema):
    """Gemini's function declarations use the OpenAPI subset of JSON Schema with uppercase types."""
    if isinstance(schema, list):
        return [to_gemini_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    converted = {}
    for key, value in schema.items():
        if key == "type" and isinstance(value, str):
            converted[key] = value.upper()
        elif key in ("properties",):
            converted[key] = {name: to_gemini_schema(sub) for name, sub in value.items()}
        elif key in ("items",):
            converted[key] = to_gemini_schema(value)
        elif key in ("additionalProperties", "$schema"):
            continue
        else:
            converted[key] = value
    return converted


THINKING_LEVELS = {"minimal", "low", "medium", "high"}


class VertexProvider:
    name = "vertex"

    def __init__(self, model, http=None):
        if not model:
            raise ProviderConfigError("VERTEX_MODEL is required with LLM_PROVIDER=vertex")
        self.publisher, _, self.model_name = model.rpartition("/")
        self.publisher = self.publisher or "google"
        self.model = f"{self.publisher}/{self.model_name}"
        self.project = os.environ.get("VERTEX_PROJECT", "")
        self.location = os.environ.get("VERTEX_LOCATION", EU_MULTI_REGION)
        if not self.project:
            raise ProviderConfigError("VERTEX_PROJECT is required with LLM_PROVIDER=vertex")
        check_location(self.location)
        self.max_attempts = int(os.environ.get("VERTEX_MAX_ATTEMPTS", "5"))
        self.thinking_level = os.environ.get("VERTEX_THINKING_LEVEL", "low").strip().lower()
        self._http = http  # injected in tests; created lazily otherwise

    # -- transport --

    @property
    def http(self):
        if self._http is None:
            self._http = authorized_http()
        return self._http

    def base_url(self):
        return f"https://{vertex_host(self.location)}/v1/projects/{self.project}/locations/{self.location}"

    def post(self, url, body):
        payload = json.dumps(body).encode("utf-8")
        for attempt in range(1, self.max_attempts + 1):
            response = self.http.request("POST", url, body=payload,
                                         headers={"Content-Type": "application/json"})
            if response.status == 200:
                return json.loads(response.data)
            if response.status not in RETRYABLE_STATUS or attempt == self.max_attempts:
                # The body may echo the prompt: log only its beginning
                raise ProviderCallError(f"Vertex AI {response.status}: {response.data[:300]!r}")
            wait = min(30, 2 ** attempt) + random.random()
            # Status and wait only: the response body may echo the contract
            print(json.dumps({"event": "llm_retry", "provider": self.name, "model": self.model,
                              "status": response.status, "attempt": attempt, "wait_seconds": round(wait, 1)}))
            time.sleep(wait)
        raise ProviderCallError("unreachable")

    # -- APIs --

    def call(self, system, prompt, tool, max_tokens):
        if self.publisher == "google":
            return self._gemini(system, prompt, tool, max_tokens)
        if self.publisher == "anthropic":
            return self._anthropic(system, prompt, tool, max_tokens)
        return self._openai_compatible(system, prompt, tool, max_tokens)

    def _gemini(self, system, prompt, tool, max_tokens):
        url = f"{self.base_url()}/publishers/google/models/{self.model_name}:generateContent"
        data = self.post(url, {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "tools": [{"functionDeclarations": [{"name": tool["name"], "description": tool["description"],
                                                 "parameters": to_gemini_schema(tool["schema"])}]}],
            "toolConfig": {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": [tool["name"]]}},
            "generationConfig": with_temperature({"maxOutputTokens": max_tokens, **self.thinking_config()}),
        })
        candidate = (data.get("candidates") or [{}])[0]
        tool_input = next(
            (part["functionCall"].get("args") for part in candidate.get("content", {}).get("parts", [])
             if part.get("functionCall", {}).get("name") == tool["name"]),
            None,
        )
        usage = data.get("usageMetadata", {})
        return LlmResult(
            tool_input=tool_input,
            truncated=candidate.get("finishReason") == "MAX_TOKENS",
            usage={
                "input_tokens": usage.get("promptTokenCount", 0),
                # Thinking tokens are billed as output
                "output_tokens": usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0),
                "cache_read_input_tokens": usage.get("cachedContentTokenCount", 0),
                "cache_write_input_tokens": 0,
            },
        )

    def thinking_config(self):
        level = self.thinking_level
        if level in ("", "default"):
            return {}
        if level.isdigit():
            return {"thinkingConfig": {"thinkingBudget": int(level)}}
        if level not in THINKING_LEVELS:
            raise ProviderConfigError(f"VERTEX_THINKING_LEVEL must be one of {sorted(THINKING_LEVELS)}, "
                                      f"a number or 'default', not {level!r}")
        return {"thinkingConfig": {"thinkingLevel": level}}

    def _anthropic(self, system, prompt, tool, max_tokens):
        url = f"{self.base_url()}/publishers/anthropic/models/{self.model_name}:rawPredict"
        data = self.post(url, with_temperature({
            "anthropic_version": "vertex-2023-10-16",
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "tools": [{"name": tool["name"], "description": tool["description"], "input_schema": tool["schema"]}],
            "tool_choice": {"type": "tool", "name": tool["name"]},
        }))
        tool_input = next((block.get("input") for block in data.get("content", [])
                           if block.get("type") == "tool_use" and block.get("name") == tool["name"]), None)
        usage = data.get("usage", {})
        return LlmResult(
            tool_input=tool_input,
            truncated=data.get("stop_reason") == "max_tokens",
            usage={
                "input_tokens": usage.get("input_tokens", 0),
                "output_tokens": usage.get("output_tokens", 0),
                "cache_read_input_tokens": usage.get("cache_read_input_tokens", 0),
                "cache_write_input_tokens": usage.get("cache_creation_input_tokens", 0),
            },
        )

    def _openai_compatible(self, system, prompt, tool, max_tokens):
        url = f"{self.base_url()}/endpoints/openapi/chat/completions"
        data = self.post(url, with_temperature({
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "tools": [{"type": "function", "function": {"name": tool["name"], "description": tool["description"],
                                                        "parameters": tool["schema"]}}],
            "tool_choice": {"type": "function", "function": {"name": tool["name"]}},
        }))
        choice = (data.get("choices") or [{}])[0]
        tool_input = None
        for call in choice.get("message", {}).get("tool_calls") or []:
            function = call.get("function", {})
            if function.get("name") == tool["name"]:
                arguments = function.get("arguments")
                try:
                    tool_input = json.loads(arguments) if isinstance(arguments, str) else arguments
                except json.JSONDecodeError:
                    tool_input = None  # usually a truncated answer
                break
        usage = data.get("usage", {})
        return LlmResult(
            tool_input=tool_input,
            truncated=choice.get("finish_reason") == "length",
            usage={
                "input_tokens": usage.get("prompt_tokens", 0),
                "output_tokens": usage.get("completion_tokens", 0),
                "cache_read_input_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
                "cache_write_input_tokens": 0,
            },
        )


def authorized_http():
    """urllib3 client that adds and refreshes the Google access token (imported lazily: Bedrock-only
    deployments never load google-auth)."""
    import google.auth
    import urllib3
    from google.auth import aws
    from google.auth.transport.urllib3 import AuthorizedHttp

    scopes = ["https://www.googleapis.com/auth/cloud-platform"]
    config = os.environ.get("GCP_WIF_CONFIG")
    if config:
        info = json.loads(config)
        if info.get("credential_source", {}).get("environment_id", "").startswith("aws"):
            credentials = aws.Credentials.from_info(info, scopes=scopes)
        else:
            credentials, _ = google.auth.load_credentials_from_dict(info, scopes=scopes)
    else:
        credentials, _ = google.auth.default(scopes=scopes)
    timeout = urllib3.Timeout(connect=10, read=float(os.environ.get("VERTEX_READ_TIMEOUT", "600")))
    return AuthorizedHttp(credentials, http=urllib3.PoolManager(timeout=timeout))
