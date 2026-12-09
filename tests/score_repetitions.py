"""Summarizes repeated runs written by run_audit.py: results_dir/r1, r2, r3 ... each with the 4 real-case
contracts and Ban100. Prints detection (real cases), agreement with the lawyer (Ban100), stability
(same risk in every repetition), time and cost per analysis.

Usage: python score_repetitions.py results_dir [results_dir ...]
"""
import glob
import json
import os
import statistics
import sys

import score_lawyer_labels as lawyer
import score_real_cases as real

PRICES = {"google": (0.825, 4.125), "anthropic": (3.0, 15.0)}  # USD per million tokens (input, output)


def cost(report):
    family = "anthropic" if "anthropic" in report["model_id"] or "claude" in report["model_id"] else "google"
    pin, pout = PRICES[family]
    usage, judge = report["usage"], report["usage"].get("judge", {})
    return ((usage["input_tokens"] + judge.get("input_tokens", 0)) * pin
            + (usage["output_tokens"] + judge.get("output_tokens", 0)) * pout) / 1e6


def summarize(results_dir):
    reps = sorted(glob.glob(os.path.join(results_dir, "r*")))
    f1_hm, f1_h, lawyer_f1, lawyer_level, costs, seconds = [], [], [], [], [], []
    risks = {}
    for rep in reps:
        _, rows, tot, metrics = real.score(rep)
        f1_hm.append(metrics["f1"])
        tp = sum(1 for r in rows if r[2] == "ABUSIVA" and r[3] == "high")
        fp = sum(1 for r in rows if r[2] != "ABUSIVA" and r[3] == "high")
        fn = sum(1 for r in rows if r[2] == "ABUSIVA" and r[3] != "high" and r[6] != "merged")
        f1_h.append(round(2 * tp / max(1, 2 * tp + fp + fn), 2))
        model, c, p, r, f1, same, extra, other = lawyer.score(rep)
        lawyer_f1.append(f1)
        lawyer_level.append(same)
        for path in glob.glob(os.path.join(rep, "*.json")):
            if "score" in path:
                continue
            report = json.load(open(path))["report"]
            costs.append(cost(report))
            seconds.append(report["elapsed_seconds"])
            for f in report["findings"]:
                risks.setdefault((os.path.basename(path), f["clause_index"]), []).append(f["risk"])
    complete = [v for v in risks.values() if len(v) == len(reps)]
    stable = sum(1 for v in complete if len(set(v)) == 1)
    stable_flag = sum(1 for v in complete if len({x in ("high", "medium") for x in v}) == 1)
    return {"dir": os.path.basename(results_dir.rstrip("/")), "model": model, "reps": len(reps),
            "f1_high_or_medium": f1_hm, "f1_high": f1_h, "ban100_f1_vs_lawyer": lawyer_f1,
            "ban100_same_level_of_12": lawyer_level,
            "same_risk_all_reps": f"{stable}/{len(complete)} ({stable / max(1, len(complete)):.0%})",
            "same_flag_all_reps": f"{stable_flag}/{len(complete)} ({stable_flag / max(1, len(complete)):.0%})",
            "usd_per_analysis": round(statistics.mean(costs), 3),
            "seconds_median_max": (round(statistics.median(seconds)), round(max(seconds)))}


if __name__ == "__main__":
    for d in sys.argv[1:]:
        print(json.dumps(summarize(d), ensure_ascii=False))
