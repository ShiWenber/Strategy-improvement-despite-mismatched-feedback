"""Migrate historical paper data into a staged reproduction layout, offline.

Usage: python -m tools.migrate_archive --output output

The canonical experiment is the complete three-condition historical snapshot.
The working results directory is archived separately (it may be a projection).
No fresh API workflow is executed and no source file is changed.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import time

from tools.check_archive_migration import validate
from tools.reproduce import ROOT, RUNS, commands, collect_figures

SOURCE_KIND = "historical_archive"
DEFAULT_REF = "82321293"
ANALYSIS_GROUPS = (
    "feedback_specificity_v2", "feedback_specificity_thinking_384k_20260923", "qwen3_8",
    "figure4_opponent_profiles_20260926", "model_comparison_20260928",
    "reciprocity_population_visuals_20260924", "mismatch_detection_jev",
)
API_GROUPS = ANALYSIS_GROUPS[:3] + ("api_smoke_reproduct",)
FIGURE_SOURCES = ("figure1", "fig2", "fig3", "figS2", "figS1", "figS3", "figS6")


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def files(path):
    return sum(p.is_file() for p in path.rglob("*"))


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def extract_results(commit, destination):
    """Stream the exact Git tree to disk without a checkout or index changes."""
    destination.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(["git", "archive", "--format=tar", commit, "results"], cwd=ROOT,
                               stdout=subprocess.PIPE)
    try:
        with process.stdout, tarfile.open(fileobj=process.stdout, mode="r|") as archive:
            archive.extractall(destination, filter="data")
        if process.wait():
            raise RuntimeError("Historical git archive extraction failed")
    except BaseException:
        if process.poll() is None:
            process.terminate()
            process.wait()
        raise


def ignore_recomputed(directory, names):
    """Omit previously generated derivations; originals remain in the archive."""
    return [name for name in names if "_reproduct." in name and (Path(directory) / name).is_file()]


class Migration:
    def __init__(self, output, source_dir, source_ref):
        self.output = output.resolve()
        self.source_dir = source_dir.resolve()
        self.commit = git("rev-parse", "--verify", f"{source_ref}^{{commit}}").decode().strip()
        if not self.source_dir.is_dir():
            raise FileNotFoundError(self.source_dir)
        if (self.output == self.source_dir or self.output in self.source_dir.parents
                or self.source_dir in self.output.parents or self.output == ROOT
                or self.output == ROOT / "reproduction" or ROOT / "reproduction" in self.output.parents):
            raise ValueError("Choose a separate migration output directory")
        self.manifest_path = self.output / "MIGRATION_MANIFEST.json"
        self.state_path = self.output / "RUN_STATUS.json"
        if self.output.exists() and any(self.output.iterdir()):
            if not self.manifest_path.is_file():
                raise ValueError("Refusing to use a nonempty directory not owned by this migration")
            old = read(self.manifest_path)
            if (old.get("source_kind") != SOURCE_KIND or old.get("source_commit") != self.commit
                    or old.get("working_source") != str(self.source_dir)):
                raise ValueError("Existing migration has different source identity")
        self.output.mkdir(parents=True, exist_ok=True)
        self.archive = self.output / "archive/results"
        self.working_archive = self.output / "archive/working-results"
        self.api = self.output / "api_call"
        self.analysis = self.output / "analysis"
        self.plot = self.output / "plot"
        for folder in (self.api, self.analysis, self.plot):
            (folder / "logs").mkdir(parents=True, exist_ok=True)
        self.manifest = {"source_kind": SOURCE_KIND, "source_commit": self.commit,
                         "working_source": str(self.source_dir), "status": "running",
                         "started_at": now(), "api_calls_this_migration": 0,
                         "archive_paths": {"git_snapshot": "archive/results", "working_results": "archive/working-results"},
                         "notes": ["Git snapshot is the complete three-condition paper experiment.",
                                   "Working results are preserved verbatim as a separate snapshot.",
                                   "Historical request identities, timestamps and original bytes are unchanged.",
                                   "Absent historical stream/progress files are not fabricated."]}
        write(self.manifest_path, self.manifest)
        self.state = {"source_kind": SOURCE_KIND, "source_commit": self.commit, "status": "running",
                      "created_at": now(), "process_id": os.getpid(), "planned_model_responses": 1680,
                      "completed_stages": [], "steps": {}, "execution": {"offline": True, "new_api_calls": 0},
                      "full_workflow_complete": False, "current_stage": "api_call"}
        self.save_state()

    def save_state(self):
        self.state["updated_at"] = now()
        write(self.state_path, self.state)

    def import_data(self):
        start = now()
        print("[start] archive historical data", flush=True)
        extract_results(self.commit, self.output / "archive")
        shutil.copytree(self.source_dir, self.working_archive, dirs_exist_ok=True)
        self.manifest.update(git_files=files(self.archive), working_files=files(self.working_archive))
        for group in API_GROUPS:
            source = self.archive / group
            if source.is_dir():
                shutil.copytree(source, self.api / "results" / group, dirs_exist_ok=True)
        for group in ANALYSIS_GROUPS:
            source = self.archive / group
            if source.is_dir():
                shutil.copytree(source, self.analysis / "results" / group, dirs_exist_ok=True,
                                ignore=ignore_recomputed)
        # Preserve historical render intermediates and the previous export tree in
        # addition to the exact archive; current figures are rendered separately.
        for group in ("figure_rendering", "reproduction"):
            if (self.archive / group).is_dir():
                shutil.copytree(self.archive / group, self.plot / "historical" / group, dirs_exist_ok=True)
        models = {}
        self.request_counts = {}
        for run in RUNS:
            folder = self.api / "results" / run
            manifest = read(folder / "manifest.json")
            model = manifest.get("api", {}).get("model") or manifest.get("model")
            provider = "qwen" if "qwen" in run else "deepseek"
            if provider in models and models[provider] != model:
                raise ValueError("Historical OFF/ON model identifiers disagree")
            models[provider] = model
            statuses = Counter(read(path)["status"] for kind in ("requests_initial", "requests_candidates")
                               for path in (folder / kind).glob("*.json"))
            self.request_counts[run] = dict(statuses)
        self.manifest["historical_request_statuses"] = self.request_counts
        write(self.manifest_path, self.manifest)
        log = self.api / "logs/archive_import.log"
        log.write_text(f"Historical archive import; NO API calls.\nSource commit: {self.commit}\n"
                       f"Git records/files: {self.manifest['git_files']}\n"
                       f"Working-results files: {self.manifest['working_files']}\n"
                       + json.dumps(self.request_counts, indent=2) + "\n", encoding="utf-8")
        self.state["models"] = models
        self.state["steps"]["archive_import"] = {"status": "passed", "exit_code": 0, "started_at": start,
                                                   "finished_at": now(), "log": str(log.relative_to(self.output)),
                                                   "operation": "copy_existing_records_only"}
        self.state["completed_stages"].append("api_call")
        self.save_state()
        print(f"[passed] archive historical data ({self.manifest['git_files']} Git files, "
              f"{self.manifest['working_files']} working files)", flush=True)

    def run_commands(self, stage, plan):
        self.state["current_stage"] = stage
        self.save_state()
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", MPLBACKEND="Agg")
        for name, command in plan:
            log = self.output / stage / "logs" / (name + ".log")
            entry = {"started_at": now(), "status": "running", "command": command,
                     "log": str(log.relative_to(self.output)), "operation": "offline"}
            self.state["steps"][name] = entry
            self.save_state()
            print(f"[start] {name}", flush=True)
            with log.open("w", encoding="utf-8") as stream:
                result = subprocess.run(command, cwd=ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT)
            entry.update(status="passed" if result.returncode == 0 else "failed", exit_code=result.returncode,
                         finished_at=now())
            self.save_state()
            if result.returncode:
                raise RuntimeError(f"{name} failed; inspect {log}")
            print(f"[passed] {name}", flush=True)

    def derive(self):
        self.run_commands("analysis", commands(self.analysis, self.analysis, "analysis"))
        self.state["completed_stages"].append("analysis")
        self.save_state()
        self.run_commands("plot", commands(self.analysis, self.plot, "figures"))
        collect_figures(self.plot)
        figures = []
        for number, source in enumerate(FIGURE_SOURCES, 1):
            stem = f"figure{number}"
            exports = []
            for extension in (("png", "pdf") if number == 1 else ("png", "pdf", "svg")):
                path = self.plot / "figures" / f"{stem}.{extension}"
                if not path.is_file() or not path.stat().st_size:
                    raise FileNotFoundError(path)
                exports.append({"path": str(path.relative_to(self.plot))})
            figures.append({"figure": stem, "source_stem": source, "static_method_schematic": number == 1,
                            "files": exports})
        write(self.plot / "FIGURES_MANIFEST.json", {"status": "passed", "data_origin": SOURCE_KIND,
              "new_data_only": False, "source_commit": self.commit, "models": self.state["models"],
              "created_at": now(), "figures": figures,
              "note": "Figures 2–7 recomputed from migrated historical records; Figure 1 is the original schematic."})
        self.state["completed_stages"].append("plot")
        self.state.update(status="passed", full_workflow_complete=True, completed_steps="all", finished_at=now())
        self.save_state()

    def document(self):
        (self.output / "README.md").write_text(f"""# Historical paper dataset migration

This is the old paper dataset in the same `api_call/`, `analysis/`, `plot/`
layout as the fresh `reproduction/` workspace. It is **not a fresh API run**.
Source: historical Git commit `{self.commit}` and a separate verbatim copy of
the working `results/` directory. No API calls or new simulated games were made.

- `archive/results/`: all original historical Git files (complete snapshot).
- `archive/working-results/`: all original working results files, including the
  later scoped paper projection; kept separate to avoid overwriting identities.
- `api_call/results/`: original API requests and associated paper records; the
  separate `api_smoke_reproduct` folder is not included in the 1680 paper responses.
- `analysis/results/`: immutable historical analysis inputs and original reference
  summaries plus newly computed `_reproduct` summaries, not new experimental data.
- `analysis/tables/` and `analysis/cached_labels.json`: paper tables and offline
  recount of the original visible-reasoning labels.
- `plot/figures/`: figures 1–7; `plot/historical/` preserves old render artifacts.
- `RUN_STATUS.json`, `MIGRATION_MANIFEST.json`, `MIGRATION_ACCEPTANCE.json`:
  execution and independent acceptance evidence.

Run the read-only acceptance test again from the repository root:

```sh
.venv/bin/python -m tools.check_archive_migration --output {self.output.relative_to(ROOT) if self.output.is_relative_to(ROOT) else self.output} --source-ref {self.commit}
```

Original manifests, API model names, timestamps, policy IDs, responses,
selection decisions and holdout records are preserved byte-for-byte.
Unrecorded historical streams/progress are not synthesized.
""", encoding="utf-8")
        summary = read(self.analysis / "results/model_comparison_20260928/cross_model_mainline_data_reproduct.json")
        labels = read(self.analysis / "cached_labels.json")
        lines = ["# 历史论文数据迁移与离线复现报告", "", f"源 Git 提交：`{self.commit}`。", "",
                 "**本次为历史归档数据迁移及离线统计复现，不是新 API 实验。**", "",
                 f"完整 Git 快照文件数：{self.manifest['git_files']:,}；工作目录旧数据文件数：{self.manifest['working_files']:,}。",
                 "原始请求、策略、选择及 H 评估记录均保留原始文件内容；未调用 API，未重新模拟对局。", "",
                 "## 历史实验记录", "", "| 实验组 | 有效响应 | 无效响应 | 合计 |", "|---|---:|---:|---:|"]
        for label, run in zip(("DeepSeek OFF", "DeepSeek ON", "Qwen OFF", "Qwen ON"), RUNS):
            counts = self.request_counts[run]
            lines.append(f"| {label} | {counts.get('valid', 0)} | {counts.get('invalid', 0)} | {sum(counts.values())} |")
        lines.extend(["", "## 原论文核心统计（由历史记录重新计算）", "",
                      "| 实验组 | Raw Mismatched | S3 Mismatched | Raw Accurate−Mismatched (p) |",
                      "|---|---:|---:|---:|"])
        for label, row in summary["statistics"].items():
            def fmt(key):
                metric = row[key]
                return f"{metric['mean']:.5f} [{metric['ci95'][0]:.5f}, {metric['ci95'][1]:.5f}]"
            p = row["raw_accurate_minus_mismatched"]["sign_swap_p"]
            lines.append(f"| {label} | {fmt('raw_mismatched')} | {fmt('s3_mismatched')} | "
                         f"{fmt('raw_accurate_minus_mismatched')} (p={p:.5f}) |")
        lines.extend(["", "## 交付清单", "", "- 论文 Figure 1–7：`plot/figures/`，Figure 1 为原始静态示意图。",
                      "- Table I–V 及补充表格：`analysis/tables/`。",
                      f"- 历史可见推理标注离线重新计数：{labels.get('files_judged', 0)} 条，见 `analysis/cached_labels.json`。",
                      "- 原始数据快照：`archive/results/`、`archive/working-results/`。",
                      "- 独立验收：`MIGRATION_ACCEPTANCE.json`（校验原始文件哈希、任务身份、核心统计及产物）。",
                      "", "本报告不会将原论文的旧模型 API 标识或历史响应改写成当前版本的新调用。", ""])
        (self.output / "REPRODUCTION_REPORT.md").write_text("\n".join(lines), encoding="utf-8")

    def execute(self):
        started = time.monotonic()
        try:
            self.import_data()
            self.derive()
            self.document()
            print("[start] independent archive acceptance", flush=True)
            acceptance = validate(self.output, self.commit, self.source_dir)
            write(self.output / "MIGRATION_ACCEPTANCE.json", acceptance)
            if acceptance["status"] != "passed":
                raise RuntimeError(f"Archive acceptance failed ({acceptance['error_count']} errors); inspect MIGRATION_ACCEPTANCE.json")
            self.manifest.update(status="passed", finished_at=now(), elapsed_seconds=time.monotonic() - started)
            write(self.manifest_path, self.manifest)
            print("[passed] independent archive acceptance", flush=True)
            print(f"Migration report: {self.output / 'REPRODUCTION_REPORT.md'}", flush=True)
        except BaseException as exc:
            self.state.update(status="failed", full_workflow_complete=False, error=str(exc), failed_at=now())
            self.save_state()
            self.manifest.update(status="failed", error=str(exc), failed_at=now())
            write(self.manifest_path, self.manifest)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "output")
    parser.add_argument("--source-dir", type=Path, default=ROOT / "results")
    parser.add_argument("--source-ref", default=DEFAULT_REF)
    args = parser.parse_args()
    Migration(args.output, args.source_dir, args.source_ref).execute()


if __name__ == "__main__":
    main()
