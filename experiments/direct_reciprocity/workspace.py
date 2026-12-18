"""Paths shared by the paper archive and newly collected experiments."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAPER = ROOT / "output"
FRESH = ROOT / "reproduction"

# Relative to the selected workspace, including when it is outside the repository.
API_RECORDS = Path("api_call/results")
RECORDS = Path("analysis/results")
DISTANCE = Path("analysis/docs/direct_reciprocity/mismatch_distance")
FIGURES_DIR = Path("plot/figures")
COMPARISON = RECORDS / "model_comparison_20260928"
POPULATION = RECORDS / "reciprocity_population_visuals_20260924"
OPPONENTS = RECORDS / "figure4_opponent_profiles_20260926"
LABELS = RECORDS / "mismatch_detection_jev"

CONFIGURATIONS = {
    "DeepSeek/OFF": "feedback_specificity_v2",
    "DeepSeek/ON": "feedback_specificity_thinking_384k_20260923",
    "Qwen/OFF": "qwen3_8/off",
    "Qwen/ON": "qwen3_8/on",
}
RUNS = tuple(CONFIGURATIONS.values())
OFF, ON, QWEN_OFF, QWEN_ON = RUNS
QWEN = Path(QWEN_OFF).parent
