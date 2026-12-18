"""Verify the staged paper inputs, results and figures without Git or API calls."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path
import sys

from experiments.direct_reciprocity.judge_mismatch_detection_summary import load_judgments
from experiments.direct_reciprocity.workspace import (
    API_RECORDS, COMPARISON, DISTANCE, FIGURES_DIR, LABELS, OFF, ON,
    OPPONENTS, PAPER, POPULATION, QWEN_OFF, QWEN_ON, RECORDS, RUNS,
)
from .reproduce import preflight, read

ARMS = {"score", "accurate", "mismatched"}
TABLES = ("tableI_selectors", "tableII_probe_parameters", "tableIII_selection",
          "tableIV_sensitivity", "tableV_distance")
# Compare scientific values independently of paths and execution metadata.
SECONDARY_ANALYSES = (
    (RECORDS / OFF / "ANALYSIS.json", (("raw",), ("selected",), ("primary",))),
    (RECORDS / OFF / "role_analysis/ANALYSIS.json", (("summaries",),)),
    (RECORDS / ON / "ANALYSIS.json",
     tuple((key,) for key in ("thinking", "historical", "focus_holm_two", "configuration_differences_exploratory"))),
    *((RECORDS / run / "ANALYSIS.json", (("result",),)) for run in (QWEN_OFF, QWEN_ON)),
    *((relative, tuple(("configs", mode, "summaries") for mode in ("non_thinking", "thinking")))
      for relative in (OPPONENTS / "ANALYSIS.json", POPULATION / "behavior/ANALYSIS.json")),
)


class Check:
    def __init__(self):
        self.errors = []
        self.error_count = 0
        self.counts = Counter()

    def require(self, condition, reason):
        if not condition:
            self.error_count += 1
            if len(self.errors) < 200:
                self.errors.append(reason)
        return bool(condition)

    def equal(self, actual, expected, label):
        return self.require(actual == expected, f"{label}: expected {expected}, got {actual}")

    def files(self, expected, actual, label, *, exact=True):
        missing, extra = set(expected) - set(actual), set(actual) - set(expected)
        self.require(not missing, f"{label}: missing {len(missing)} files {sorted(missing)[:8]}")
        if exact:
            self.require(not extra, f"{label}: extra {len(extra)} files {sorted(extra)[:8]}")

    def artifact(self, path):
        ok = self.require(path.is_file() and path.stat().st_size > 0 and not path.is_symlink(),
                          f"missing or empty artifact: {path}")
        if ok:
            self.counts["artifacts"] += 1
        return ok

    def document(self, path):
        try:
            return read(path)
        except (OSError, ValueError) as exc:
            self.require(False, f"unreadable JSON {path}: {exc}")
            return {}

    def numeric(self, old, new, name):
        """Check original estimands, intervals, seed scores and counts recursively;
        permit extra metadata introduced by current analysis code."""
        if isinstance(old, dict):
            if self.require(isinstance(new, dict), f"{name}: expected object"):
                for key, value in old.items():
                    if self.require(key in new, f"{name}.{key}: missing"):
                        self.numeric(value, new[key], f"{name}.{key}")
        elif isinstance(old, list):
            if self.require(isinstance(new, list) and len(old) == len(new), f"{name}: list length mismatch"):
                for i, (x, y) in enumerate(zip(old, new)):
                    self.numeric(x, y, f"{name}[{i}]")
        elif isinstance(old, (int, float)) and not isinstance(old, bool):
            ok = isinstance(new, (int, float)) and not isinstance(new, bool)
            if ok:
                # The published precision is lower; this tighter absolute tolerance
                # allows only harmless floating-point recomputation differences.
                ok = math.isfinite(old) and math.isfinite(new) and abs(old - new) <= 1e-12
            self.require(ok, f"{name}: expected {old!r}, got {new!r}")
            self.counts["numeric_values"] += 1
        else:
            self.equal(new, old, name)


def verify_records(check, directory, run, *, initial):
    manifest = check.document(directory / "manifest.json")
    jobs = manifest.get("jobs", [])
    init_jobs = manifest.get("init_jobs", [])
    job_ids = {j["id"] for j in jobs}
    initial_ids = {j["id"] for j in init_jobs}
    contexts = {j["context"] for j in jobs}
    check.equal(len(jobs), 360, f"{run} manifest candidates")
    check.equal(len(job_ids), 360, f"{run} unique candidate ids")
    check.equal(len(init_jobs), initial, f"{run} manifest initialization jobs")
    check.equal(len(initial_ids), initial, f"{run} unique initialization ids")
    check.equal(len(contexts), 60, f"{run} unique parent contexts")
    check.equal(set(manifest.get("arms", [])), ARMS, f"{run} paper arms")
    check.equal(set(manifest.get("seeds", [])), set(range(200, 220)), f"{run} seeds")
    check.equal(Counter((j["context"], j["arm"]) for j in jobs),
                Counter({(context, arm): 2 for context in contexts for arm in ARMS}), f"{run} two draws per arm")
    expected = {"requests_candidates": job_ids, "requests_initial": initial_ids,
                "candidates": job_ids, "initial": initial_ids, "contexts": contexts,
                "selection_scores": job_ids | contexts, "holdout": job_ids | contexts,
                "populations": {f"s{i}" for i in range(200, 220)}}
    for folder, identifiers in expected.items():
        actual = {p.stem for p in (directory / folder).glob("*.json")}
        if not (not initial and folder == "initial"):
            check.files(identifiers, actual, f"{run}/{folder}")
    model = manifest.get("api", {}).get("model") or manifest.get("model")
    check.require(bool(model), f"{run} missing model")
    stat = Counter()
    for folder, identifiers in (("requests_candidates", job_ids), ("requests_initial", initial_ids)):
        for ident in identifiers:
            record = check.document(directory / folder / f"{ident}.json")
            status = record.get("status")
            stat[status] += 1
            check.require(status in {"valid", "invalid"}, f"{run}/{ident}: non-terminal status {status}")
            check.equal(record.get("model"), model, f"{run}/{ident} requested model")
            check.equal(record.get("returned_model"), model, f"{run}/{ident} returned model")
            if folder == "requests_candidates":
                candidate = check.document(directory / "candidates" / f"{ident}.json")
                check.equal(candidate.get("valid"), status == "valid", f"{run}/{ident} candidate validity")
                check.equal(candidate.get("id"), ident, f"{run}/{ident} candidate identity")
    for j in jobs:
        ident = j["id"]
        for folder in ("selection_scores", "holdout"):
            data = check.document(directory / folder / f"{ident}.json")
            check.equal(data.get("id"), ident, f"{run}/{folder}/{ident} identity")
            check.equal(data.get("context"), j["context"], f"{run}/{folder}/{ident} context")
    rows = check.document(directory / "SELECTIONS_SEALED.json").get("rows", [])
    seal_ids = [(r.get("context"), r.get("arm"), r.get("rule")) for r in rows]
    check.equal(len(rows), 540, f"{run} sealed decisions")
    check.equal(set(seal_ids), {(c, a, s) for c in contexts for a in ARMS for s in ("S1", "S2", "S3")},
                f"{run} sealed decision identities")
    job_lookup = {j["id"]: j for j in jobs}
    for row in rows:
        if row.get("winner"):
            winner = job_lookup.get(row["winner"], {})
            check.equal((winner.get("context"), winner.get("arm")), (row.get("context"), row.get("arm")),
                        f"{run} sealed winner pool {row['winner']}")
    complete = check.document(directory / "COMPLETE.json")
    check.equal(complete.get("candidates"), 360, f"{run} completion count")
    check.equal(complete.get("contexts"), 60, f"{run} completion contexts")
    # Old archive projection carries original timestamps/position assignments;
    # these are historical records, not newly dispatched requests.
    return {"model": model, "requests": sum(stat.values()), "valid": stat["valid"], "invalid": stat["invalid"],
            "terminal": stat["valid"] + stat["invalid"], "contexts": len(contexts), "sealed_decisions": len(rows)}


def verify_label_recount(check, output):
    rows = load_judgments(output)
    labels = check.document(output / "analysis/cached_labels.json")
    reference = check.document(output / LABELS / "summary.json")
    for field in ("jev_model", "summary_model", "files_judged", "failed", "threshold", "confidence_gate", "by_arm"):
        check.numeric(reference[field], labels.get(field), f"Appendix E.2/{field}")
    check.equal(labels.get("files_judged"), len(rows), "recount judgment total")
    check.equal(labels.get("failed"), 0, "recount failure count")
    check.equal(labels.get("threshold"), 0.4, "recount threshold")
    check.equal(labels.get("confidence_gate"), 0.6, "recount confidence gate")
    check.counts["appendix_e2_judgments"] = len(rows)
    # Rebuild the two denominators from individual judgments, independently of the exporter.
    table = [["arm", "total", "flagged", "flagged_kept_using", "flagged_discarded", "flagged_unclear",
              "all_kept_using", "all_discarded", "all_unclear"]]
    for arm in ("accurate", "mismatched"):
        subset = [r for r in rows if r["arm"] == arm]
        flagged = [r for r in subset if r["origin_prob_questions"] >= .4 and r["origin_confidence"] >= .6]
        check.equal(len(subset), 120, f"{arm} judgment rows")
        check.equal(len(flagged), 31 if arm == "mismatched" else 0, f"Appendix E.2 {arm} flagged")
        counts = labels.get("by_arm", {}).get(arm, {})
        check.equal(Counter(counts.get("labels", {})), Counter(r["origin_choice"] for r in subset),
                    f"{arm} origin choices")
        check.equal(counts.get("leaning"), sum(r["origin_prob_questions"] >= .4 for r in subset),
                    f"{arm} probability threshold")
        check.equal(counts.get("confident"), len(flagged), f"{arm} flagged total")
        line = [arm, str(len(subset)), str(len(flagged))]
        for key, group in (("resolutions_among_confident", flagged), ("resolutions", subset)):
            values = {v: sum(r["resolution_choice"] == v for r in group)
                      for v in ("kept_using", "discarded", "unclear")}
            check.equal(counts.get(key), values, f"{arm} {key}")
            line.extend(map(str, values.values()))
        table.append(line)
    check.equal(table[-1][3:], ["30", "1", "0", "119", "1", "0"], "Appendix E.2 Mismatched handling")
    with (output / "analysis/appendix_e2.csv").open(encoding="utf-8", newline="") as handle:
        check.equal(list(csv.reader(handle)), table, "Appendix E.2 table")


def verify_provenance(check, output):
    hashes = read(output / "api_call/INPUT_MANIFEST.json")["sha256"]
    inputs = [output / API_RECORDS / run for run in RUNS]
    inputs.extend(output / LABELS / folder for folder in ("judgments", "summaries"))
    files = {p.relative_to(output).as_posix(): p for root in inputs for p in root.rglob("*") if p.is_file()}
    check.files(hashes, files, "archived records")
    for name, path in files.items():
        if check.require(not path.is_symlink() and hashlib.sha256(path.read_bytes()).hexdigest() == hashes.get(name),
                         f"Archived file checksum mismatch: {name}"):
            check.counts["provenance_files"] += 1
        if path.is_relative_to(output / API_RECORDS):
            counterpart = output / RECORDS / path.relative_to(output / API_RECORDS)
            if counterpart.is_file() and "_reproduct." not in path.name:
                check.require(hashlib.sha256(counterpart.read_bytes()).hexdigest() == hashes.get(name),
                              f"Analysis record differs from API archive: {name}")
    stats = {run: verify_records(check, output / API_RECORDS / run, run,
                                 initial=240 if run == OFF else 0) for run in RUNS}
    check.equal(sum(v["terminal"] for v in stats.values()), 1680, "all terminal records")
    return stats


def validate(output):
    check = Check()
    manifest = preflight(output)
    check.counts["paper_files"] = len(manifest["sha256"])
    stats = verify_provenance(check, output) if (output / "api_call").exists() else {}
    verify_label_recount(check, output)
    analysis = output / "analysis"
    comparison = output / COMPARISON
    old = check.document(comparison / "cross_model_mainline_data.json")
    new = check.document(comparison / "cross_model_mainline_data_reproduct.json")
    expected_groups = {"DeepSeek/OFF", "DeepSeek/ON", "Qwen/OFF", "Qwen/ON"}
    check.equal(set(old.get("statistics", {})), expected_groups, "historical headline groups")
    check.equal(set(new.get("statistics", {})), expected_groups, "recomputed headline groups")
    check.numeric(old.get("statistics", {}), new.get("statistics", {}), "headline_statistics")
    old = check.document(comparison / "score_baseline_data.json")
    new = check.document(comparison / "score_baseline_data_reproduct.json")
    for config in expected_groups:
        old_row = old.get("configurations", {}).get(config, {})
        new_row = new.get("configurations", {}).get(config, {})
        for metric in ("comparisons", "score_raw_gain", "score_s3_gain"):
            if check.require(metric in old_row and metric in new_row, f"{config} missing score metric {metric}"):
                check.numeric(old_row[metric], new_row[metric], f"score_baseline.{config}.{metric}")

    for relative, branches in SECONDARY_ANALYSES:
        path = output / relative
        original = check.document(path)
        recomputed = check.document(path.with_name(path.stem + "_reproduct.json"))
        for branch in branches:
            before, after = original, recomputed
            for key in branch:
                if not check.require(isinstance(before, dict) and isinstance(after, dict)
                                     and key in before and key in after,
                                     f"{relative}: missing scientific branch {'/'.join(branch)}"):
                    break
                before, after = before[key], after[key]
            else:
                check.numeric(before, after, str(relative) + ":" + "/".join(branch))
    for mode in ("off", "on"):
        stem = f"mismatch_distance_thinking_{mode}"
        reference = check.document(analysis / "reference" / f"{stem}.json")
        actual = check.document(output / DISTANCE / f"{stem}_reproduct.json")
        for key in ("rows", "distance_summary", "distance_diagnostics", "weak_mismatch_sensitivity"):
            check.numeric(reference[key], actual.get(key), stem + "/" + key)

    for stem in (*TABLES, "extra_primary_test", "extra_score_baseline", "extra_score_failures"):
        name = f"{stem}_reproduct.csv"
        with (analysis / "tables" / name).open(encoding="utf-8-sig", newline="") as table:
            if check.require(list(csv.reader(table)) == manifest["tables"][name], f"Different cells in {name}"):
                check.counts["matching_tables"] += 1
        check.artifact(analysis / "tables" / f"{stem}_reproduct.tex")

    for number in range(1, 8):
        for extension in (("pdf", "png") if number == 1 else ("pdf", "png", "svg")):
            path = output / FIGURES_DIR / f"figure{number}.{extension}"
            if check.artifact(path):
                with path.open("rb") as stream:
                    head = stream.read(1024)
                signature = (head.startswith(b"%PDF") if extension == "pdf" else
                             head.startswith(b"\x89PNG\r\n\x1a\n") if extension == "png" else b"<svg" in head)
                check.require(signature, f"invalid {extension} file signature: {path}")
    figures = check.document(output / "plot/FIGURES_MANIFEST.json")
    check.equal(figures.get("status"), "passed", "figure manifest status")
    check.equal(figures.get("data_origin"), "historical_archive", "figure provenance")
    check.require(figures.get("new_data_only") is False, "figures falsely marked new data")
    check.equal({v.get("figure") for v in figures.get("figures", [])}, {f"figure{i}" for i in range(1, 8)},
                "figure manifest delivery")
    report = check.document(output / "RUN_REPORT.json")
    check.equal(report.get("status"), "passed", "offline reproduction status")
    check.equal(report.get("live_api_calls"), 0, "offline model calls")
    return {"status": "failed" if check.error_count else "passed",
            "checked": dict(check.counts), "runs": stats,
            "total_terminal": sum(v["terminal"] for v in stats.values()),
            "error_count": check.error_count, "errors": check.errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=PAPER)
    args = parser.parse_args()
    try:
        result = validate(args.output.resolve())
    except (OSError, ValueError, TypeError, KeyError, csv.Error) as exc:
        result = {"status": "failed", "error_count": 1, "errors": [f"{type(exc).__name__}: {exc}"]}
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
