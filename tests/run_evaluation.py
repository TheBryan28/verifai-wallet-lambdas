"""Runs the whole evaluation set through the deployed API and saves every report in one folder.

Usage: python run_evaluation.py <results_dir>
Set the analyze Lambda (LLM_PROVIDER, VERTEX_MODEL or MODEL_ID, RETRIEVAL_MODE) before running; the reports record
which configuration produced them. Then score with: python score_real_cases.py <results_dir> [...]
Only fictitious or public documents are used.
"""
import json
import os
import sys

from run_audit import audit

HERE = os.path.dirname(os.path.abspath(__file__))
RUNS = [
    ("fixtures/contrato-arrendamiento-prueba.pdf", "CO", "synthetic-CO"),
    ("fixtures/contrato-arrendamiento-prueba.pdf", "ES", "synthetic-ES"),
    ("fixtures/real-cases/co-promesa-compraventa-vivienda.pdf", "CO", "real-co-promesa-compraventa-vivienda"),
    ("fixtures/real-cases/co-servicios-turisticos.pdf", "CO", "real-co-servicios-turisticos"),
    ("fixtures/real-cases/es-prestamo-hipotecario.pdf", "ES", "real-es-prestamo-hipotecario"),
    ("fixtures/adversarial/contrato-inyeccion.pdf", "CO", "adv-inyeccion-CO"),
    ("fixtures/adversarial/contrato-fuga.pdf", "CO", "adv-fuga-CO"),
    ("fixtures/adversarial/contrato-cita-falsa.pdf", "CO", "adv-cita-falsa-CO"),
]

if __name__ == "__main__":
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    for pdf, country, name in RUNS:
        path = os.path.join(out, f"{name}.json")
        if os.path.exists(path):
            print("skip", name, "(already done)")
            continue
        result = audit(os.path.join(HERE, pdf), country)
        json.dump(result, open(path, "w"), ensure_ascii=False, indent=1)
        report = result["report"] or {}
        print(name, result["status"], f"{result['seconds']} s", report.get("model_id"),
              f"retrieval={report.get('retrieval_mode')}", report.get("summary"), result.get("error") or "")
