"""Write a Chinese report from the fresh reproduction workspace, without API calls."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import time
from urllib.parse import quote

from tools.reproduction_status import CONFIGURATIONS, ROOT, pid_alive


STATUS = {
    "passed": "通过", "running": "进行中", "failed": "失败", "interrupted": "中断",
    "valid": "有效", "invalid": "无效", "requested": "已派发、待确认", "received": "已返回、待验证",
    "api_error": "API 错误", "unknown": "未知", "complete": "完成", "skipped": "跳过",
}
FIGURES = (
    ("原论文方法流程示意图", "固定示意图，不依赖 API 结果"),
    ("四组配置 Raw/S3 收益与配对差异", "新实验的候选收益、选择结果及配对汇总"),
    ("对手类别收益及独立行为探针", "DeepSeek OFF/ON 的独立 H 收益与行为数据"),
    ("候选分布及 S3 选择结果", "新实验的群体候选分布和封存选择"),
    ("S1/S2/S3 选择比较", "DeepSeek OFF/ON 的封存选择数据"),
    ("固定候选池策略与选择分解", "固定候选池的 N/G/U/B 收益与配对分解"),
    ("父策略与不匹配报告供体的距离", "新群体及报告分配的行为特征距离"),
)
USAGE_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens")
UNKNOWN = "—"


def atom(value, default=UNKNOWN):
    """Render identifiers only, never arbitrary server errors or response text."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:/+-]{1,128}", value):
        return default
    return value


def count(value):
    return value if type(value) is int and value >= 0 else None


def status(value):
    return STATUS.get(value, atom(value)) if isinstance(value, str) else UNKNOWN


def path_inside(root, path):
    """Only use paths within this workspace; never follow a link to a different file."""
    try:
        resolved = path.resolve()
        return resolved.is_relative_to(root) and resolved == path.absolute()
    except (OSError, RuntimeError):
        return False


def read(root, path, warnings):
    if not path_inside(root, path) or not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(payload, dict):
            raise TypeError("JSON object required")
        return payload
    except (OSError, ValueError, TypeError) as exc:
        warnings.append((path.relative_to(root).as_posix(), type(exc).__name__))
        return {}


def link(root, path, label=None):
    if not path_inside(root, path):
        return UNKNOWN
    relative = path.resolve().relative_to(root).as_posix()
    return f"[{label or relative}]({quote(relative)})"


def useful_file(root, path):
    try:
        return path_inside(root, path) and path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def api_error_label(record):
    parts = [atom(record.get("error_type"), "APIError")]
    code = count(record.get("http_status"))
    if code is not None:
        parts.append(f"HTTP {code}")
    # Only render this known billing code; never render arbitrary provider
    # messages or codes, which could contain credentials or response content.
    error = record.get("provider_error")
    if (code == 400 and isinstance(error, dict) and error.get("type") == "Arrearage"
            and error.get("code") == "Arrearage"):
        parts.append("Arrearage")
    chain = record.get("exception_chain") or []
    if isinstance(chain, list):
        types = [atom(item.get("type"), "") for item in chain if isinstance(item, dict)]
        parts.extend(dict.fromkeys(t for t in types if t and t not in parts))
    return " / ".join(parts)


def request_facts(root, directory, warnings):
    facts = {"statuses": Counter(), "tokens": Counter(), "token_coverage": Counter(),
             "errors": Counter(), "validation_errors": Counter(), "returned_models": Counter()}
    if not path_inside(root, directory):
        return facts
    for path in sorted(directory.glob("*.json")):
        record = read(root, path, warnings)
        if not record:
            continue
        request_status = atom(record.get("status"), "unknown")
        facts["statuses"][request_status] += 1
        model = atom(record.get("returned_model"), "")
        if model:
            facts["returned_models"][model] += 1
        usage = record.get("usage") or {}
        if isinstance(usage, dict):
            details = usage.get("completion_tokens_details") or {}
            values = {key: usage.get(key) for key in USAGE_KEYS}
            if values["reasoning_tokens"] is None and isinstance(details, dict):
                values["reasoning_tokens"] = details.get("reasoning_tokens")
            for key, value in values.items():
                if count(value) is not None:
                    facts["tokens"][key] += value
                    facts["token_coverage"][key] += 1
        if request_status == "api_error":
            facts["errors"][api_error_label(record)] += 1
        elif request_status == "invalid":
            # Only the exception kind (not the exception message or policy code).
            kind = atom(record.get("error_kind"), "")
            msg = record.get("validation_error")
            if not kind and isinstance(msg, str) and ":" in msg:
                kind = atom(msg.split(":", 1)[0], "")
            facts["validation_errors"][kind or "未分类验证失败"] += 1
    return facts


def collect_configuration(root, label, relative, warnings):
    directory = root / "api_call/results" / relative
    manifest = read(root, directory / "manifest.json", warnings)
    api = manifest.get("api") or {}
    initial = request_facts(root, directory / "requests_initial", warnings)
    candidates = request_facts(root, directory / "requests_candidates", warnings)
    combined = {key: initial[key] + candidates[key] for key in initial}
    # Counter addition removes zero-valued keys: token coverage tracks whether a
    # reported zero is genuinely observed, rather than a missing usage field.
    plan = manifest.get("requested_calls", {})
    init_plan = 240 if label == "DeepSeek/OFF" else 0
    init_plan = count(plan.get("initial")) if count(plan.get("initial")) is not None else init_plan
    candidate_plan = count(plan.get("candidates"))
    if candidate_plan is None:
        candidate_plan = len(manifest["jobs"]) if isinstance(manifest.get("jobs"), list) else 360
    execution = read(root, directory / "EXECUTION_STATUS.json", warnings)
    execution_errors = Counter(atom(row.get("type"), "未分类异常")
                               for row in execution.get("errors", []) if isinstance(row, dict))
    history = directory / "attempt_history"
    archived_errors, retry_files = Counter(), 0
    if path_inside(root, history):
        for path in (*history.glob("**/requests_candidates/*.json"), *history.glob("**/requests_initial/*.json")):
            record = read(root, path, warnings)
            if record:
                retry_files += 1
                if record.get("status") == "api_error":
                    archived_errors[api_error_label(record)] += 1
    complete = read(root, directory / "COMPLETE.json", warnings)
    return {"directory": directory, "manifest": manifest, "api": api, "initial": initial,
            "candidates": candidates, "combined": combined, "plan": init_plan + candidate_plan,
            "initial_plan": init_plan, "candidate_plan": candidate_plan, "execution": execution,
            "execution_errors": execution_errors, "retry_files": retry_files, "archived_errors": archived_errors,
            "complete": bool(complete)}


def terminal(stats):
    return stats["valid"] + stats["invalid"]


def readable_counts(values):
    return "；".join(f"{name} × {number:,}" for name, number in sorted(values.items())) or "无已记录项"


def numeric(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return f"{value:.5f}"
    return UNKNOWN


def metric(metric_dict):
    if not isinstance(metric_dict, dict):
        return UNKNOWN
    mean = numeric(metric_dict.get("mean"))
    if mean == UNKNOWN:
        return UNKNOWN
    ci = metric_dict.get("ci95")
    n = count(metric_dict.get("n_seeds"))
    interval = f" [{numeric(ci[0])}, {numeric(ci[1])}]" if isinstance(ci, list) and len(ci) == 2 else ""
    return mean + interval + (f" (n={n})" if n is not None else "")


def report(root: Path) -> str:
    root = root.resolve()
    warnings = []
    state = read(root, root / "RUN_STATUS.json", warnings)
    configs = {label: collect_configuration(root, label, path, warnings)
               for label, path in CONFIGURATIONS.items()}
    totals = sum((cfg["combined"]["statuses"] for cfg in configs.values()), Counter())
    plan = sum(cfg["plan"] for cfg in configs.values())
    completed = terminal(totals)
    completed_stages = state.get("completed_stages", [])
    final_manifest = read(root, root / "plot/FIGURES_MANIFEST.json", warnings)
    partial_manifest = read(root, root / "plot/PARTIAL_FIGURES_MANIFEST.json", warnings)
    figure_files = {n: [root / "plot/figures" / f"figure{n}.{ext}"
                        for ext in (("png", "pdf") if n == 1 else ("png", "pdf", "svg"))]
                    for n in range(1, 8)}
    figures_ready = {n: all(useful_file(root, path) for path in paths) for n, paths in figure_files.items()}
    final_figures = final_manifest.get("status") == "passed" and all(figures_ready.values())
    frozen_plan = count(state.get("planned_model_responses"))
    all_responses = (frozen_plan in (None, plan)
                     and all(terminal(cfg["initial"]["statuses"]) == cfg["initial_plan"]
                             and terminal(cfg["candidates"]["statuses"]) == cfg["candidate_plan"]
                             and terminal(cfg["combined"]["statuses"]) == sum(cfg["combined"]["statuses"].values())
                             for cfg in configs.values()))
    finished = (state.get("status") == "passed" and state.get("full_workflow_complete") is True
                and {"api_call", "analysis", "plot"}.issubset(completed_stages)
                and all_responses and final_figures)
    cross = root / "analysis/results/model_comparison_20260928/cross_model_mainline_data_reproduct.json"
    summary = read(root, cross, warnings) if all_responses and "analysis" in completed_stages else {}
    progress = 100. * completed / plan if plan else 0.
    timestamp = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")
    lines = ["# 新 API 实验复现报告", "", f"报告生成时间：{timestamp}", "",
             "**复现结论：" + ("完整流程已完成。" if finished else "完整流程尚未完成；本报告仅反映当前落盘记录。") + "**", "",
             "本轮复现使用新的 API 响应和模拟对局，不使用历史数值替代结果。"
             "除原论文的静态方法示意图外，图表应由本工作区真实实验数据绘制。"
             "由于两组实际调用同一物理模型，DeepSeek 与 Qwen 是实验配置标签，不代表两个独立模型。", "",
             "## 1. 实验设计与当前状态", "",
             "- 论文设计：20 个群体（种子 200–219），每群 12 个初始化策略，共 240 次初始化响应；"
             "每群选择排名 1、3、6 的父策略。四组配置分别在 Score、Accurate、Mismatched 条件下生成候选（每条件每父策略 2 次），"
             "共 1,440 次候选响应，完整实验预计 1,680 个终态响应。",
             "- 原协议使用 S1/S2/S3 选择，封存选择后进行独立面板 H 的收益和行为测量。"
             "无效初始化按原协议回退到 ALLD，无效改进候选回退到父策略；"
             "API 错误不计入实验终态，某设置不可测时不得用零收益替代缺失结果。",
             f"- 工作区状态：{status(state.get('status', 'unknown'))}；当前阶段：`{atom(state.get('current_stage'))}`；"
             f"已完成阶段：{'、'.join(atom(x) for x in completed_stages) or '无'}。",
             f"- 最新请求记录 {sum(totals.values()):,} 条，终态响应 {completed:,}/{plan:,}（{progress:.2f}%），"
             f"其中有效 {totals['valid']:,}、无效 {totals['invalid']:,}；尚需确认 {max(0, plan-completed):,} 个终态响应。",
             f"- 已就绪论文章节图文件：{sum(figures_ready.values())}/7；"
             + ("最终图清单已通过。" if final_figures else "最终图清单尚未通过或文件不齐全。"), ""]
    alive = pid_alive(state.get("process_id"))
    if state.get("status") == "running" and alive is False:
        lines.extend(["> 状态文件显示运行中，报告进程无法确认该 PID 存活（也可能存在运行环境或 PID 命名空间隔离）；"
                      "请结合最新请求、阶段日志与状态文件判断，不能视为已完成。", ""])
    audit_path = root / "API_AUDIT.json"
    audit = read(root, audit_path, warnings)
    if audit.get("status") == "passed" and count(audit.get("new_responses")) == completed:
        lines.extend([f"- 独立 API/留出记录审计通过：{completed:,} 条响应、四组封存选择及独立 H 记录均通过原有校验。"
                      f"详见 {link(root, audit_path, 'API_AUDIT.json')}。", ""])

    lines.extend(["## 2. 各组请求及实际 API 参数", "",
                  "| 实验标签 | 实际模型（冻结清单） | 初始化终态/计划 | 候选终态/计划 | 请求记录 | 有效 | 无效 | API 错误 | 其他未终态 |",
                  "|---|---|---:|---:|---:|---:|---:|---:|---:|"])
    for label, cfg in configs.items():
        stats = cfg["combined"]["statuses"]
        model = atom(cfg["api"].get("model") or cfg["manifest"].get("model"))
        if model == UNKNOWN:
            planned_model = atom(state.get("models", {}).get(label.split("/")[0].lower()))
            if planned_model != UNKNOWN:
                model = f"{planned_model}（待冻结）"
        lines.append(f"| {label} | {model} | {terminal(cfg['initial']['statuses'])}/{cfg['initial_plan']} | "
                     f"{terminal(cfg['candidates']['statuses'])}/{cfg['candidate_plan']} | {sum(stats.values())} | "
                     f"{stats['valid']} | {stats['invalid']} | {stats['api_error']} | "
                     f"{sum(stats.values())-terminal(stats)-stats['api_error']} |")
    lines.extend(["", "以上为每个任务的最新保存记录数，不是实际 HTTP 尝试次数；已归档的重试记录不重复计入终态。", "",
                  "| 实验标签 | 初始化有效 | 初始化无效 | 候选有效 | 候选无效 | 候选有效率（已终态） |",
                  "|---|---:|---:|---:|---:|---:|"])
    for label, cfg in configs.items():
        initial, candidates = cfg["initial"]["statuses"], cfg["candidates"]["statuses"]
        ratio = f"{100. * candidates['valid'] / terminal(candidates):.2f}%" if terminal(candidates) else UNKNOWN
        lines.append(f"| {label} | {initial['valid']} | {initial['invalid']} | {candidates['valid']} | {candidates['invalid']} | {ratio} |")
    lines.extend(["",
                  "| 实验标签 | 候选 max_tokens | thinking 传参 | 返回模型（记录数） |",
                  "|---|---:|---|---|"])
    for label, cfg in configs.items():
        api = cfg["api"]
        extra = api.get("extra_body") or {}
        thinking = UNKNOWN
        if isinstance(extra, dict):
            if type(extra.get("enable_thinking")) is bool:
                thinking = f"`enable_thinking={str(extra['enable_thinking']).lower()}`"
            elif isinstance(extra.get("thinking"), dict):
                thinking = f"`thinking.type={atom(extra['thinking'].get('type'))}`"
        budget = count(api.get("max_tokens"))
        lines.append(f"| {label} | {budget if budget is not None else UNKNOWN} | {thinking} | "
                     f"{readable_counts(cfg['combined']['returned_models'])} |")

    lines.extend(["", "### Token 用量", "",
                  "括号内为具有该字段的最新记录数。仅合计实际保存的 usage，未知字段不按零填充，"
                  "未包含归档重试的用量，也不推算实际账单。", "",
                  "| 实验标签 | 输入 token（记录数） | 输出 token（记录数） | 总 token（记录数） | 推理 token（记录数） |",
                  "|---|---:|---:|---:|---:|"])
    keys = USAGE_KEYS
    for label, cfg in [*configs.items(), ("合计", {"combined": {
            key: sum((cfg["combined"][key] for cfg in configs.values()), Counter())
            for key in ("tokens", "token_coverage")}})]:
        facts = cfg["combined"]
        cells = [f"{facts['tokens'][key]:,} ({facts['token_coverage'][key]:,})"
                 if facts["token_coverage"][key] else UNKNOWN for key in keys]
        lines.append(f"| {label} | " + " | ".join(cells) + " |")

    lines.extend(["", "## 3. 运行步骤、异常与恢复", "",
                  "| 步骤 | 最新状态 | 退出码 | 尝试轮次 | 启动异常类型 | 日志 |",
                  "|---|---|---:|---:|---|---|"])
    steps = state.get("steps", {})
    for step_name, step in steps.items():
        log = step.get("log")
        log_path = root / log if isinstance(log, str) else None
        log_link = link(root, log_path, "查看日志") if log_path and useful_file(root, log_path) else UNKNOWN
        code = step.get("exit_code")
        attempt = step.get("attempt")
        lines.append(f"| `{atom(step_name)}` | {status(step.get('status'))} | "
                     f"{code if type(code) is int else UNKNOWN} | "
                     f"{attempt if count(attempt) is not None else UNKNOWN} | {atom(step.get('launch_error'))} | {log_link} |")
    if not steps:
        lines.append("| 尚未记录 | — | — | — | — | — |")
    lines.extend(["", "实际事件按最新请求记录统计。为避免泄露凭据或模型响应内容，异常仅显示类型、HTTP 状态、已知欠费错误码和记录数量；"
                  "完整原始诊断保留在工作区日志和请求记录中。", "",
                  "| 实验标签 | 其他状态/未完成 | API 异常类型 | 无效响应分类 | 历史重试请求文件数 |",
                  "|---|---|---|---|---:|"])
    for label, cfg in configs.items():
        stats = {status(k): v for k, v in cfg["combined"]["statuses"].items() if k not in ("valid", "invalid", "api_error")}
        lines.append(f"| {label} | {readable_counts(stats)} | {readable_counts(cfg['combined']['errors'])} | "
                     f"{readable_counts(cfg['combined']['validation_errors'])} | {cfg['retry_files']} |")
    lines.extend(["", "各配置最近的阶段执行记录：", ""])
    for label, cfg in configs.items():
        execution = cfg["execution"]
        step = atom(execution.get("stage"))
        done, goal = count(execution.get("completed")), count(execution.get("total"))
        lines.append(f"- {label}：`{step}`，完成任务 {done if done is not None else UNKNOWN}/"
                     f"{goal if goal is not None else UNKNOWN}；阶段异常：{readable_counts(cfg['execution_errors'])}；"
                     f"COMPLETE 记录{'已保存' if cfg['complete'] else '尚未保存'}。")
        if cfg["archived_errors"]:
            lines.append(f"  - 归档尝试的 API 异常：{readable_counts(cfg['archived_errors'])}（不计入当前终态）。")
    base = configs.get("DeepSeek/OFF", {}).get("directory")
    if base is not None:
        sealed = read(root, base / "PROMPTS_SEALED.json", warnings)
        effective = count(sealed.get("effective_mismatch_contexts"))
        contexts = count(sealed.get("n_contexts"))
        fallback = Counter()
        for path in sorted((base / "initial").glob("*.json")):
            row = read(root, path, warnings)
            if row:
                fallback[atom(row.get("fallback"), "未回退")] += 1
        if fallback:
            lines.append(f"- 初始化策略的原协议回退情况：{readable_counts(fallback)}。"
                         "无效策略不是 API 缺失；保留 ALLD 回退而不改变验证标准。")
        if effective is not None and contexts is not None:
            lines.append(f"- 封存报告分配中的实际不匹配上下文为 {effective}/{contexts}；"
                         "不同供体策略可能产生相同报告，原有分配规则不做事后调整。")
    for step_name, history in state.get("step_history", {}).items():
        old_failures = sum(row.get("status") in ("failed", "interrupted") for row in history if isinstance(row, dict))
        if old_failures:
            lines.append(f"- `{atom(step_name)}` 历史失败或中断 {old_failures} 次（当前状态以最新步骤为准）。")
    for path in sorted((root / "api_call/logs").glob("EXTERNAL_RECOVERY_*.json")):
        event = read(root, path, warnings)
        interrupted = count(event.get("archived_incomplete_requests"))
        code = event.get("external_exit_code")
        if interrupted == 0 and type(code) is int:
            lines.append(f"- 外部执行会话退出码 {code}（仅中断计算阶段）；"
                         "所有 API 响应已终态保存，无需重复 API 请求，恢复时复用已保存模拟计算结果。"
                         f"详情：{link(root, path, '中断恢复记录')}。")
        elif interrupted is not None and type(code) is int:
            lines.append(f"- 外部执行会话退出码 {code}，确认旧进程已停止后归档了 {interrupted} 个"
                         "无 finish_reason 的中断请求及部分流；已返回或已完成的响应保留。"
                         "恢复时仅重新调度未完成任务，可能增加 API 尝试次数。"
                         f"详情：{link(root, path, '中断恢复记录')}。")
    for path in sorted((root / "api_call/logs").glob("STREAM_RECOVERY_*.json")):
        event = read(root, path, warnings)
        chunks = count(event.get("chunks"))
        if chunks is not None and event.get("finish_reason_present") is False:
            lines.append(f"- {atom(event.get('configuration'))} 的请求 `{atom(event.get('identity'))}` "
                         f"流中途结束（已收到 {chunks} 个事件，未产生 finish_reason）；"
                         "已保留该尝试及进度，重新调度该任务。"
                         f"详情：{link(root, path, '流中断恢复记录')}。")
    if warnings:
        lines.extend(["", "本次读取时发生以下异常（运行中的原子替换可能导致暂时不可读）："])
        for path, error in warnings:
            lines.append(f"- `{path}`：{error}")

    lines.extend(["", "## 4. 论文图件交付清单", "",
                  "| 图号 | 内容 / 数据依据 | 就绪状态 | 文件 |", "|---|---|---|---|"])
    for number, (title, provenance) in enumerate(FIGURES, 1):
        paths = figure_files[number]
        available = [link(root, path, path.suffix.lstrip(".").upper()) for path in paths if useful_file(root, path)]
        state_text = "已就绪（固定示意图）" if number == 1 and figures_ready[number] else (
            "最终图清单通过" if final_figures else "文件已生成，待最终确认" if figures_ready[number] else "尚未完成")
        lines.append(f"| Figure {number} | {title}；{provenance} | {state_text} | " + (" / ".join(available) or UNKNOWN) + " |")
    if final_manifest:
        lines.append(f"\n- 最终图清单：{link(root, root / 'plot/FIGURES_MANIFEST.json')}（{status(final_manifest.get('status'))}）。")
    if partial_manifest:
        lines.append(f"- 中间图清单：{link(root, root / 'plot/PARTIAL_FIGURES_MANIFEST.json')}（{status(partial_manifest.get('status'))}）。")

    lines.extend(["", "## 5. 定量复现结果", ""])
    statistics = summary.get("statistics", {})
    if statistics and all(label in statistics for label in CONFIGURATIONS):
        lines.extend(["下表来自新实验保存的四组分析汇总。数值为每轮收益增量，方括号表示 95% 群体 bootstrap 区间。"
                      "Accurate−Mismatched 为配对对比；n 表示参与该估计的群体数。", "",
                      "| 实验标签 | Raw Mismatched | S3 Mismatched | Raw Accurate−Mismatched | 配对符号置换 p |",
                      "|---|---:|---:|---:|---:|"])
        for label in CONFIGURATIONS:
            row = statistics[label]
            contrast = row.get("raw_accurate_minus_mismatched") or {}
            lines.append(f"| {label} | {metric(row.get('raw_mismatched'))} | {metric(row.get('s3_mismatched'))} | "
                         f"{metric(contrast)} | {numeric(contrast.get('sign_swap_p'))} |")
        s3_intervals = [statistics[label].get("s3_mismatched", {}).get("ci95") for label in CONFIGURATIONS]
        contrasts = [statistics[label].get("raw_accurate_minus_mismatched", {}).get("ci95") for label in CONFIGURATIONS]
        if all(isinstance(ci, list) and len(ci) == 2 and all(isinstance(v, (int, float)) and math.isfinite(v) for v in ci)
               for ci in s3_intervals + contrasts):
            positive = sum(ci[0] > 0 for ci in s3_intervals)
            includes_zero = sum(ci[0] <= 0 <= ci[1] for ci in contrasts)
            lines.extend(["", f"- {positive}/{len(CONFIGURATIONS)} 组的 Mismatched 经 S3 选择后的收益增量区间完全高于 0。",
                          f"- {includes_zero}/{len(CONFIGURATIONS)} 组的 Raw Accurate−Mismatched 对比区间包含 0；"
                          "这不是两种条件等价的证明，仅表示本次区间未排除零差异。"])
        lines.extend(["", f"来源：{link(root, cross)}。论文表格及逐群体统计位于 `analysis/tables/` 和上述分析结果目录。",
                      "两组配置实际使用同一模型，不能将此对比解读为真实 DeepSeek 模型与 Qwen 模型性能差异。"
                      "新模型、随机生成及推理配置变化均可能使数值与论文历史实验不同。"])
    else:
        lines.append("完整新响应及分析阶段尚未具备可引用的四组真实统计汇总；不报告论文历史值、模拟测试值或未经验证的估计。")

    lines.extend(["", "## 6. 复现前发现的问题及对应修改", "",
                  "| 问题 | 修改或处理 |",
                  "|---|---|",
                  "| 仓库根目录 `results/` 已清空，历史归档实验数据不可用，仅依靠原有离线复现脚本无法得到新结果。 | "
                  "在 `reproduction/` 使用新 API 实验重新生成全部请求、策略、选择、H 结果与分析；不恢复或覆盖用户删除的历史结果。 |",
                  "| DeepSeek OFF 的候选改进原走 `specificity.py`，DeepSeek ON 及 Qwen OFF/ON 原走 `paired_control.py`，"
                  "相同科学流程分成多个入口。 | `specificity.py` 独立负责 freeze/initialize；新增统一的 `improve.py`，"
                  "通过 `--provider`、`--mode`、`--source` 等参数控制 prepare/generate/select/holdout。"
                  "`tools/run_fresh_reproduction.py` 使用统一入口；删除被替代的 `paired_control.py`、"
                  "`tools/generate_api.sh`、`tools/plot.sh`，将必要函数整合到 `improve.py`，"
                  "移除 `specificity.py` 的重复候选阶段。保留不同统计目的的分析模块。 |",
                  "| 两个逻辑 provider 使用相同物理 Qwen 模型；若按逻辑 DeepSeek 传原生 DeepSeek thinking 参数，"
                  "OFF/ON 的实验语义和 token 预算可能不匹配实际服务。 | 在 `condition_generation.py`、`run.py` 区分逻辑标签与物理模型家族，"
                  "按物理 Qwen API 使用 `enable_thinking` 和适配的预算，保留逻辑 DeepSeek/Qwen 标签、独立冻结清单及原科学流程。"
                  "当采用 Qwen 物理模型时，原生 DeepSeek ON 的 384,000 token 预算不直接用于 Qwen。"
                  "`.env` 未修改，复现前后文件 SHA-256 校验一致。 |",
                  "| Figure 2 原根据实际模型名生成标签，当两组 API 模型名相等时混淆实验组。 | "
                  "修改 `figures/plot_results_three_figures.py`，保留 DeepSeek/Qwen 两个逻辑配置标签并区分 OFF/ON；不以相同实际模型名合并实验组。 |",
                  "| 新样本收益的刻度精度变化导致 Figure 2(a) 左侧纵轴文字在固定画布上被裁切。 | "
                  "绘图时根据实际渲染的纵轴标签边界自适应左侧留白，保持科学数值、图的物理尺寸及右侧面板不变；"
                  "重新渲染并检查所有图件。 |",
                  "| 本轮 Thinking ON 出现流在 EOF 时缺少 finish_reason，不能确认产生了完整策略。 | "
                  "新增 `--retry-incomplete-stream` 显式恢复选项，只对专门识别的 EOF 不完整流进行有限重试；"
                  "原请求、部分流及进度完整归档，避免把不完整结果当为有效或随意重试其他异常。 |",
                  "| 新实验 runner 原将论文 Figure 2–7 导出为 fig1–6，另输出补充图，并遗漏论文 Figure 1。 | "
                  "修正 `tools/run_fresh_reproduction.py` 的论文图编号和交付路径，统一使用 `plot/figures/figure1.*` 至 `figure7.*`，"
                  "Figure 1 保留原固定方法图，Figure 2–7 使用新数据，最终清单明确图件依据。 |",
                  "| 默认系统 Python 为 3.8，项目要求 3.12 及锁定依赖；默认 uv 缓存目录不可写。 | "
                  "建立当前仓库内 `.venv`，使用 Python 3.12.11 和与项目匹配的固定依赖，验证导入来自当前仓库。"
                  "网络受限环境的 DNS 解析也曾失败；实际 API 状态以本轮请求记录与运行日志为准。 |", "",
                  "## 7. 验证情况及科学解释边界", "",
                  "- 本轮初次重构相关测试 154 项全部通过，删除冗余入口后的生成回归 151 项通过，"
                  "结构检查 22 项通过，流中断恢复相关测试 64 项通过，报告工具 2 项测试通过。另一次扩大范围的测试运行记录为 "
                  "278 passed、1 skipped、7 failed；7 项失败均来自缺失的旧历史归档数据。上述为本轮开发阶段记录，不表示本报告重新执行了测试。",
                  "- 独立的合成数据离线流程验证通过，仅验证工程链路；"
                  "合成测试数据没有进入本轮 API 实验的数值统计，不能证明论文实验结论复现。",
                  "- 本次采用用户指定的模型替换配置，并非比较真实的 DeepSeek 模型与 Qwen 模型；即使完整数据成功交付，"
                  "也应按两套逻辑实验配置解释，不能以结果声称复现了原论文的跨模型数值差异。",
                  "- 报告工具只读取当前新实验工作区，不发起 API 调用、不读取 `.env` 或渲染原始请求内容，"
                  "不将未完成的图或数据标记为最终结果。", "",
                  "## 8. 查看、恢复及重新生成报告", "",
                  "- 完整流程状态：`RUN_STATUS.json`；各组原始记录：`api_call/results/`；阶段日志：`api_call/logs/`、`analysis/logs/`、`plot/logs/`。",
                  "- 在仓库根目录运行以下命令（使用当前 `.venv`）。已有成功请求会在原任务身份不变时复用；"
                  "若明确收到 HTTP 400 / Arrearage 欠费拒绝，程序当次停止；恢复账户计费状态后重新运行同一命令，"
                  "程序会归档该失败请求并重新提交。其他未确认请求或 API 失败仍须按日志与恢复协议处理，不应擅自删除记录。", "",
                  "```bash", ".venv/bin/python -m tools.run_fresh_reproduction --output reproduction",
                  ".venv/bin/python -m tools.reproduction_status --output reproduction",
                  ".venv/bin/python -m tools.reproduction_report --output reproduction", "```", ""])
    test_log = root / "TEST_RESULTS.log"
    if useful_file(root, test_log):
        try:
            test_summary = re.search(r"(?m)^\s*(\d+) passed, (\d+) deselected in [\d.]+s\s*$",
                                     test_log.read_text(encoding="utf-8"))
        except OSError:
            test_summary = None
        if test_summary:
            at = lines.index("## 8. 查看、恢复及重新生成报告")
            lines[at:at] = [f"- 最终回归测试：{test_summary[1]} 项通过、{test_summary[2]} 项主动排除"
                           "（依赖已清空历史归档或可选记录的用例；另未执行归档专项测试模块）。"
                           f"详见 {link(root, test_log, 'TEST_RESULTS.log')}。", ""]
    return "\n".join(lines)


def write_report(root: Path) -> Path:
    root = root.resolve()
    target = root / "REPRODUCTION_REPORT.md"
    root.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    temporary.write_text(report(root), encoding="utf-8")
    temporary.replace(target)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "reproduction", help="Fresh reproduction workspace")
    parser.add_argument("--watch", action="store_true", help="Refresh the report until the current workflow reaches a terminal status")
    parser.add_argument("--interval", type=float, default=60.0, help="Seconds between report refreshes")
    args = parser.parse_args()
    if args.interval <= 0:
        parser.error("--interval must be positive")
    while True:
        print(write_report(args.output), flush=True)
        if not args.watch:
            break
        root = args.output.resolve()
        state = read(root, root / "RUN_STATUS.json", [])
        if state.get("status") in {"passed", "failed", "interrupted"}:
            # Reload after the final status update so the final report is not a
            # progress snapshot from immediately before completion.
            print(write_report(root), flush=True)
            break
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
