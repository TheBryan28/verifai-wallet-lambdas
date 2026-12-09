"""Golden segmentation of the real test PDFs: fails when a change to extract alters how they are split.

  py -I tests/segmentation_golden.py            # check
  py -I tests/segmentation_golden.py --update   # after a deliberate change, review the diff and update

tests/segmentation_golden.json keeps, per PDF, the heading, page and word count of every clause and the
pseudonymization counts.
"""
import importlib.util
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ANALYSES_TABLE", "x")
os.environ.setdefault("AWS_REGION", "eu-south-2")
sys.path.insert(0, os.path.join(ROOT, "shared"))
spec = importlib.util.spec_from_file_location("extract_app", os.path.join(ROOT, "extract", "app.py"))
extract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(extract)

PDFS = ["tests/fixtures/contrato-arrendamiento-prueba.pdf", "tests/eval/contracts/contrato-prestamo-hipotecario-ES.pdf",
        "tests/eval/contracts/contrato-trabajo-ES.pdf", "tests/eval/contracts/contrato-gimnasio-ES.pdf"]
GOLDEN = os.path.join(ROOT, "tests", "segmentation_golden.json")


def segment(path):
    with open(os.path.join(ROOT, path), "rb") as f:
        raw = extract.extract_pdf(f.read())
    pages = extract.remove_page_furniture([extract.normalize_whitespace(p) for p in raw])
    pseudonymizer = extract.Pseudonymizer()
    clauses = extract.split_into_clauses(pseudonymizer.apply_pages(pages))
    return {"clauses": [[c["heading"][:80], c["page"], c["word_count"]] for c in clauses],
            "replacements": pseudonymizer.counts()}


def main():
    current = {path: segment(path) for path in PDFS}
    if "--update" in sys.argv:
        with open(GOLDEN, "w", encoding="utf-8", newline="\n") as f:
            json.dump(current, f, ensure_ascii=False, indent=1)
        print(f"Updated {GOLDEN}")
        return 0
    with open(GOLDEN, encoding="utf-8") as f:
        golden = json.load(f)
    failures = 0
    for path in PDFS:
        expected, got = golden.get(path), current[path]
        ok = expected == got
        failures += not ok
        print(f"{'OK ' if ok else 'BAD'} {path}: {len(got['clauses'])} clauses {got['replacements']}")
        if not ok and expected:
            for i in range(max(len(expected["clauses"]), len(got["clauses"]))):
                e = expected["clauses"][i] if i < len(expected["clauses"]) else None
                g = got["clauses"][i] if i < len(got["clauses"]) else None
                if e != g:
                    print(f"    {i + 1}: expected {e}\n        got      {g}")
            if expected["replacements"] != got["replacements"]:
                print(f"    replacements: expected {expected['replacements']} got {got['replacements']}")
    print("\nALL PASSED" if not failures else f"\n{failures} PDF(s) changed")
    return failures


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
