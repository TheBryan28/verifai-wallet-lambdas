"""Offline test of the evaluation metrics (no AWS): py -I -X utf8 tests/eval/metrics_test.py"""
import csv
import importlib.util
import json
import math
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("run_eval", HERE / "run_eval.py")
ev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ev)

contracts = ev.load_contracts(HERE / "contracts")
contract = [c for c in contracts if c["name"] == "contrato-arrendamiento-prueba"][0]
assert contract["pdf_path"].exists(), contract["pdf_path"]
labels = contract["clauses"]

HEADINGS = ["Preamble", "PRIMERA.- OBJETO.", "SEGUNDA.- TÉRMINO.", "TERCERA.- CANON Y REAJUSTE.", "CUARTA.- DEPÓSITO.",
            "QUINTA.- MORA.", "SEXTA.- INSPECCIÓN DEL INMUEBLE.", "SÉPTIMA.- REPARACIONES.",
            "OCTAVA.- TERMINACIÓN POR PARTE DEL ARRENDATARIO.", "NOVENA.- TERMINACIÓN POR PARTE DEL ARRENDADOR.",
            "DÉCIMA.- RENUNCIAS.", "UNDÉCIMA.- SUBARRIENDO Y CESIÓN.", "DUODÉCIMA.- SERVICIOS PÚBLICOS.",
            "DÉCIMA TERCERA.- DATOS PERSONALES.", "DÉCIMA CUARTA.- CLÁUSULA PENAL.", "DÉCIMA QUINTA.- RESTITUCIÓN.",
            "DÉCIMA SEXTA.- NOTIFICACIONES."]

# Every heading of the fixture gets a label, and the longest prefix wins
found = [ev.label_for(i + 1, h, labels) for i, h in enumerate(HEADINGS)]
assert all(found), [h for h, l in zip(HEADINGS, found) if not l]
assert ev.label_for(11, "DÉCIMA.- RENUNCIAS.", labels)["basis"].startswith("Waiver")
assert ev.label_for(14, "DÉCIMA TERCERA.- DATOS PERSONALES.", labels)["basis"].startswith("Ley 1581")
assert ev.label_for(3, "anything", {"#3": {"label": "lawful"}}) == {"label": "lawful"}
abusive = [i + 1 for i, l in enumerate(found) if l["label"] == "abusive"]


def report(risks, mode="hybrid", citations=None):
    findings = []
    for i, heading in enumerate(HEADINGS):
        risk = risks.get(i + 1, "none")
        findings.append({"clause_index": i + 1, "clause_heading": heading, "risk": risk, "verified": True,
                         "citations": (citations or {}).get(i + 1, [])})
    return {"retrieval_mode": mode, "model_id": "m", "llm_provider": "bedrock", "corpus_version": "CO@x",
            "summary": {level: sum(1 for f in findings if f["risk"] == level) for level in ev.RISK_LEVELS},
            "findings": findings, "usage": {"input_tokens": 100, "output_tokens": 10, "llm_calls": 1},
            "elapsed_seconds": 10.0}


# Perfect detector at "high"
perfect = report({i: "high" for i in abusive})
m = ev.classification(perfect["findings"], labels, {"high"})
assert (m["precision"], m["recall"], m["f1"]) == (1.0, 1.0, 1.0) and m["tp"] == len(abusive) and m["tn"] == 4, m

# Half of the abusive clauses as medium, one lawful clause as high
half = {i: ("high" if n % 2 == 0 else "medium") for n, i in enumerate(abusive)}
half[2] = "high"  # PRIMERA, lawful
strict = ev.classification(report(half)["findings"], labels, {"high"})
lenient = ev.classification(report(half)["findings"], labels, {"high", "medium"})
highs = sum(1 for n in range(len(abusive)) if n % 2 == 0)
assert strict["tp"] == highs and strict["fp"] == 1 and strict["fn"] == len(abusive) - highs, strict
assert lenient["recall"] == 1.0 and lenient["fp"] == 1, lenient

# Fleiss kappa: identical repetitions -> 1; a textbook-style mixed case
assert ev.fleiss_kappa([["high"] * 3, ["none"] * 3]) == 1.0
assert ev.fleiss_kappa([["high"] * 3, ["high"] * 3]) == 1.0
k = ev.fleiss_kappa([["high", "high", "none"], ["none", "none", "none"], ["high", "high", "high"], ["low", "none", "low"]])
assert 0 < k < 1, k
# Reference value computed by hand: P_i = [1/3, 1, 1, 1/3] -> P̄ = 2/3; p = [5/12, 0, 2/12, 5/12] -> P̄e = 54/144
assert math.isclose(k, (2 / 3 - 54 / 144) / (1 - 54 / 144)), k

# Baseline without RAG: invented article rate
free = report({i: "high" for i in abusive}, mode="none", citations={3: [
    {"norm": "Ley 820 de 2003", "article": "20", "corpus_check": "found_in_corpus", "quote_in_source": True},
    {"norm": "Ley 820 de 2003", "article": "999", "corpus_check": "nonexistent_article"},
    {"norm": "Ley 1328 de 2009", "article": "11", "corpus_check": "not_in_corpus"}]})
counts = ev.citation_counts(free)
assert counts["invented_rate"] == 0.5 and counts["not_in_corpus"] == 1 and counts["quote_matches"] == 1, counts

# Whole pipeline offline, as --from-reports does
reports = {}
for rep in (1, 2, 3):
    reports[("contrato-arrendamiento-prueba", "stable", rep)] = perfect
    risks = {i: "high" for i in abusive}
    if rep == 3:
        risks[abusive[0]] = "medium"
    reports[("contrato-arrendamiento-prueba", "noisy", rep)] = report(risks)
with tempfile.TemporaryDirectory() as tmp:
    summary = ev.evaluate(contracts, reports, Path(tmp))
    by_config = {s["config"]: s for s in summary}
    assert by_config["stable"]["high_f1_mean"] == 1.0 and by_config["stable"]["high_f1_sd"] == 0.0
    assert by_config["stable"]["same_risk_all_reps"] == 1.0 and by_config["stable"]["fleiss_kappa"] == 1.0
    assert by_config["noisy"]["same_risk_all_reps"] == (len(HEADINGS) - 1) / len(HEADINGS)
    assert by_config["noisy"]["high_f1_sd"] > 0
    with open(Path(tmp) / "runs.csv", encoding="utf-8") as f:
        assert len(list(csv.DictReader(f))) == 6
    with open(Path(tmp) / "clauses.csv", encoding="utf-8") as f:
        assert len(list(csv.DictReader(f))) == 6 * len(HEADINGS)
    text = (Path(tmp) / "summary.md").read_text(encoding="utf-8")
    assert "| stable |" in text and "Fleiss" in text
    print(text)

print("ALL PASSED")
