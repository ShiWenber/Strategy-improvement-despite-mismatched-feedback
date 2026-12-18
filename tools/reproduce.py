"""Recompute staged analyses and export figures without model requests."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

from experiments.direct_reciprocity.judge_mismatch_detection_summary import appendix_jobs
from experiments.direct_reciprocity.records import read_json as read, write_json
from experiments.direct_reciprocity.workspace import (
    COMPARISON, DISTANCE, LABELS, OFF, ON, OPPONENTS, PAPER,
    POPULATION, QWEN, RECORDS, ROOT, RUNS,
)

PREFIX = "experiments.direct_reciprocity."
FIGURES = (
    ("figure1", "figure1", "Paper Figure 1: fixed method schematic"),
    ("fig2", "figure2", "Paper Figure 2: four configurations, candidate and selected gains"),
    ("fig3", "figure3", "Paper Figure 3: opponent payoffs and behavior probes"),
    ("figS2", "figure4", "Paper Figure 4: candidate distributions and S3 selections"),
    ("figS1", "figure5", "Paper Figure 5: S1/S2/S3 selection comparisons"),
    ("figS3", "figure6", "Paper Figure 6: fixed-pool policies and selection decomposition"),
    ("figS6", "figure7", "Paper Figure 7: parent-donor mismatch distances"),
)


def commands(workspace, steps, *, include_labels=True, plot=None):
    records = workspace / RECORDS
    off, on, qwen = records / OFF, records / ON, records / QWEN
    plot = plot or workspace / "plot"
    population = workspace / POPULATION
    comparison = workspace / COMPARISON
    opponents = workspace / OPPONENTS / "ANALYSIS_reproduct.json"
    behavior = population / "behavior/ANALYSIS_reproduct.json"
    distance = workspace / DISTANCE
    figures = plot / "figures"
    plan = []

    def add(name, module, *args):
        plan.append((name, [sys.executable, "-m", PREFIX + module, *map(str, args)]))

    if steps in ("all", "analysis"):
        add("01_deepseek_off", "specificity_analysis", off)
        add("02_deepseek_on", "thinking_control_analysis", on, "--source", off)
        add("03_qwen", "qwen_analysis", "--root", qwen)
        add("04_policies", "role_analysis", off)
        add("05_population", "analyze_population", "--workspace", workspace)
        add("06_opponents", "figures.analyze_opponent_profiles", "--workspace", workspace)
        add("07_behavior", "figures.plot_behavior_evidence",
            "--off-root", off, "--on-root", on, "--output", behavior)
        add("08_distance", "mismatch_distance", "--workspace", workspace)
        add("09_cross_model", "cross_model_summary", "--workspace", workspace, "--csv-dir", comparison)
        if include_labels:
            add("10_cached_labels", "judge_mismatch_detection_summary", "report",
                "--workspace", workspace, "--threshold", "0.40", "--confidence", "0.60")
        add("11_tables", "export_paper_tables", "--workspace", workspace)

    if steps in ("all", "plot"):
        add("12_main_figures", "figures.plot_results_three_figures",
            "--output-dir", figures,
            "--cross-model", comparison / "cross_model_mainline_data_reproduct.json",
            "--deepseek-off", off / "ANALYSIS_reproduct.json", "--deepseek-on", on / "ANALYSIS_reproduct.json",
            "--qwen-off-manifest", qwen / "off/manifest.json", "--qwen-off-analysis", qwen / "off/ANALYSIS_reproduct.json",
            "--qwen-on-manifest", qwen / "on/manifest.json", "--qwen-on-analysis", qwen / "on/ANALYSIS_reproduct.json",
            "--opponent-profiles", opponents, "--behavior-analysis", behavior)
        add("13_candidate_distribution", "figures.build_interface_figures",
            "--input", population / "population_summary_reproduct.json",
            "--display-output", plot / "generation_display.json", "--output-dir", figures)
        add("14_selection", "figures.plot_camera_ready", "--figures", "3", "5",
            "--output-dir", figures, "--off-analysis", off / "ANALYSIS_reproduct.json",
            "--off-role-analysis", off / "role_analysis/ANALYSIS_reproduct.json", "--on-analysis", on / "ANALYSIS_reproduct.json")
        add("15_distance_figure", "figures.plot_mismatch_distance", "--inputs",
            distance / "mismatch_distance_thinking_off_reproduct.json",
            distance / "mismatch_distance_thinking_on_reproduct.json", "--output-dir", figures)
    return plan


def paper_input_paths(workspace):
    """Recorded inputs for the figures, tables and Appendix E.2."""
    paths = {ROOT / f"assets/paper/figure1.{extension}" for extension in ("pdf", "png")}
    for run in RUNS:
        root = workspace / RECORDS / run
        manifest = read(root / "manifest.json")
        if set(manifest["arms"]) != {"score", "accurate", "mismatched"}:
            raise ValueError(f"Latest-paper reproduction requires all three conditions: {root}")
        if manifest['seeds'] != list(range(200, 220)) or len(manifest['jobs']) != 360:
            raise ValueError(f"Latest-paper reproduction requires the complete 20-population design: {root}")
        paths.update(root / name for name in ("manifest.json", "SELECTIONS_SEALED.json"))
        contexts = {job["context"] for job in manifest["jobs"]}
        paths.update(root / "holdout" / (identity + ".json")
                     for identity in contexts | {job["id"] for job in manifest["jobs"]})
        score_ids = {job["id"] for job in manifest["jobs"] if job["arm"] == "score"}
        if run == RUNS[0]:
            score_ids = contexts | {job["id"] for job in manifest["jobs"]}
        paths.update(root / "selection_scores" / (identity + ".json") for identity in score_ids)
        if run == ON:
            paths.update(workspace / LABELS / folder / f"{job.job_id}.json"
                         for job in appendix_jobs(manifest) for folder in ("summaries", "judgments"))
        if run in RUNS[:2]:
            paths.update(root / "contexts" / (identity + ".json") for identity in contexts)
            paths.update(root / "populations" / f"s{seed}.json" for seed in manifest["seeds"])
            paths.update(root / "candidates" / (job["id"] + ".json") for job in manifest["jobs"]
                         if job["arm"] in ("accurate", "mismatched"))
    return paths


def paper_reference_paths(workspace):
    """Paper graphics, archived summaries and the frozen distance regression baseline."""
    paths = {ROOT / f"assets/paper/figure{number}.{extension}"
             for number in range(1, 8) for extension in ("pdf", "png", "svg")
             if number != 1 or extension != "svg"}
    names = [RECORDS / run / "ANALYSIS.json" for run in RUNS]
    names += [
        LABELS / "summary.json",
        RECORDS / OFF / "role_analysis/ANALYSIS.json",
        OPPONENTS / "ANALYSIS.json",
        POPULATION / "behavior/ANALYSIS.json",
        COMPARISON / "cross_model_mainline_data.json",
        COMPARISON / "score_baseline_data.json",
        RECORDS / QWEN / "ANALYSIS.json",
    ]
    names += [Path(f"analysis/reference/mismatch_distance_thinking_{mode}.json")
              for mode in ("off", "on")]
    return paths | {workspace / name for name in names}


def paper_files(workspace):
    """Portable release names map only to the explicitly selected records and assets."""
    paths = paper_input_paths(workspace) | paper_reference_paths(workspace)
    return {path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT / "assets")
            else "output/" + path.relative_to(workspace).as_posix(): path for path in paths}


def preflight(workspace):
    files = paper_files(workspace)
    manifest = read(workspace / "INPUT_MANIFEST.json")
    if set(files) != set(manifest["sha256"]):
        if f"output/{LABELS.as_posix()}/summary.json" not in manifest["sha256"]:
            raise ValueError("Paper bundle lacks Appendix E.2. Install the updated output/ and its manifest.")
        raise ValueError("The paper file list differs from INPUT_MANIFEST.json")
    for name, path in sorted(files.items()):
        if not path.is_file() or path.is_symlink():
            raise FileNotFoundError(path)
        if hashlib.sha256(path.read_bytes()).hexdigest() != manifest["sha256"][name]:
            raise ValueError(f"Paper file checksum mismatch: {path}")
    return manifest


def collect_figures(workspace, *, plot=None):
    directory = (plot or workspace / "plot") / "figures"
    exports = []
    for source, stem, description in FIGURES:
        static = stem == "figure1"
        folder = ROOT / "assets/paper" if static else directory
        files = []
        for ext in (("png", "pdf") if static else ("png", "pdf", "svg")):
            path = directory / f"{stem}.{ext}"
            shutil.copy2(folder / f"{source}.{ext}", path)
            if not path.stat().st_size:
                raise ValueError(f"Empty figure: {path}")
            files.append({"path": f"figures/{path.name}"})
        exports.append({"figure": stem, "source_stem": source, "description": description,
                        "static_method_schematic": static, "files": files})
    return exports


def normalize_generated_outputs(workspace):
    # Use one newline convention for generated text exports on every platform.
    roots = [workspace / RECORDS, workspace / DISTANCE, workspace / "analysis/tables"]
    for root in roots:
        for path in root.rglob('*_reproduct.*'):
            if path.is_file() and path.suffix in ('.json', '.csv', '.tex'):
                content = path.read_bytes()
                normalized = content.replace(b'\r\n', b'\n')
                if normalized != content:
                    path.write_bytes(normalized)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--work", type=Path,
                        help="Input workspace or its analysis/ directory (default: output/).")
    parser.add_argument("--output", type=Path,
                        help="With --work, write plots here (default: WORKSPACE/plot). "
                             "Without --work, select the entire workspace.")
    parser.add_argument("--steps", choices=("all", "analysis", "plot", "audit"), default="all")
    parser.add_argument("--dry-run", action="store_true", help="Print commands without writing outputs.")
    args = parser.parse_args()
    # The single --output form selects a workspace. With --work the two
    # options are independent, and --output is the exact plot directory.
    workspace = (args.work or args.output or PAPER).resolve()
    if args.work and workspace.name == "analysis":
        workspace = workspace.parent
    plot = args.output.resolve() if args.work and args.output else workspace / "plot"
    if args.steps == "audit":
        preflight(workspace)
        print("Paper records and references verified.")
        return
    state_path = workspace / "RUN_STATUS.json"
    if state_path.is_file():
        state = read(state_path)
        source = state.get("source_kind", "fresh")
    else:
        state = {}
        source = "historical_archive" if (workspace / "INPUT_MANIFEST.json").is_file() else "staged"
    fresh = source == "fresh"
    include_labels = not fresh or (workspace / LABELS / "judgments").is_dir()
    stages = ("analysis", "plot") if args.steps == "all" else (args.steps,)
    plan = [(stage, name, command) for stage in stages
            for name, command in commands(workspace, stage, plot=plot, include_labels=include_labels)]
    if args.dry_run:
        for _, name, command in plan:
            print(name + ": " + subprocess.list2cmdline(command))
        return
    if not (workspace / RECORDS).is_dir():
        parser.error(f"Missing staged data at {workspace / RECORDS}. Check --work or stage the analysis inputs first.")
    report = {"status": "running", "requested_steps": args.steps,
              "steps": [], "live_api_calls": 0, "source_kind": source,
              "analysis_dir": str(workspace / "analysis"), "plot_dir": str(plot)}
    environment = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", MPLBACKEND="Agg")
    # A separate export must not replace the source workspace's run report.
    separate_export = "plot" in stages and (args.steps == "plot" or plot != workspace / "plot")
    report_dir = plot if separate_export else workspace
    report_path = report_dir / "RUN_REPORT.json"
    write_json(report_path, report)
    try:
        for index, (stage, name, command) in enumerate(plan, 1):
            print(f"[{index}/{len(plan)}] {name}", flush=True)
            log = (plot if stage == "plot" else workspace / stage) / "logs" / f"{name}.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("w", encoding="utf-8") as handle:
                process = subprocess.run(command, cwd=ROOT, env=environment, stdout=handle, stderr=subprocess.STDOUT)
            report["steps"].append({"name": name, "command": command, "exit_code": process.returncode})
            if process.returncode:
                raise RuntimeError(f"{name} failed; see {log}")
        if "analysis" in stages:
            normalize_generated_outputs(workspace)
        if "plot" in stages:
            write_json(plot / "FIGURES_MANIFEST.json", {
                "status": "passed", "data_origin": source, "new_data_only": fresh,
                "analysis_dir": str(workspace / "analysis"), "models": state.get("models", {}),
                "figures": collect_figures(workspace, plot=plot),
            })
        report["status"] = "passed"
    except BaseException as exc:
        report.update(status="failed", error=str(exc))
        raise
    finally:
        write_json(report_path, report)
    print(f"Complete: {plot / 'figures' if 'plot' in stages else workspace / 'analysis'}", flush=True)


if __name__ == "__main__":
    main()
