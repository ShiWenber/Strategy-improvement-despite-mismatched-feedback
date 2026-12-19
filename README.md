# Strategy improvement despite mismatched feedback

Code and reproduction instructions for *Strategy improvement despite mismatched feedback: evolving direct reciprocity with large language models*.

The offline workflow reproduces Figures 1–7 and Tables I, II and IV–VI, including the 95% intervals in Table VI.
Table III reports the API settings recorded during candidate generation.
The [paper mapping](#paper-mapping) lists the evidence and renderers. Original
figures are in `assets/paper/`.

## Reproduce the paper offline

### Prepare the paper data

`output.7z` is the full archive of the original paper experiments. It contains
recorded API responses, game outcomes, analyses, figures, logs and historical
backups. Git LFS tracks the archive (about 212 MiB). The extracted `output/`
directory and new experiments in `reproduction/` stay outside Git.

Keep `output.7z` in the repository root beside this README. If a Git checkout
contains only a small text pointer, install [Git LFS](https://git-lfs.com/)
and run `git lfs pull --include="output.7z"` from the repository root.

Extract once with 7-Zip from the repository root. Allow about 3 GiB of free
space. Skip extraction if you already have the paper workspace or are using
the [standalone ZIP](#release-bundle).

```sh
7z x output.7z
```

The archive already contains the top-level `output/` folder. Check that
`output/INPUT_MANIFEST.json` and `output/analysis/results/` are directly
under the repository root. In a graphical archive manager, choose **Extract Here**
to avoid creating `output/output/`.

### Run the offline workflow

Install Python 3.12 and [uv](https://docs.astral.sh/uv/getting-started/installation/).
Once the data and dependencies are in place, reproduction uses the recorded
games without network access, API credentials or new model calls.

```sh
uv sync --locked
uv run python -m tools.reproduce --steps audit
uv run python -m tools.reproduce
uv run python -m tools.check_archive
```

`tools.reproduce` defaults to `output/`. Use `--work` to select a workspace or
its `analysis/` directory. With `--work`, `--output` selects the plot directory
and defaults to `plot/` beside `analysis/`. Analysis results stay in the selected
`analysis/` directory. Figure 1 is the fixed schematic in `assets/paper/`.
Figures 2–7 use the selected summaries.

To redraw existing results without making API calls or rerunning analysis, choose
the input and destination independently.

```sh
# Paper records → output/plot/figures/
uv run python -m tools.reproduce --work output/analysis --output output/plot --steps plot

# Fresh records → reproduction/plot/figures/
uv run python -m tools.reproduce --work reproduction/analysis --output reproduction/plot --steps plot
```

Plot-only runs write `figures/`, `logs/`, `generation_display.json`,
`FIGURES_MANIFEST.json` and `RUN_REPORT.json` under the plot directory.
Use a different destination to keep earlier exports. Add `--dry-run` to inspect
the paths before writing files.

Without `--work`, `--output PATH` still selects the whole workspace. To verify
a paper workspace with the standard layout, use `tools.check_archive --output PATH`.

| Location | Contents |
| --- | --- |
| `output/INPUT_MANIFEST.json` | SHA-256 inventory for paper inputs, frozen references and figure assets, plus the saved table cells |
| `output/api_call/results/` | Full archive only. Recorded requests, programs, selection and evaluation records |
| `output/analysis/results/` | Paper inputs, frozen statistical summaries and recalculated `*_reproduct` JSON and CSV files |
| `output/analysis/docs/direct_reciprocity/mismatch_distance/` | Recomputed distance analyses for Figure 7 and Table VI |
| `output/analysis/reference/` | Frozen distance and sensitivity results for both Thinking modes |
| `output/analysis/tables/` | Tables I, II and IV–VI and three additional evidence tables in CSV and TeX |
| `output/plot/figures/` | Figures 1–7 in PNG and PDF, plus SVG for Figures 2–7 |
| `output/plot/FIGURES_MANIFEST.json` | Source and file list for each figure |
| `output/RUN_REPORT.json` | Commands and exit codes for the latest standard full run or analysis |
| `output/analysis/logs/` and `output/plot/logs/` | One log per step |

For individual stages, use the following commands. Plotting requires the analysis
outputs in the selected workspace.

```sh
uv run python -m tools.reproduce --dry-run
uv run python -m tools.reproduce --steps analysis
uv run python -m tools.reproduce --steps plot
```

The input audit checks file names and hashes without writing files.
`tools.check_archive` also compares the recomputed figures' source statistics
at an absolute tolerance of `1e-12`, verifies the table cells and checks the figure
files. The two distance baselines were recomputed from the recorded inputs because
the original full-precision distance JSON files were unavailable. The full local
workspace adds request checks using `output/api_call/INPUT_MANIFEST.json`.

A separate simulator replay uses the full local request archive and writes
`output/analysis/replay.json`. By default it samples one parent and one candidate
per condition in each configuration. `--full` covers all default-H records.

```sh
uv run python -m experiments.direct_reciprocity.replay --workers 4
```

To run the test suite, install the test dependencies with `uv sync --extra test --locked`
and run `uv run pytest`. Tests requiring an uninstalled dataset are skipped.

## Paper Mapping

| Paper item | Compiled label | Evidence and renderer |
| --- | --- | --- |
| Figure 1 | `fig_overview` | Exact method-schematic snapshot in `assets/paper/figure1.*`; copied, not statistically regenerated |
| Figure 2 | `fig_proposals`, `fig_selection` | Four configurations, Raw/S3 for Score/Accurate/Mismatched; paired Accurate-minus-Mismatched; 80 population pairs. `cross_model_summary` -> `figures.plot_results_three_figures` |
| Figure 3 | `fig_opponent_profiles` | Opponent-family payoffs and independent F-prime probes, DeepSeek OFF/ON. `figures.analyze_opponent_profiles` + `figures.plot_behavior_evidence` -> `figures.plot_results_three_figures` |
| Figure 4 | `fig_generation_selection_full` | Two-condition candidate distributions and sealed S3 outcomes. `analyze_population` -> `figures.build_interface_figures` |
| Figure 5 | `fig_all_selectors` | Accurate/Mismatched under S1/S2/S3, DeepSeek OFF/ON. `figures.plot_camera_ready --figures 3` |
| Figure 6 | `fig_policies` | Fixed-pool N/G/U/B means and S3 paired decomposition. `role_analysis` -> `figures.plot_camera_ready --figures 5` |
| Figure 7 | `fig_mismatch_distance` | Frozen 36-feature parent-donor and within-population distances. `mismatch_distance` -> `figures.plot_mismatch_distance` |
| Table I | `tab_selectors` | Fixed S1/S2/S3 protocol: scoring source, opponents, repeats, games and weights |
| Table II | `tab_probe` | Fixed F-prime probe parameters |
| Table III | `tab_generation_configurations` | API aliases, output token limits, thinking settings and reasoning effort from `arm_logs/`. The caption reports temperature 1 for all four configurations. Collection dates (UTC+8) appear below the table. |
| Table IV | `tab_decomposition` | S3 B-minus-N under noise and longer matches, `role_analysis` → `tableIII_selection` |
| Table V | `tab_sensitivity` | Raw Accurate/Mismatched gains under noise and longer matches, `specificity_analysis` → `tableIV_sensitivity` |
| Table VI | `tab_mismatch_distance_sensitivity` | Raw Accurate minus Mismatched payoff gains for the 40 remaining pairs after excluding the 20 closest parent–donor pairs. `mismatch_distance` → `tableV_distance` |
| Appendix D.1 | Figure 7 and Table VI | Parent–donor distances and sensitivity to excluding the closest pairs |
| Appendix D.2 | p. 20 | DeepSeek ON report-origin and handling counts from saved Jev annotations. See `output/analysis/appendix_e2.csv` |

For Table VI, the 20 populations contribute one, two or three retained pairs each.
Each of 20,000 bootstrap replicates (seed `2026093003`) draws 20 populations with
replacement and includes all retained pairs from each draw. The replicate mean
divides the sum of the paired differences by the actual number of pairs drawn.
The 2.5th and 97.5th percentiles of these means give the interval in each mode.

The renderers follow the latest panel structure. Figure 3 places payoff panels on the left and behaviour panels on the right; Figure 4 has two panels; Figure 6a shows policy means without confidence intervals, and Figure 6b retains the decomposition intervals. The paper's exact graphic files are preserved under `assets/paper/` for comparison. Numerical reproduction uses the full-precision archives; exported file bytes can vary with PDF metadata, fonts and platform.

Plot sample counts, population seeds, result annotations and numeric axis limits are derived from the selected inputs. Rendering does not require a contrast interval to cross zero or a fixed number of improved pools. Equal-payoff selections are displayed when present, and constant candidate samples use their histogram without an unidentified KDE. Palette, physical layout, unit conversions and prespecified statistical-method parameters remain explicit configuration. Regression coverage is in `tests/test_data_driven_figures.py`.

The CSV and TeX exports retain the filenames in `INPUT_MANIFEST.json`, which predate the addition of Table III. The full archive contains the original requests for Table III under `output/api_call/results/`. Older supplementary opponent and behaviour plots, primary-test tables and Score tables are unnumbered. Score remains required because it appears in Figure 2.

## Experimental Records

All four configurations now use the same strategy-improvement entry point,
`experiments.direct_reciprocity.improve`, distinguished by `--provider` and
`--mode`. Population initialization remains separate. The API identifiers below
describe historical paper records, not the model aliases in the user's current
`.env`. All four configurations used temperature 1 for candidate generation.

| Configuration | Records | Generation script | API identifier / recorded settings |
| --- | --- | --- | --- |
| DeepSeek OFF | `output/analysis/results/feedback_specificity_v2/` | `improve all --provider deepseek --mode off` (after `specificity freeze` and `initialize`) | `deepseek-flash`, thinking disabled, 6,000 output tokens |
| DeepSeek ON | `output/analysis/results/feedback_specificity_thinking_384k_20260923/` | `improve all --provider deepseek --mode on --source ...` | `deepseek-flash`, thinking enabled, high effort, 384,000 output tokens |
| Qwen OFF | `output/analysis/results/qwen3_8/off/` | `improve all --provider qwen --mode off --source ...` | `qwen3.8-flash`, thinking disabled, 6,000 output tokens |
| Qwen ON | `output/analysis/results/qwen3_8/on/` | `improve all --provider qwen --mode on --source ...` | `qwen3.8-flash`, thinking enabled, high effort, 131,072 output tokens |

DeepSeek OFF is the only configuration that creates populations and parents; it is the `--source` of the
other three, which reuse its parents, prompts and parent selection scores and call the API only for their own
candidates. The generation stages are `freeze` (write the manifest and job identities), `initialize` (240
population and parent responses), `prepare` (build prompts and contexts), `generate` (candidate responses),
`select` (seal the S1/S2/S3 decisions) and `holdout` (independent panel H). The `first` stage issues one
candidate request when requested; generation can also start directly and reuse any saved first response.

| Generated artifact | Written by |
| --- | --- |
| `manifest.json` (identities, settings, conditions) | `specificity freeze`; `improve prepare` (paired configurations) |
| `initial/`, `contexts/`, `populations/` | `specificity initialize` and `improve prepare` |
| `requests_candidates/`, `candidates/` | `improve generate` |
| `selection_scores/`, `SELECTIONS_SEALED.json` | `improve select` |
| `holdout/` | `improve holdout` |
| `arm_logs/`, `requests_initial/` | `condition_generation.write_arm_logs` (shared by both generators) |

The analysis of these records is a separate step and makes no API calls:
`specificity_analysis` (DeepSeek OFF), `thinking_control_analysis` (DeepSeek ON), `qwen_analysis` (Qwen
OFF/ON), `role_analysis` (policy decomposition) and `analyze_population` (population summaries).

All configurations reuse the same **20 populations (seeds 200-219) and 60 parents (ranks 1, 3 and 6)**, and share the **240 DeepSeek OFF initialization responses**. Each configuration contains **360 candidates, 180 pools and 540 selector decisions** across Score, Accurate and Mismatched. The four configurations contain **1,440 candidate responses**. Accurate-versus-Mismatched comparisons use 240 candidates and 120 pools per configuration; population is the independent statistical unit, and the four configurations reuse the same independent units.

Score retains parent strategy, complete population code, game rules and genuine training scores, with no behavioural report. Accurate appends the parent's own report; Mismatched appends another population member's report. Matching comparisons hold the other inputs fixed. Raw evaluates both candidates before selection; S1/S2/S3 independently select from each fixed two-candidate pool or retain the parent. Selection is sealed before independent payoff panel H evaluates outputs.

`manifest.json` fixes the task identities, settings and condition assignments. The
release bundle includes held-out outcomes and sealed selections for each configuration,
the necessary selection scores, and the DeepSeek populations, contexts and matching
candidates. The full local workspace also holds the raw API responses.
Invalid candidates and setting-specific execution failures use the frozen fallback
protocol. Unavailable parent measurements remain explicitly undefined.

Model names in the paper and request aliases differ. The recorded DeepSeek API alias is `deepseek-flash`, while the paper names `deepseek-v4.1-flash`. New API responses need not reproduce historical backend weights or programs. OFF/ON also differ in output budgets and collection times.

## Optional New API Experiments

Use a local `.env` with the fields in `.env.example`.

Set `DEEPSEEK_MODEL` and `QWEN_MODEL` to the model IDs you want to call. New API
experiments read these settings from `.env`; `tools.run_fresh_reproduction`
also accepts `--env-file path/to/.env`. File settings take precedence over
inherited environment variables. Missing or empty model settings stop new
requests. Resuming an API run requires the same models as its frozen manifest;
use a new output directory to change models. Offline analysis and figure labels
use the recorded model identities. If both model IDs are identical, Figure 2
uses the logical DeepSeek and Qwen labels to keep the two experimental groups
distinct. Request settings follow the actual backend: for a Qwen API alias in
the DeepSeek slot, the native Qwen thinking flag and output limits are used,
without changing the provider identity or editing `.env`.

The following command collects the strategy responses and plots all seven figures.

```sh
uv run python -m tools.run_fresh_reproduction --output reproduction
```

The resumable workflow writes raw responses in `reproduction/api_call/`,
statistics and tables in `reproduction/analysis/`, and manuscript-numbered
`figure1`–`figure7` in `reproduction/plot/figures/`. Figure 1 is the
original fixed method schematic; Figures 2–7 are regenerated solely from the
new API samples. Check `reproduction/RUN_STATUS.json` for progress and
`reproduction/plot/FIGURES_MANIFEST.json` for completed figure provenance.

The runner resumes successfully recorded stages and requests, and exports all
seven paper figures to `reproduction/plot/figures/`. See
`reproduction/REPRODUCTION_REPORT.md` for the generated reproduction report.
The fresh experiment uses **1,680 model responses** and may take substantial
time for API generation and simulation. Do not run two fresh runners against
the same output directory.

When a model stream opens with HTTP 200 and then sends an explicit
`internal_server_error`, the runner archives the failed request and partial
stream under `attempt_history/` before retrying with backoff. To resume a
run that already saved this error, run the same command with the same
`--output` directory. The runner reuses completed responses and resumes
pending tasks within the retry limits.

If the API rejects a request with HTTP 400 and error code `Arrearage`, the
runner stops without automatically retrying. Restore the account's billing
status, then run the same reproduction command again. The runner archives
the confirmed billing rejection under `attempt_history/`, retries the same
frozen request and reuses saved successful responses. Other HTTP 400 errors
and uncertain requests still require inspection; do not delete their records.

For OpenAI-compatible chat calls, set `DEEPSEEK_API_BASE` to the API root
(Ark: `https://ark.cn-beijing.volces.com/api/v3`), without `/responses`.
After confirming a 404 route error, archive its saved `api_error` records under
`attempt_history/` before rerunning; these records are not retried automatically.

```sh
uv run python -m tools.reproduction_status --output reproduction
uv run python -m tools.reproduction_report --output reproduction
```

To repeat the analysis and plotting for an existing fresh run without generating
new responses, use the same fresh workspace.

```sh
uv run python -m tools.run_fresh_reproduction --output reproduction --steps analysis
uv run python -m tools.run_fresh_reproduction --output reproduction --steps plot
uv run python -m tools.run_fresh_reproduction --output reproduction --steps audit
```

These commands use the models recorded for the fresh run. The two workflows share
the same analysis modules and renderers. The default paper and fresh workspaces
are separate.

### Annotate new samples

For fresh samples, `run` sends reasoning to the extractor and excerpts to Jev.
It requires `TYPESAFE_API_KEY` and may incur charges. `report` runs offline.

```sh
uv run --extra annotations python -m experiments.direct_reciprocity.judge_mismatch_detection_summary run --workspace reproduction --workers 4
uv run python -m experiments.direct_reciprocity.judge_mismatch_detection_summary report --workspace reproduction
```

## Release Bundle

After a successful full offline reproduction, create the standalone paper bundle.

```sh
uv run python -m tools.package_reproduction
```

This creates `dist/direct_reciprocity_paper_20261013.zip`. It contains code, locked dependencies, tests, paper inputs, frozen references and `output/INPUT_MANIFEST.json`. After extraction, run `uv run python -m tools.reproduce` from the extracted project directory. Use `--workspace PATH` when packaging a different staged paper workspace. The bundle can run
without Git or the private manuscript checkout. Credentials, local environments,
Git history, raw API responses, full reasoning trajectories and fresh experiments
are excluded. Review the included reasoning excerpts before distribution.
Packaging refuses to replace an existing ZIP. Choose a new `--output` path for
another release.

When maintaining a later paper revision, rebuild the manuscript first and copy its figures with `uv run python -m tools.freeze_paper_snapshot --manuscript PATH`. This command copies figure files into `assets/paper/` after checking the compiled figure and table numbering.

## Manuscript submission package

`tools/package_submission.py` prepares the files for a ScholarOne upload, where every
file must carry a file designation. It resolves the LaTeX dependency closure of
`paper_interface_focus/main.tex` rather than listing files by hand, so the package
cannot drift from the manuscript:

```sh
uv run python -m tools.package_submission
```

This writes `paper_interface_focus/build/submission/` containing the compiled PDF,
`manuscript_tex_source.zip` (all `.tex`, `.bib`, `.bst` and `.cls` files the build
reads), `manuscript_figures.zip` (the graphics the manuscript draws) and
`submission_manifest.json`, which names the designation for each upload. Build the
manuscript first; the script refuses to package a missing or empty PDF. The appendix
is part of the main document, so no separate supplementary file is produced.

ScholarOne's compiler often struggles with `tex` files and does not verify the
compilation, so the PDF is uploaded as the main document and the sources are supplied
separately. `tests/test_submission_package.py` extracts the archives and compiles them
standalone to confirm the sources build on their own.
