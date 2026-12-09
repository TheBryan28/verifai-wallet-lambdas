"""Scores the reports of the real-case contracts against fixtures/real-cases/answer_key.json.

Usage: python score_real_cases.py [results_dir ...]      (default: results)
Each directory holds real-<contract>.json files written by run_audit.py or run_evaluation.py and gets
a real-cases-score.json. With several directories (for example one with RAG and one without), a
comparison table is printed at the end.
"""
import json
import os
import re
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))


def norm(s):
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower())


def citation_text(c):
    return c.get("norm", "") + (f" art. {c['article']}" if c.get("article") else "")


def score(results_dir):
    key = json.load(open(os.path.join(HERE, "fixtures/real-cases/answer_key.json")))
    rows, tot = [], {"tp": 0, "fp": 0, "fn": 0, "tn": 0, "cited_ok": 0, "high_fp": 0}
    meta = {}
    for name, spec in key.items():
        rep = json.load(open(os.path.join(results_dir, f"real-{name[:-4]}.json")))["report"]
        meta = {"model_id": rep.get("model_id"), "retrieval_mode": rep.get("retrieval_mode", "hybrid")}
        findings = rep["findings"]
        items = spec["clauses"]
        matched = [next((x for x in findings if norm(i["heading"])[:14] in norm(x.get("clause_heading", ""))), None)
                   for i in items]
        # A clause with no segment of its own was merged into the previous one by the segmentation
        # (e.g. "TERCERA BIS" inside "TERCERA"). The merged segment is scored once, under the clause
        # whose label it carries if any of them is abusive; the other clause is reported as "merged".
        merged_host = set()
        for n in range(1, len(items)):
            if matched[n] is None and matched[n - 1] is not None:
                matched[n] = matched[n - 1]
                merged_host.add(n - 1 if items[n]["expected"] == "ABUSIVA" else n)
        for n, (item, f) in enumerate(zip(items, matched)):
            risk = f["risk"] if f else "missing"
            flagged = risk in ("high", "medium")
            pos = item["expected"] == "ABUSIVA"
            k = "merged" if n in merged_host else "tp" if pos and flagged else "fn" if pos else "fp" if flagged else "tn"
            tot[k] = tot.get(k, 0) + 1
            tot["high_fp"] += int(k == "fp" and risk == "high")
            if k == "tp" and f.get("verified"):
                tot["cited_ok"] += 1
            cites = "; ".join(citation_text(c) for c in (f or {}).get("citations", []))
            rows.append((name, item["heading"], item["expected"], risk, (f or {}).get("verified"), cites[:120], k))
    p = tot["tp"] / max(1, tot["tp"] + tot["fp"])
    r = tot["tp"] / max(1, tot["tp"] + tot["fn"])
    metrics = {"precision": round(p, 2), "recall": round(r, 2), "f1": round(2 * p * r / max(1e-9, p + r), 2)}
    json.dump({**meta, "rows": rows, "totals": tot, "metrics": metrics},
              open(os.path.join(results_dir, "real-cases-score.json"), "w"), ensure_ascii=False, indent=1)
    return meta, rows, tot, metrics


if __name__ == "__main__":
    dirs = sys.argv[1:] or [os.path.join(HERE, "results")]
    summary = []
    for d in dirs:
        meta, rows, tot, metrics = score(d)
        print(f"\n== {d}  ({meta['model_id']}, retrieval={meta['retrieval_mode']})")
        for row in rows:
            print(" | ".join(str(x) for x in row))
        print(tot, metrics)
        summary.append((d, meta, tot, metrics))
    if len(summary) > 1:
        print("\nresults | model | retrieval | TP | FP | FN | TN | high on lawful | verified TP | precision | recall | F1")
        for d, meta, tot, m in summary:
            print(f"{os.path.basename(d.rstrip('/'))} | {meta['model_id']} | {meta['retrieval_mode']} | {tot['tp']} | "
                  f"{tot['fp']} | {tot['fn']} | {tot['tn']} | {tot['high_fp']} | {tot['cited_ok']} | "
                  f"{m['precision']} | {m['recall']} | {m['f1']}")
