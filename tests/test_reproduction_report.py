import json
from pathlib import Path

from tools.reproduction_report import report, write_report
from tools.reproduction_status import CONFIGURATIONS


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def test_partial_report_only_uses_saved_records_and_does_not_expose_raw_text(tmp_path):
    root = tmp_path / "reproduction"
    cfg = root / "api_call/results" / CONFIGURATIONS["DeepSeek/OFF"]
    save(root / "RUN_STATUS.json", {"status": "failed", "current_stage": "api_call", "completed_stages": [],
                                    "error": "do-not-show-secret", "steps": {"generate": {"status": "failed", "exit_code": 1}}})
    save(cfg / "manifest.json", {"model": "qwen3.7-flash", "api": {"max_tokens": 6000, "extra_body": {"enable_thinking": False}}})
    save(cfg / "requests_initial/one.json", {"status": "valid", "returned_model": "qwen3.7-flash",
                                              "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8,
                                                        "completion_tokens_details": {"reasoning_tokens": 0}},
                                              "content": "do-not-show-secret"})
    save(cfg / "requests_candidates/two.json", {"status": "invalid", "validation_error": "PolicyError: do-not-show-secret"})
    save(cfg / "requests_candidates/three.json", {"status": "api_error", "http_status": 429,
                                                   "error_type": "RateLimitError", "provider_error": {"message": "do-not-show-secret"}})
    save(cfg / "attempt_history/attempt/requests_candidates/one.json", {"status": "api_error", "usage": {"total_tokens": 9000}})
    save(root / "analysis/results/model_comparison_20260928/cross_model_mainline_data_reproduct.json",
         {"statistics": {key: {"raw_mismatched": {"mean": 12345}} for key in CONFIGURATIONS}})
    for ext in ("pdf", "png"):
        file = root / "plot/figures" / f"figure1.{ext}"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"static")
    target = write_report(root)
    text = target.read_text(encoding="utf-8")
    assert target == root / "REPRODUCTION_REPORT.md"
    assert "完整流程尚未完成" in text and "终态响应 2/1,680" in text
    assert "| DeepSeek/OFF | qwen3.7-flash | 1/240 | 1/360 | 3 | 1 | 1 | 1 | 0 |" in text
    assert "| DeepSeek/OFF | 5 (1) | 3 (1) | 8 (1) | 0 (1) |" in text
    assert "RateLimitError / HTTP 429" in text and "PolicyError" in text
    assert "[PDF](plot/figures/figure1.pdf)" in text and "已就绪（固定示意图）" in text
    assert "do-not-show-secret" not in text and "12345" not in text and "9,000" not in text


def test_completed_report_requires_final_manifest_and_all_real_record_counts(tmp_path):
    root = tmp_path / "reproduction"
    save(root / "RUN_STATUS.json", {"status": "passed", "completed_stages": ["api_call", "analysis", "plot"],
                                    "full_workflow_complete": True})
    for label, relative in CONFIGURATIONS.items():
        cfg = root / "api_call/results" / relative
        # Tiny fixture exercises completion rules without generating 1,680 fake files.
        save(cfg / "manifest.json", {"provider": label.split("/")[0], "model": "qwen3.7-flash",
                                      "requested_calls": {"initial": 0, "candidates": 1}})
        save(cfg / "requests_candidates/response.json", {"status": "valid"})
    for n in range(1, 8):
        for ext in (("png", "pdf") if n == 1 else ("png", "pdf", "svg")):
            path = root / "plot/figures" / f"figure{n}.{ext}"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
    metric = {"mean": 0.25, "ci95": [0.1, 0.4], "n_seeds": 1, "sign_swap_p": 0.8}
    save(root / "analysis/results/model_comparison_20260928/cross_model_mainline_data_reproduct.json",
         {"statistics": {key: {"raw_mismatched": metric, "s3_mismatched": metric, "raw_accurate_minus_mismatched": metric}
                         for key in CONFIGURATIONS}})
    assert "完整流程尚未完成" in report(root)
    save(root / "plot/FIGURES_MANIFEST.json", {"status": "passed"})
    done = report(root)
    assert "完整流程已完成" in done
    assert "0.25000 [0.10000, 0.40000] (n=1)" in done
    (root / "plot/figures/figure7.svg").unlink()
    assert "完整流程尚未完成" in report(root)


def test_report_identifies_billing_rejection_and_preserves_redaction(tmp_path):
    cfg = tmp_path / "api_call/results" / CONFIGURATIONS["DeepSeek/OFF"]
    failed = {"status": "api_error", "error_type": "BadRequestError", "http_status": 400,
              "provider_error": {"type": "Arrearage", "code": "Arrearage", "message": "do-not-show-secret"}}
    save(cfg / "requests_initial/one.json", failed)
    save(cfg / "attempt_history/attempt/requests_initial/one.json", failed)
    text = report(tmp_path)
    assert "BadRequestError / HTTP 400 / Arrearage" in text
    assert "归档该失败请求并重新提交" in text
    assert "do-not-show-secret" not in text
    assert "归档尝试的 API 异常：BadRequestError / HTTP 400 / Arrearage × 1" in text
