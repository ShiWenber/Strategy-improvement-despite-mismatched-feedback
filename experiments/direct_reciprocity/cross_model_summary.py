"""Recompute four model/configuration mainline summaries and paired tests."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import numpy as np

from experiments.direct_reciprocity.specificity_analysis import contrast, summarize

from experiments.direct_reciprocity.workspace import COMPARISON, CONFIGURATIONS, PAPER, RECORDS

RESULT_FILES = {
    (provider, mode.title()): RECORDS / run / "ANALYSIS.json"
    for label, run in CONFIGURATIONS.items()
    for provider, mode in [label.split("/")]
}


def read(path, analysis_suffix=''):
    path = path.with_name(path.stem + analysis_suffix + path.suffix)
    return json.loads(path.read_text(encoding='utf-8'))


def result_block(model, mode, payload):
    """The two thinking runs and the Qwen runs wrap their result under a key."""
    if model == 'DeepSeek' and mode == 'On':
        return payload['thinking']
    if model == 'Qwen':
        return payload['result']
    return payload


def raw_seed_values(result):
    return (np.asarray(result['raw']['accurate']['metrics']['default/score']['seed_values'], dtype=float)
            - np.asarray(result['raw']['mismatched']['metrics']['default/score']['seed_values'], dtype=float))


def export_csv(directory, analysis_suffix="", output_suffix="", *, workspace=PAPER):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    candidates, populations, summaries = [], [], []
    extended = any(
        metric.get('missing_contexts')
        for (model, mode), relative in RESULT_FILES.items()
        for arm in result_block(model, mode, read(workspace / relative, analysis_suffix))['raw'].values()
        for metric in arm['metrics'].values())
    for (model, mode), relative in RESULT_FILES.items():
        config = model + '/' + mode.upper()
        rel = Path(relative).parent
        root = workspace / rel
        manifest = read(root / 'manifest.json')
        report = read(root / 'ANALYSIS.json', analysis_suffix)
        stats = result_block(model, mode, report)
        selections = read(root / 'SELECTIONS_SEALED.json')
        winners = {(r['context'], r['arm'], r['rule']): r['winner'] for r in selections['rows']}
        for job in manifest['jobs']:
            row = read(root / 'holdout' / (job['id'] + '.json'))
            for setting in ['default', 'noise01', 'long']:
                candidate = {'configuration': config, 'id': job['id'], 'seed': job['seed'],
                                   'context': job['context'], 'arm': job['arm'], 'draw': job['draw'],
                                   'valid': row['valid'], 'setting': setting,
                                   'fallback': row['fallback'][setting], 'gain_per_round': row['delta'][setting]['score'],
                             'S3_selected': winners[job['context'], job['arm'], 'S3'] == job['id']}
                if extended:
                    candidate.update(estimable_gain=row['delta'][setting]['score'] is not None,
                                     missing_reason=json.dumps(row.get('missing_reasons', {}).get(setting),
                                                               ensure_ascii=False))
                candidates.append(candidate)
        for arm in manifest['arms']:
            for stage in ['raw', 'S1', 'S2', 'S3']:
                metric = stats['raw'][arm]['metrics']['default/score'] if stage == 'raw' else stats['selected'][stage + '/' + arm]['metrics']['default']
                summary = {'configuration': config, 'arm': arm, 'stage': stage,
                           'mean': metric['mean'], 'ci95_low': metric['ci95'][0], 'ci95_high': metric['ci95'][1]}
                if extended:
                    summary.update(n_contexts=metric.get('n_contexts'),
                                   n_expected_contexts=metric.get('n_expected_contexts'),
                                   n_observations=metric.get('n_observations'),
                                   n_populations=metric.get('n_seeds'))
                summaries.append(summary)
                for seed, value in zip(metric.get('seed_ids', manifest['seeds']), metric['seed_values']):
                    populations.append({'configuration': config, 'seed': seed, 'arm': arm,
                                        'stage': stage, 'gain_per_round': value})
    for stem, rows in [('candidate_gains', candidates), ('population_gains', populations), ('condition_statistics', summaries)]:
        with (directory / (stem + output_suffix + '.csv')).open('w', newline='', encoding='utf-8') as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


def score_baseline(analysis_suffix='', *, workspace=PAPER):
    """Exploratory report-versus-Score contrasts paired within population seeds."""
    configurations = {}
    for (model, mode), relative in RESULT_FILES.items():
        root = workspace / relative.parent
        manifest = read(root / 'manifest.json')
        if 'score' not in manifest['arms']:
            raise ValueError('Score records required in all four configurations')
        payload = read(workspace / relative, analysis_suffix)
        result = result_block(model, mode, payload)
        seeds = manifest['seeds']
        if len(set(seeds)) != len(seeds):
            raise ValueError('Duplicate population seeds')
        estimates = {}
        for stage in ('raw', 'S3'):
            def vector(arm):
                metric = (result['raw'][arm]['metrics']['default/score'] if stage == 'raw'
                          else result['selected']['S3/' + arm]['metrics']['default'])
                values = np.asarray(metric['seed_values'], dtype=float)
                if len(values) != len(seeds) or not np.isfinite(values).all():
                    raise ValueError('Incomplete population vector: ' + arm)
                return values
            estimates[stage] = {arm + '_minus_score': summarize(vector(arm) - vector('score'))
                                for arm in ('accurate', 'mismatched')}
        score = result['raw']['score']
        selection_failures = {rule: 0 for rule in ('S1', 'S2', 'S3')}
        unavailable = {setting: 0 for setting in ('default', 'noise01', 'long', 'behavior')}
        for job in manifest['jobs']:
            if job['arm'] == 'score':
                outcome = read(root / 'holdout' / (job['id'] + '.json'))
                for setting in unavailable:
                    unavailable[setting] += outcome.get('deployed', {}).get(setting) is None
                metrics = read(root / 'selection_scores' / (job['id'] + '.json'))['metrics']
                for rule in selection_failures:
                    selection_failures[rule] += metrics[rule]['status'] != 'ok'
        configurations[model + '/' + mode.upper()] = {
            'seed_ids': seeds, 'comparisons': estimates,
            'score_raw_gain': score['metrics']['default/score'],
            'score_s3_gain': result['selected']['S3/score']['metrics']['default'],
            'candidates': score['n'], 'invalid': score['n'] - score['valid'],
            'fallbacks': score['fallbacks'], 'selection_failures': selection_failures}
        if any(unavailable.values()):
            configurations[model + '/' + mode.upper()]['unavailable'] = unavailable
    return {'configurations': configurations,
            'exploratory': True, 'interval': 'Unadjusted 95% population percentile bootstrap; 20000 resamples; seed 2026091903',
            'unit': 'Shared population clusters; two draws averaged within parent, three parents within population',
            'fallback': 'Invalid outputs and test-specific execution failures retain parent; zero gain',
            'interpretation': 'Added report includes content and extra prompt length; Score retains code, rules and genuine training scores',
            'new_model_calls': 0, 'new_games': 0}


def export_score_csv(report, directory, output_suffix=''):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    rows, populations = [], []
    for config, data in report['configurations'].items():
        for stage, comparisons in data['comparisons'].items():
            for name, metric in comparisons.items():
                rows.append({'configuration': config, 'stage': stage, 'comparison': name,
                             'mean': metric['mean'], 'ci95_low': metric['ci95'][0], 'ci95_high': metric['ci95'][1],
                             'n_populations': metric['n_seeds'], 'exploratory': True})
                populations.extend({'configuration': config, 'stage': stage, 'comparison': name,
                                    'seed': seed, 'difference': value}
                                   for seed, value in zip(data['seed_ids'], metric['seed_values']))
    for stem, values in [('score_baseline_statistics', rows), ('score_baseline_population_pairs', populations)]:
        with (directory / (stem + output_suffix + '.csv')).open('w', newline='', encoding='utf-8') as handle:
            writer = csv.DictWriter(handle, fieldnames=list(values[0]))
            writer.writeheader()
            writer.writerows(values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, default=PAPER)
    parser.add_argument('--analysis-suffix', default='_reproduct')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--csv-dir', type=Path, help='Also export candidate, population and condition CSVs.')
    parser.add_argument('--output-suffix', default='_reproduct', help='Suffix for exported CSV filenames.')
    parser.add_argument('--score-output', type=Path, help='Score supplementary JSON; requires Score in every configuration.')
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    statistics, sources = {}, {}
    for (model, mode), relative in RESULT_FILES.items():
        result = result_block(model, mode, read(workspace / relative, args.analysis_suffix))
        raw_contrast = contrast(raw_seed_values(result))
        key = model + '/' + mode.upper()
        statistics[key] = {
            'raw_mismatched': result['raw']['mismatched']['metrics']['default/score'],
            's3_mismatched': result['selected']['S3/mismatched']['metrics']['default'],
            'raw_accurate_minus_mismatched': {k: raw_contrast[k] for k in ['n_seeds', 'seed_values', 'mean', 'ci95', 'sign_swap_p']}}
        sources[key] = str(Path(relative).with_name(Path(relative).stem + args.analysis_suffix + '.json')).replace('\\', '/')
    report = {'sources': sources, 'statistics': statistics,
              'unit': '20 shared independent populations; 3 parents per population',
              'interval': 'Unadjusted population bootstrap intervals',
              'note': 'Two report conditions only. S3 uses V; H was previously used in follow-ups.'}
    destination = args.output or workspace / COMPARISON / f'cross_model_mainline_data{args.output_suffix}.json'
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    if args.csv_dir:
        export_csv(args.csv_dir, args.analysis_suffix, args.output_suffix, workspace=workspace)
    score_available = ['score' in read(workspace / relative.parent / 'manifest.json')['arms'] for relative in RESULT_FILES.values()]
    if args.score_output or any(score_available):
        score_report = score_baseline(args.analysis_suffix, workspace=workspace)
        score_path = args.score_output or destination.parent / ('score_baseline_data' + args.output_suffix + '.json')
        score_path.parent.mkdir(parents=True, exist_ok=True)
        score_path.write_text(json.dumps(score_report, indent=2) + '\n', encoding='utf-8')
        if args.csv_dir:
            export_score_csv(score_report, args.csv_dir, args.output_suffix)
    print('Recomputed four model/configuration mainline summaries')


if __name__ == '__main__':
    main()
