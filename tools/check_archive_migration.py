"""Read-only acceptance test for an archived paper dataset migrated to output/.

Usage: python -m tools.check_archive_migration --output output

The validator independently inventories the historical Git tree and the current
results directory, checks byte identity, and verifies paper data and artifacts.
It never invokes the experimental workflow or any external/model API.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
RUNS = (
    "feedback_specificity_v2",
    "feedback_specificity_thinking_384k_20260923",
    "qwen3_8/off",
    "qwen3_8/on",
)
ARMS = {"score", "accurate", "mismatched"}
CORE_FOLDERS = {
    "requests_initial", "requests_candidates", "initial", "populations", "contexts",
    "candidates", "selection_scores", "holdout", "arm_logs", "attempt_history",
    "evaluation_history",
}
IDENTITY_FILES = {"manifest.json", "PROMPTS_SEALED.json", "SELECTIONS_SEALED.json"}
TABLES = ("tableI_selectors", "tableII_probe_parameters", "tableIII_selection",
          "tableIV_sensitivity", "tableV_distance")
REFERENCE_DIR = "model_comparison_20260928"
# Scientific branches from the original stored analyses (metadata such as
# absolute output paths is deliberately not an estimand).
SECONDARY_ANALYSES = (
    ("feedback_specificity_v2/ANALYSIS.json", (("raw",), ("selected",), ("primary",))),
    ("feedback_specificity_v2/role_analysis/ANALYSIS.json", (("summaries",),)),
    ("feedback_specificity_thinking_384k_20260923/ANALYSIS.json",
     tuple((key,) for key in ("thinking", "historical", "focus_holm_two", "configuration_differences_exploratory"))),
    *((f"qwen3_8/{mode}/ANALYSIS.json", (("result",),)) for mode in ("off", "on")),
    *((relative, tuple(("configs", mode, "summaries") for mode in ("non_thinking", "thinking")))
      for relative in ("figure4_opponent_profiles_20260926/ANALYSIS.json",
                       "reciprocity_population_visuals_20260924/behavior/ANALYSIS.json")),
)
# The archived export predates final continuous manuscript numbering. Compare
# its exact CSV cells after mapping to the corresponding modern table names.
TABLE_MIGRATION = {
    "tableS1_probe_parameters": "tableII_probe_parameters",
    "tableS2_primary": "extra_primary_test",
    "tableS3_sensitivity": "tableIV_sensitivity",
    "tableS4_selection": "tableIII_selection",
    "tableS5_distance": "tableV_distance",
    "tableS6_score_baseline": "extra_score_baseline",
    "tableS7_score_failures": "extra_score_failures",
}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def file_digest(path, algorithm="sha256", *, git_blob=False):
    h = hashlib.new(algorithm)
    if git_blob:
        h.update(f"blob {path.stat().st_size}\0".encode())
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def inventory(directory):
    return {p.relative_to(directory).as_posix(): p for p in directory.rglob("*")
            if p.is_file() or p.is_symlink()}


def git_inventory(commit):
    """Return file names and actual Git-object hashes; no reliance on import metadata."""
    data = git("ls-tree", "-rz", "--full-tree", commit, "results")
    files = {}
    for entry in data.split(b"\0"):
        if not entry:
            continue
        metadata, name = entry.split(b"\t", 1)
        mode, object_type, oid = metadata.decode().split()
        if object_type != "blob" or mode not in ("100644", "100755"):
            raise ValueError("unsupported non-regular historical entry: " + name.decode())
        files[name.decode()[len("results/"):]] = oid
    return files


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

    def copy(self, destination, expected_hash, label, *, git_blob=False):
        if not self.require(destination.is_file() and not destination.is_symlink(), f"{label}: missing or non-regular file {destination}"):
            return
        try:
            actual = file_digest(destination, "sha1" if git_blob else "sha256", git_blob=git_blob)
            self.require(actual == expected_hash, f"{label}: byte mismatch {destination}")
            self.counts[label] += 1
        except OSError as exc:
            self.require(False, f"{label}: cannot read {destination}: {exc}")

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
    paths = sorted((output / "analysis/results/mismatch_detection_jev/judgments").glob("*.json"))
    rows = [check.document(p) for p in paths]
    labels = check.document(output / "analysis/cached_labels.json")
    check.equal(len(rows), 240, "historical reasoning judgments")
    check.equal(labels.get("files_judged"), len(rows), "recount judgment total")
    check.equal(labels.get("failed"), sum(not row.get("ok") for row in rows), "recount failure count")
    check.equal(labels.get("threshold"), 0.4, "recount threshold")
    check.equal(labels.get("confidence_gate"), 0.6, "recount confidence gate")
    for arm in ("accurate", "mismatched"):
        subset = [r for r in rows if r.get("arm") == arm and r.get("origin_prob_questions") is not None]
        check.equal(len(subset), 120, f"{arm} judgment rows")
        counts = labels.get("by_arm", {}).get(arm, {})
        check.equal(counts.get("files"), len(subset), f"{arm} recount files")
        for key, source_field, values in (("labels", "origin_choice", ("questions_its_origin", "accepts_as_labelled", "silent")),
                                          ("resolutions", "resolution_choice", ("kept_using", "discarded", "unclear"))):
            want = {v: sum(r.get(source_field) == v for r in subset) for v in values}
            check.equal(counts.get(key), want, f"{arm} {key}")
        leaning = [r for r in subset if r["origin_prob_questions"] >= 0.4]
        check.equal(counts.get("leaning"), len(leaning), f"{arm} leaning count")
        check.equal(counts.get("confident"), sum((r.get("origin_confidence") or 0) >= .6 for r in leaning),
                    f"{arm} confident count")


def validate(output, source_ref, source_dir):
    check = Check()
    commit = git("rev-parse", "--verify", f"{source_ref}^{{commit}}").decode().strip()
    source_files = git_inventory(commit)
    archive = output / "archive/results"
    check.require(source_files, "historical source tree is empty")
    check.files(source_files, inventory(archive), "exact Git archive")
    for relative, oid in source_files.items():
        check.copy(archive / relative, oid, "git_archive_files", git_blob=True)

    working_archive = output / "archive/working-results"
    working_files = inventory(source_dir)
    check.require(source_dir.is_dir(), f"missing working results source {source_dir}")
    check.files(working_files, inventory(working_archive), "exact working-results archive")
    for relative, path in working_files.items():
        if check.require(path.is_file() and not path.is_symlink(), f"unsupported source file: {path}"):
            check.copy(working_archive / relative, file_digest(path), "working_archive_files")

    # Verify canonical copies independently against Git blob identities. Analysis
    # may write new *_reproduct outputs, never replace immutable input evidence.
    for relative, oid in source_files.items():
        run = next((r for r in RUNS if relative.startswith(r + "/")), None)
        if run:
            check.copy(output / "api_call/results" / relative, oid, "canonical_api_files", git_blob=True)
            rel = relative[len(run) + 1:]
            if rel.split("/")[0] in CORE_FOLDERS or rel in IDENTITY_FILES:
                check.copy(output / "analysis/results" / relative, oid, "analysis_input_files", git_blob=True)
        elif relative.startswith("api_smoke_reproduct/"):
            check.copy(output / "api_call/results" / relative, oid, "canonical_smoke_files", git_blob=True)
        elif relative.startswith("mismatch_detection_jev/") and relative.split("/")[1] in {"judgments", "summaries"}:
            check.copy(output / "analysis/results" / relative, oid, "canonical_label_files", git_blob=True)
        elif relative in {f"{REFERENCE_DIR}/{name}.json" for name in ("cross_model_mainline_data", "score_baseline_data")}:
            check.copy(output / "analysis/results" / relative, oid, "historical_reference_files", git_blob=True)

    stats = {}
    for run in RUNS:
        stats[run] = verify_records(check, output / "api_call/results" / run, run,
                                    initial=240 if run == RUNS[0] else 0)
    check.equal(sum(v["terminal"] for v in stats.values()), 1680, "all terminal records")
    check.equal(sum(v["requests"] for v in stats.values()), 1680, "paper request count")
    analysis = output / "analysis"
    comparison = analysis / "results" / REFERENCE_DIR
    old = check.document(archive / REFERENCE_DIR / "cross_model_mainline_data.json")
    new = check.document(comparison / "cross_model_mainline_data_reproduct.json")
    expected_groups = {"DeepSeek/OFF", "DeepSeek/ON", "Qwen/OFF", "Qwen/ON"}
    check.equal(set(old.get("statistics", {})), expected_groups, "historical headline groups")
    check.equal(set(new.get("statistics", {})), expected_groups, "recomputed headline groups")
    check.numeric(old.get("statistics", {}), new.get("statistics", {}), "headline_statistics")
    old = check.document(archive / REFERENCE_DIR / "score_baseline_data.json")
    new = check.document(comparison / "score_baseline_data_reproduct.json")
    for config in expected_groups:
        old_row = old.get("configurations", {}).get(config, {})
        new_row = new.get("configurations", {}).get(config, {})
        for metric in ("comparisons", "score_raw_gain", "score_s3_gain"):
            if check.require(metric in old_row and metric in new_row, f"{config} missing score metric {metric}"):
                check.numeric(old_row[metric], new_row[metric], f"score_baseline.{config}.{metric}")

    for relative, branches in SECONDARY_ANALYSES:
        original = check.document(archive / relative)
        path = analysis / "results" / relative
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
                check.numeric(before, after, relative + ":" + "/".join(branch))
    for original, current in TABLE_MIGRATION.items():
        old_table = archive / "reproduction/tables" / f"{original}_reproduct.csv"
        new_table = analysis / "tables" / f"{current}_reproduct.csv"
        try:
            with old_table.open(encoding="utf-8-sig", newline="") as old_file, \
                    new_table.open(encoding="utf-8-sig", newline="") as new_file:
                old_rows, new_rows = list(csv.reader(old_file)), list(csv.reader(new_file))
            check.require(old_rows == new_rows, f"{original} -> {current}: archived table cells differ")
            check.counts["matching_archived_tables"] += int(old_rows == new_rows)
        except (OSError, csv.Error) as exc:
            check.require(False, f"{original} -> {current}: cannot read table: {exc}")

    for number in range(1, 8):
        for extension in (("pdf", "png") if number == 1 else ("pdf", "png", "svg")):
            path = output / "plot/figures" / f"figure{number}.{extension}"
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
    for stem in TABLES:
        for ext in ("csv", "tex"):
            check.artifact(analysis / "tables" / f"{stem}_reproduct.{ext}")
    verify_label_recount(check, output)
    state = check.document(output / "RUN_STATUS.json")
    check.equal(state.get("status"), "passed", "run status")
    check.require(state.get("full_workflow_complete") is True, "workflow not marked complete")
    check.equal(set(state.get("completed_stages", [])), {"api_call", "analysis", "plot"},
                "workflow completed stages")
    check.equal(state.get("source_kind"), "historical_archive", "run provenance")
    migration = check.document(output / "MIGRATION_MANIFEST.json")
    check.equal(migration.get("source_kind"), "historical_archive", "migration provenance")
    check.equal(migration.get("source_commit"), commit, "migration commit")
    for filename in ("README.md", "REPRODUCTION_REPORT.md"):
        path = output / filename
        if check.artifact(path):
            text = path.read_text(encoding="utf-8").lower()
            check.require(any(s in text for s in ("historical", "archive", "历史", "归档")),
                          f"{filename}: missing clear historical provenance")
    return {"status": "passed" if not check.error_count else "failed", "source_commit": commit,
            "source_git_files": len(source_files), "source_working_files": len(working_files),
            "checked": dict(check.counts), "runs": stats, "total_terminal": sum(v["terminal"] for v in stats.values()),
            "error_count": check.error_count, "errors": check.errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "output")
    parser.add_argument("--source-ref", default="82321293")
    parser.add_argument("--source-dir", type=Path, default=ROOT / "results")
    args = parser.parse_args()
    try:
        result = validate(args.output.resolve(), args.source_ref, args.source_dir.resolve())
    except (OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError) as exc:
        result = {"status": "failed", "error_count": 1, "errors": [f"{type(exc).__name__}: {exc}"]}
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
