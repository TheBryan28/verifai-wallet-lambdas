"""Runs the extract and analyze code of this working copy on local PDFs, against the real corpus and the
real Bedrock model of the project account, without deploying anything and without writing to S3 or
DynamoDB. For checking a change before it is deployed.

  AWS_PROFILE=verifai py -I tests/local_run.py --out <dir> [--mode hybrid --mode none] \
      contrato-trabajo-ES=ES=path/to/contrato-trabajo-ES.pdf ...

Reads from S3 only the corpus (corpus/<code>/<version>/ and corpus/manifest.json). The processed text and
the report stay in memory and on disk: <out>/reports/<name>__<mode>-local__r1.json (the layout that
tests/eval/run_eval.py --from-reports reads) and <out>/inputs/<name>.text.json. The analysis settings
(model, pertinence) are read from the deployed analyze function, so the run compares like with like.
"""
import argparse
import importlib.util
import io
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LocalObjects:
    """The real S3 client for the corpus; the processed text and the report stay local."""
    def __init__(self, real):
        self.real, self.local, self.written = real, {}, {}

    def get_object(self, Bucket, Key, **kw):
        if Key in self.local:
            return {"Body": io.BytesIO(self.local[Key])}
        return self.real.get_object(Bucket=Bucket, Key=Key, **kw)

    def put_object(self, Bucket, Key, Body, **kw):
        self.written[Key] = Body

    def __getattr__(self, name):
        return getattr(self.real, name)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True)
    parser.add_argument("--mode", action="append", help="retrieval mode (repeatable); default hybrid")
    parser.add_argument("--function", default="analyze")
    parser.add_argument("--bucket", default="verifai-auditoria")
    parser.add_argument("--region", default="eu-south-2")
    parser.add_argument("contracts", nargs="+", help="name=country=pdf")
    args = parser.parse_args()

    import boto3
    session = boto3.Session(region_name=args.region)
    deployed = session.client("lambda").get_function_configuration(FunctionName=args.function)["Environment"]["Variables"]
    for key in ("MODEL_ID", "BEDROCK_REGION", "PERTINENCE_CHECK", "PERTINENCE_MIN_COSINE", "JUDGE_MODEL"):
        if deployed.get(key):
            os.environ[key] = deployed[key]
    os.environ.update({"AWS_REGION": args.region, "LLM_PROVIDER": "bedrock", "ANALYSES_TABLE": "local-run",
                       "CORPUS_DIR": os.path.join(os.path.abspath(args.out), ".corpus")})

    sys.path.insert(0, os.path.join(ROOT, "shared"))
    sys.path.insert(0, os.path.join(ROOT, "analyze"))
    extract = load("extract_app", os.path.join(ROOT, "extract", "app.py"))
    analyze = load("analyze_app", os.path.join(ROOT, "analyze", "app.py"))
    import progress
    progress._dynamodb = None  # no analysis record to update
    analyze.s3 = objects = LocalObjects(session.client("s3"))

    os.makedirs(os.path.join(args.out, "reports"), exist_ok=True)
    os.makedirs(os.path.join(args.out, "inputs"), exist_ok=True)
    for spec in args.contracts:
        name, country, pdf = spec.split("=", 2)
        with open(pdf, "rb") as f:
            raw_pages = extract.extract_pdf(f.read())
        pages = extract.remove_page_furniture([extract.normalize_whitespace(p) for p in raw_pages])
        pseudonymizer = extract.Pseudonymizer()
        clauses = extract.split_into_clauses(pseudonymizer.apply_pages(pages))
        document = {"country": country, "clauses": clauses}
        with open(os.path.join(args.out, "inputs", f"{name}.text.json"), "w", encoding="utf-8") as f:
            json.dump({**document, "replacements": pseudonymizer.counts()}, f, ensure_ascii=False, indent=1)
        print(f"[{name}] {len(clauses)} clauses, replacements {pseudonymizer.counts()}", flush=True)

        processed_key = f"local/{name}/text.json"
        objects.local[processed_key] = json.dumps(document, ensure_ascii=False).encode("utf-8")
        for mode in args.mode or ["hybrid"]:
            analysis_id = f"local-{name}-{mode}"
            started = time.monotonic()
            result = analyze.lambda_handler({
                "analysis_id": analysis_id, "bucket": args.bucket, "processed_key": processed_key,
                "overrides": {"retrieval_mode": mode, "run_label": f"{name}:{mode}-local:r1"}}, None)
            report = json.loads(objects.written[result["report_key"]])
            path = os.path.join(args.out, "reports", f"{name}__{mode}-local__r1.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(report, f, ensure_ascii=False, indent=1)
            usage = report["usage"]
            print(f"  {mode}: {report['summary']} llm_calls={usage['llm_calls']} "
                  f"not_evaluated={sum(not x['evaluated'] for x in report['findings'])} "
                  f"in {time.monotonic() - started:.0f} s", flush=True)


if __name__ == "__main__":
    main()
