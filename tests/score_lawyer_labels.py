"""Scores Ban100 reports against the lawyer's review (fixtures/public-cases/co-ban100-tarjeta.labels.json).

Usage: python score_lawyer_labels.py results_dir [results_dir ...]
Each directory holds a public-co-ban100-tarjeta.json written by run_audit.py. A clause counts as
flagged when its risk is high or medium.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LABELS = json.load(open(os.path.join(HERE, "fixtures/public-cases/co-ban100-tarjeta.labels.json")))
FLAGGED = ("high", "medium")


def score(results_dir):
    report = json.load(open(os.path.join(results_dir, "public-co-ban100-tarjeta.json")))["report"]
    risks = {f["clause_heading"].split()[0]: f["risk"] for f in report["findings"]}
    counts = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    same_level = 0
    for key, label in LABELS["reviewed"].items():
        risk = risks.get(key, "missing")
        flagged = risk in FLAGGED
        counts["tp" if label["abusive"] and flagged else "fn" if label["abusive"] else "fp" if flagged else "tn"] += 1
        same_level += risk in label["risk"].replace("-", " ").split()
    extra = {key: risks.get(key, "missing") for key in LABELS["also_flagged_outside_the_12"] if key not in LABELS["reviewed"]}
    not_flagged_by_her = [key for key, risk in risks.items()
                          if key not in LABELS["reviewed"] and key not in extra and risk in FLAGGED]
    p = counts["tp"] / max(1, counts["tp"] + counts["fp"])
    r = counts["tp"] / max(1, counts["tp"] + counts["fn"])
    f1 = 2 * p * r / max(1e-9, p + r)
    return report.get("model_id"), counts, round(p, 2), round(r, 2), round(f1, 2), same_level, extra, not_flagged_by_her


if __name__ == "__main__":
    print("results | model | TP FP FN TN | P | R | F1 | same level (of 12) | her extra flags | flagged, she did not")
    for d in sys.argv[1:]:
        model, c, p, r, f1, same, extra, other = score(d)
        print(f"{os.path.basename(d.rstrip('/'))} | {model} | {c['tp']} {c['fp']} {c['fn']} {c['tn']} | {p} | {r} | "
              f"{f1} | {same} | {extra} | {other}")
