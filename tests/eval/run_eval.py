"""Evaluation of the analysis: several configurations x repetitions per contract, against reference labels.

For each contract:
  1. one full pass through the API, as the app does (session -> analysis -> upload -> COMPLETED), which
     leaves the pseudonymized clauses in processed/{id}/text.json and gives the production report;
  2. for every configuration and repetition, a direct invocation of the analyze Lambda with "overrides"
     (retrieval mode, provider, model). Reports go to reports/{id}-{config}-r{n}/report.json;
  3. the reports are compared with the labels; then everything is deleted (API DELETE + eval reports).

Outputs in --out (default tests/eval/results/<UTC timestamp>/):
  runs.csv      one row per contract x configuration x repetition
  clauses.csv   one row per clause and run (predicted risk vs label), for error analysis
  summary.csv   one row per configuration: mean and standard deviation over the repetitions
  summary.md    the same, as tables for the thesis
  reports/      every report.json downloaded

Usage (Git Bash, credentials of the project account with lambda:InvokeFunction on analyze and
s3:GetObject/DeleteObject on reports/*):
  VERIFAI_API_URL=https://<api-id>.execute-api.eu-south-2.amazonaws.com VERIFAI_APP_KEY=<key> \
  py -I tests/eval/run_eval.py --reps 3
  py -I tests/eval/run_eval.py --from-reports tests/eval/results/<run>/reports   # metrics only, offline

Configurations are NAME=retrieval_mode,provider,model (repeat --config to replace the default matrix):
  --config hybrid-claude=hybrid,bedrock,eu.anthropic.claude-sonnet-4-6
"""
import argparse
import base64
import csv
import hashlib
import json
import math
import os
import re
import statistics
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
RISK_LEVELS = ["high", "medium", "low", "none"]
DEFAULT_CONFIGS = [
    "hybrid-claude=hybrid,bedrock,eu.anthropic.claude-sonnet-4-6",
    "none-claude=none,bedrock,eu.anthropic.claude-sonnet-4-6",
    "hybrid-gemini=hybrid,vertex,google/gemini-3.8-flash",
    "none-gemini=none,vertex,google/gemini-3.8-flash",
]


# ---------- labels ----------

def simplify(text):
    text = "".join(c for c in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def load_contracts(folder):
    """Every <name>.labels.json in the folder. "pdf" is relative to the labels file."""
    contracts = []
    for path in sorted(Path(folder).glob("*.labels.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["name"] = path.name[: -len(".labels.json")]
        data["pdf_path"] = (path.parent / data.get("pdf", f"{data['name']}.pdf")).resolve()
        contracts.append(data)
    if not contracts:
        raise SystemExit(f"No *.labels.json in {folder}")
    return contracts


def label_for(clause_index, heading, labels):
    """Labels are keyed by "#<clause index>" or by the beginning of the heading ("DÉCIMA TERCERA")."""
    if f"#{clause_index}" in labels:
        return labels[f"#{clause_index}"]
    heading = simplify(heading)
    best = None
    for key, value in labels.items():
        prefix = simplify(key)
        if not key.startswith("#") and (heading == prefix or heading.startswith(prefix + " ")):
            if best is None or len(prefix) > len(best[0]):  # "DÉCIMA TERCERA" wins over "DÉCIMA"
                best = (prefix, value)
    return best[1] if best else None


# ---------- metrics ----------

def classification(findings, labels, positive_levels):
    """Precision, recall and F1 of "abusive" against the clauses predicted at positive_levels."""
    tp = fp = fn = tn = 0
    unlabeled = 0
    for finding in findings:
        label = label_for(finding["clause_index"], finding.get("clause_heading", ""), labels)
        if label is None or label["label"] not in ("abusive", "lawful"):
            unlabeled += 1
            continue
        predicted = finding.get("risk") in positive_levels
        actual = label["label"] == "abusive"
        tp += predicted and actual
        fp += predicted and not actual
        fn += actual and not predicted
        tn += not predicted and not actual
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "unlabeled": unlabeled,
            "precision": precision, "recall": recall, "f1": f1}


def citation_counts(report):
    findings = report["findings"]
    kept = [c for f in findings for c in f.get("citations", [])]
    discarded = [c for f in findings for c in f.get("discarded_citations", [])]
    flagged = [f for f in findings if f.get("risk") in ("high", "medium")]
    counts = {
        "citations": len(kept),
        "discarded_citations": len(discarded),
        "flagged_without_citation": sum(1 for f in flagged if not f.get("citations")),
        "unverified_findings": sum(1 for f in findings if f.get("risk") != "none" and not f.get("verified")),
    }
    if report.get("retrieval_mode") == "none":
        checks = [c.get("corpus_check") for c in kept]
        counts.update({check: checks.count(check) for check in ("found_in_corpus", "nonexistent_article", "not_in_corpus")})
        checkable = counts["found_in_corpus"] + counts["nonexistent_article"]
        # Citations to a norm the corpus has but to an article it does not have: invented or wrong
        counts["invented_rate"] = counts["nonexistent_article"] / checkable if checkable else 0.0
        counts["quote_matches"] = sum(1 for c in kept if c.get("quote_in_source"))
    else:
        labels = [c.get("pertinence", {}).get("label") for c in kept + discarded]
        counts.update({f"pertinence_{label}": labels.count(label) for label in sorted({l for l in labels if l})})
    return counts


def fleiss_kappa(ratings, categories=RISK_LEVELS):
    """ratings: one list per item with the category given by each repetition (same length)."""
    ratings = [r for r in ratings if len(r) > 1]
    if not ratings:
        return float("nan")
    n = len(ratings[0])
    if any(len(r) != n for r in ratings):
        raise ValueError("every item needs the same number of ratings")
    totals = {c: 0 for c in categories}
    agreement = []
    for item in ratings:
        counts = [item.count(c) for c in categories]
        for c, k in zip(categories, counts):
            totals[c] += k
        agreement.append((sum(k * k for k in counts) - n) / (n * (n - 1)))
    p_bar = sum(agreement) / len(agreement)
    p_e = sum((t / (len(ratings) * n)) ** 2 for t in totals.values())
    if p_e == 1:
        return 1.0  # every repetition gave the same level to every clause
    return (p_bar - p_e) / (1 - p_e)


def mean_sd(values):
    values = [v for v in values if v is not None and not (isinstance(v, float) and math.isnan(v))]
    if not values:
        return None, None
    return statistics.mean(values), (statistics.stdev(values) if len(values) > 1 else 0.0)


def run_row(contract, config, rep, report):
    labels = contract["clauses"]
    strict = classification(report["findings"], labels, {"high"})
    lenient = classification(report["findings"], labels, {"high", "medium"})
    usage = report.get("usage", {})
    judge = usage.get("judge", {})
    return {
        "contract": contract["name"], "config": config, "rep": rep,
        "retrieval_mode": report.get("retrieval_mode"), "llm_provider": report.get("llm_provider"),
        "model_id": report.get("model_id"), "corpus_version": report.get("corpus_version"),
        "clauses": len(report["findings"]),
        **{f"high_{k}": v for k, v in strict.items()},
        **{f"highmed_{k}": lenient[k] for k in ("precision", "recall", "f1", "tp", "fp", "fn")},
        **{f"risk_{level}": report["summary"].get(level, 0) for level in RISK_LEVELS},
        **citation_counts(report),
        "input_tokens": usage.get("input_tokens", 0) + judge.get("input_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0) + judge.get("output_tokens", 0),
        "llm_calls": usage.get("llm_calls", 0) + judge.get("llm_calls", 0),
        "elapsed_seconds": report.get("elapsed_seconds"),
    }


def summarize(rows, reports_by_run):
    """One row per configuration (all contracts): mean and sd over contract x repetition, plus the
    agreement between repetitions of the same contract."""
    summary = []
    for config in dict.fromkeys(r["config"] for r in rows):
        config_rows = [r for r in rows if r["config"] == config]
        line = {"config": config, "runs": len(config_rows),
                "model_id": config_rows[0]["model_id"], "retrieval_mode": config_rows[0]["retrieval_mode"]}
        for key in ("high_precision", "high_recall", "high_f1", "highmed_precision", "highmed_recall", "highmed_f1",
                    "citations", "discarded_citations", "flagged_without_citation", "invented_rate",
                    "input_tokens", "output_tokens", "elapsed_seconds"):
            mean, sd = mean_sd([r.get(key) for r in config_rows])
            line[f"{key}_mean"], line[f"{key}_sd"] = mean, sd
        # Consistency: same clause, same contract, different repetitions
        ratings, identical, total = [], 0, 0
        for contract in dict.fromkeys(r["contract"] for r in config_rows):
            runs = [reports_by_run[(contract, config, r["rep"])] for r in config_rows if r["contract"] == contract]
            if len(runs) < 2:
                continue
            by_clause = {}
            for report in runs:
                for finding in report["findings"]:
                    by_clause.setdefault(finding["clause_index"], []).append(finding["risk"])
            for levels in by_clause.values():
                if len(levels) == len(runs):
                    ratings.append(levels)
                    total += 1
                    identical += len(set(levels)) == 1
        line["same_risk_all_reps"] = identical / total if total else None
        line["fleiss_kappa"] = fleiss_kappa(ratings) if ratings else None
        summary.append(line)
    return summary


def fmt(value, digits=3):
    if value is None:
        return "–"
    if isinstance(value, float):
        return "nan" if math.isnan(value) else f"{value:.{digits}f}"
    return str(value)


def write_outputs(out, rows, clause_rows, summary):
    out.mkdir(parents=True, exist_ok=True)
    for name, data in (("runs.csv", rows), ("clauses.csv", clause_rows), ("summary.csv", summary)):
        if not data:
            continue
        fields = list(dict.fromkeys(k for row in data for k in row))
        with open(out / name, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(data)
    lines = ["# Evaluation summary", "",
             f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Mean ± sd over contracts × repetitions.", "",
             "## Detection of abusive clauses", "",
             "| Config | Model | Retrieval | Runs | P (high) | R (high) | F1 (high) | F1 (high+medium) | Same risk in all reps | Fleiss κ |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for s in summary:
        lines.append(f"| {s['config']} | {s['model_id']} | {s['retrieval_mode']} | {s['runs']} | "
                     f"{fmt(s['high_precision_mean'])} ± {fmt(s['high_precision_sd'])} | "
                     f"{fmt(s['high_recall_mean'])} ± {fmt(s['high_recall_sd'])} | "
                     f"{fmt(s['high_f1_mean'])} ± {fmt(s['high_f1_sd'])} | "
                     f"{fmt(s['highmed_f1_mean'])} ± {fmt(s['highmed_f1_sd'])} | "
                     f"{fmt(s['same_risk_all_reps'])} | {fmt(s['fleiss_kappa'])} |")
    lines += ["", "## Citations and cost", "",
              "| Config | Citations kept | Discarded (pertinence) | High/medium without citation | Invented article rate (no RAG) | Input tokens | Output tokens | Seconds |",
              "|---|---|---|---|---|---|---|---|"]
    for s in summary:
        lines.append(f"| {s['config']} | {fmt(s['citations_mean'], 1)} | {fmt(s['discarded_citations_mean'], 1)} | "
                     f"{fmt(s['flagged_without_citation_mean'], 1)} | {fmt(s['invented_rate_mean'])} | "
                     f"{fmt(s['input_tokens_mean'], 0)} | {fmt(s['output_tokens_mean'], 0)} | {fmt(s['elapsed_seconds_mean'], 1)} |")
    lines += ["", "Invented article rate: citations to a norm in the corpus but to an article the corpus does not have, "
              "over all citations that could be checked. Citations to norms outside the corpus are counted apart "
              "(not_in_corpus in runs.csv)."]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def evaluate(contracts, reports_by_run, out):
    by_name = {c["name"]: c for c in contracts}
    rows, clause_rows = [], []
    for (contract, config, rep), report in sorted(reports_by_run.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2])):
        rows.append(run_row(by_name[contract], config, rep, report))
        for finding in report["findings"]:
            label = label_for(finding["clause_index"], finding.get("clause_heading", ""), by_name[contract]["clauses"])
            clause_rows.append({"contract": contract, "config": config, "rep": rep,
                                "clause_index": finding["clause_index"], "heading": finding.get("clause_heading", "")[:60],
                                "label": label["label"] if label else "",
                                "expected_risk": (label or {}).get("expected_risk", ""), "risk": finding["risk"],
                                "evaluated": finding.get("evaluated", True), "verified": finding.get("verified"),
                                "citations": ";".join(c.get("source_id") or f"{c.get('norm')} art. {c.get('article')}"
                                                      for c in finding.get("citations", [])),
                                "discarded_citations": ";".join(str(c.get("source_id") or c.get("norm"))
                                                                for c in finding.get("discarded_citations", []))})
    summary = summarize(rows, reports_by_run)
    write_outputs(out, rows, clause_rows, summary)
    return summary


# ---------- API and Lambda ----------

class Api:
    def __init__(self, url, app_key):
        self.url, self.app_key, self.token = url.rstrip("/"), app_key, None

    def call(self, method, path, body=None, headers=None, raw=None, full_url=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        request = urllib.request.Request(full_url or f"{self.url}{path}", method=method, data=data)
        if raw is None:
            request.add_header("Content-Type", "application/json")
        if self.token and not full_url:
            request.add_header("Authorization", f"Bearer {self.token}")
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with urllib.request.urlopen(request, timeout=60) as r:
                payload = r.read()
                return r.status, json.loads(payload) if payload.startswith(b"{") else {}
        except urllib.error.HTTPError as e:
            payload = e.read()
            return e.code, json.loads(payload) if payload.startswith(b"{") else {"body": payload[:200].decode(errors="replace")}

    def session(self):
        status, body = self.call("POST", "/sessions", headers={"x-verifai-app-key": self.app_key})
        if status != 201:
            raise SystemExit(f"POST /sessions -> {status} {body}")
        self.token = body["token"]

    def analyze_pdf(self, pdf, country, timeout=900):
        content = pdf.read_bytes()
        digest = base64.b64encode(hashlib.sha256(content).digest()).decode()
        status, body = self.call("POST", "/analyses", body={
            "country": country, "sha256": digest, "size_bytes": len(content), "content_type": "application/pdf"})
        if status == 429 and body.get("code") == "SESSION_LIMIT_REACHED":
            self.session()
            status, body = self.call("POST", "/analyses", body={
                "country": country, "sha256": digest, "size_bytes": len(content), "content_type": "application/pdf"})
        if status != 201:
            raise SystemExit(f"POST /analyses -> {status} {body}")
        analysis_id, upload = body["id"], body["upload"]
        status, body = self.call(upload["method"], None, raw=content, headers=upload["headers"], full_url=upload["url"])
        if status != 200:
            raise SystemExit(f"Upload -> {status} {body}")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(5)
            status, body = self.call("GET", f"/analyses/{analysis_id}")
            if body.get("status") in ("COMPLETED", "FAILED"):
                return analysis_id, body
        raise SystemExit(f"Analysis {analysis_id} did not finish in {timeout} s")

    def delete(self, analysis_id):
        for attempt in range(3):
            status, _ = self.call("DELETE", f"/analyses/{analysis_id}")
            if status in (204, 404):
                return True
            time.sleep(2 ** attempt)
        return False


def fetch_json(url):
    with urllib.request.urlopen(url, timeout=60) as r:
        return json.loads(r.read())


def invoke_analyze(lambda_client, function, bucket, base_id, run_id, overrides):
    payload = {"analysis_id": run_id, "bucket": bucket, "processed_key": f"processed/{base_id}/text.json",
               "overrides": overrides}
    response = lambda_client.invoke(FunctionName=function, Payload=json.dumps(payload).encode())
    result = json.loads(response["Payload"].read() or b"{}")
    if response.get("FunctionError"):
        raise RuntimeError(f"{run_id}: {result.get('errorType')} {str(result.get('errorMessage'))[:300]}")
    return result["report_key"]


def parse_configs(values):
    configs = {}
    for value in values:
        name, _, spec = value.partition("=")
        parts = [p.strip() for p in spec.split(",")]
        if not name or len(parts) != 3:
            raise SystemExit(f"--config must be NAME=retrieval_mode,provider,model, not {value!r}")
        configs[name] = {"retrieval_mode": parts[0], "llm_provider": parts[1], "model": parts[2]}
    return configs


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--contracts", default=str(HERE / "contracts"))
    parser.add_argument("--config", action="append", help="NAME=retrieval_mode,provider,model (repeatable)")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--parallel", type=int, default=2, help="analyze invocations at the same time")
    parser.add_argument("--function", default="analyze")
    parser.add_argument("--bucket", default="verifai-auditoria")
    parser.add_argument("--region", default="eu-south-2")
    parser.add_argument("--pertinence-check", help="override PERTINENCE_CHECK for every run")
    parser.add_argument("--min-cosine", type=float, help="override PERTINENCE_MIN_COSINE for every run")
    parser.add_argument("--out", default=None)
    parser.add_argument("--keep", action="store_true", help="do not delete the analyses and eval reports")
    parser.add_argument("--from-reports", help="recompute the metrics from a reports/ folder, offline")
    args = parser.parse_args()

    contracts = load_contracts(args.contracts)
    out = Path(args.out or HERE / "results" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))

    if args.from_reports:
        reports = {}
        for path in Path(args.from_reports).glob("*__*__r*.json"):
            contract, config, rep = path.stem.split("__")
            reports[(contract, config, int(rep[1:]))] = json.loads(path.read_text(encoding="utf-8"))
        summary = evaluate(contracts, reports, out)
        print(json.dumps(summary, indent=2, default=str)[:3000])
        print(f"\nWritten to {out}")
        return

    import boto3
    from botocore.config import Config
    api = Api(os.environ["VERIFAI_API_URL"], os.environ["VERIFAI_APP_KEY"])
    lambda_client = boto3.client("lambda", region_name=args.region,
                                 config=Config(read_timeout=960, connect_timeout=10, retries={"max_attempts": 0}))
    s3 = boto3.client("s3", region_name=args.region)
    configs = parse_configs(args.config or DEFAULT_CONFIGS)
    reports_dir = out / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)

    api.session()
    analyses, eval_keys, reports, failures = [], [], {}, []
    try:
        for contract in contracts:
            print(f"[{contract['name']}] API pass ({contract.get('country', 'CO')})...", flush=True)
            analysis_id, status = api.analyze_pdf(contract["pdf_path"], contract.get("country", "CO"))
            analyses.append(analysis_id)
            if status["status"] != "COMPLETED":
                failures.append(f"{contract['name']}: API analysis {status.get('status')} {status.get('error_message', '')}")
                continue
            app_report = fetch_json(status["report_url"])
            # The production configuration (environment of the deployed Lambda), as config "app"
            reports[(contract["name"], "app", 1)] = app_report
            (reports_dir / f"{contract['name']}__app__r1.json").write_text(json.dumps(app_report, ensure_ascii=False), encoding="utf-8")

            jobs = []
            for name, config in configs.items():
                overrides = dict(config)
                if args.pertinence_check:
                    overrides["pertinence_check"] = args.pertinence_check
                if args.min_cosine is not None:
                    overrides["pertinence_min_cosine"] = args.min_cosine
                for rep in range(1, args.reps + 1):
                    run_id = f"{analysis_id}-{name}-r{rep}"
                    jobs.append((name, rep, run_id, {**overrides, "run_label": f"{contract['name']}:{name}:r{rep}"}))

            def run(job):
                name, rep, run_id, overrides = job
                started = time.monotonic()
                try:
                    key = invoke_analyze(lambda_client, args.function, args.bucket, analysis_id, run_id, overrides)
                except Exception as e:  # one failed run must not lose the others
                    return name, rep, None, f"{contract['name']} {name} r{rep}: {e}"
                eval_keys.append(key)
                report = json.loads(s3.get_object(Bucket=args.bucket, Key=key)["Body"].read())
                print(f"  {name} r{rep}: {report['summary']} in {time.monotonic() - started:.0f} s", flush=True)
                return name, rep, report, None

            with ThreadPoolExecutor(max_workers=args.parallel) as pool:
                for name, rep, report, error in pool.map(run, jobs):
                    if error:
                        failures.append(error)
                        print("  FAILED", error, flush=True)
                        continue
                    reports[(contract["name"], name, rep)] = report
                    (reports_dir / f"{contract['name']}__{name}__r{rep}.json").write_text(
                        json.dumps(report, ensure_ascii=False), encoding="utf-8")
    finally:
        if not args.keep:
            for analysis_id in analyses:
                if not api.delete(analysis_id):
                    failures.append(f"DELETE {analysis_id} not confirmed")
            for start in range(0, len(eval_keys), 1000):
                s3.delete_objects(Bucket=args.bucket, Delete={
                    "Objects": [{"Key": k} for k in eval_keys[start:start + 1000]], "Quiet": True})
            print(f"Deleted {len(analyses)} analyses and {len(eval_keys)} eval reports", flush=True)

    summary = evaluate(contracts, reports, out)
    print((out / "summary.md").read_text(encoding="utf-8"))
    if failures:
        print("FAILURES:\n  " + "\n  ".join(failures))
    print(f"Results in {out}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
