"""Population bootstrap checks for Appendix D.1 and Table VI."""
from collections import Counter

import numpy as np
import pytest

from experiments.direct_reciprocity import mismatch_distance as distance
from experiments.direct_reciprocity.records import read_json
from experiments.direct_reciprocity.workspace import PAPER


@pytest.mark.parametrize("sizes", [[1, 2, 3, 2, 1, 3], [3] * 6])
def test_mean_ci_weights_every_drawn_pair_equally(sizes):
    seeds = np.repeat(np.arange(len(sizes)), sizes)
    values = np.arange(len(seeds), dtype=float) ** 2
    draws = np.random.default_rng(17).integers(len(sizes), size=(500, len(sizes)))
    totals = np.bincount(seeds, weights=values)
    means = totals[draws].sum(axis=1) / np.array(sizes)[draws].sum(axis=1)
    expected = np.quantile(means, [.025, .975])

    actual = distance._mean_ci(values, seeds, n=len(draws), seed=17)
    np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-12)


def test_cluster_bootstrap_keeps_paired_observations_in_unequal_populations():
    seeds = np.array([12, 10, 11, 12, 11, 12])
    x = np.array([3, 4, 1, 2, 6, 5])
    y = np.array([7, 9, 5, 4, 8, 1])
    draws = np.random.default_rng(23).choice(np.unique(seeds), size=(200, 3))
    correlations = []
    for draw in draws:
        indices = [i for seed in draw for i, s in enumerate(seeds) if s == seed]
        if np.ptp(x[indices]) and np.ptp(y[indices]):
            correlations.append(np.corrcoef(x[indices], y[indices])[0, 1])

    results = distance.cluster_bootstrap(x, y, seeds, n=len(draws), seed=23)
    assert results["n_bootstrap"] == len(correlations)
    np.testing.assert_allclose(results["pearson_ci95"], np.quantile(correlations, [.025, .975]))


@pytest.mark.skipif(not (PAPER / "INPUT_MANIFEST.json").is_file(), reason="Paper data bundle not installed")
@pytest.mark.parametrize("mode, expected", [
    ("off", "+0.00450 [-0.00766, +0.01572]"),
    ("on", "+0.01027 [-0.01259, +0.03281]"),
])
def test_table_vi_matches_manuscript(mode, expected):
    reference = read_json(PAPER / f"analysis/reference/mismatch_distance_thinking_{mode}.json")
    retained = sorted(reference["rows"], key=lambda row: row["delta_full"])[20:]
    seeds = [row["seed"] for row in retained]
    assert Counter(Counter(seeds).values()) == {1: 7, 2: 6, 3: 7}
    gains = [row["tau_raw"] for row in retained]
    ci = distance._mean_ci(gains, seeds)
    assert f"{np.mean(gains):+.5f} [{ci[0]:+.5f}, {ci[1]:+.5f}]" == expected
    frozen = reference["weak_mismatch_sensitivity"]["tau_raw_further_two_thirds"]
    np.testing.assert_allclose(frozen["ci95"], ci, rtol=0, atol=1e-12)
    table = read_json(PAPER / "INPUT_MANIFEST.json")["tables"]["tableV_distance_reproduct.csv"]
    assert [mode.upper(), "40", expected] in table
