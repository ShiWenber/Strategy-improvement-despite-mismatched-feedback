"""Prepare, generate, select and evaluate strategy improvements for any configuration.

The logical provider selects credentials and the experimental label; thinking mode
and actual model identity determine request parameters. All configurations share the
same candidate dispatch, selection and holdout kernels.
"""
import argparse
from functools import partial
import json
import os
from pathlib import Path
import shutil
import time

from . import specificity as population
from .condition_generation import (candidate_job, generate_conditions, jobs_for_arm,
                                   specification, write_arm_logs)
from .records import (check_manifest, complete, population_root, read_json, release_holdout,
                      runner_lock, write_json)
from .specificity_assets import SCORE_ARMS, generation_arms
from ..config.load_env import api_environment, require_model


def paired_settings(provider, mode, *, model=None):
    """Resolve the original paired manifest metadata from explicit experiment settings."""
    if mode not in ('off', 'on'):
        raise ValueError('Thinking mode must be off or on')
    if provider == 'deepseek':
        protocol = Path('docs/direct_reciprocity/THINKING_384K_PROTOCOL.md')
        version = 'thinking-384k-v2' if mode == 'on' else 'specificity-paired-off-v2'
    else:
        protocol = Path('results/qwen3_8/PROTOCOL.md')
    api = specification('', provider, mode, model=model)
    api.pop('prompt')
    if provider == 'qwen':
        version = api['model'] + '-v2'
    return mode, protocol, api, version


def prepare_paired(root, source, provider, mode):
    root, source = Path(root), Path(source)
    if (root / 'manifest.json').exists():
        return verify(root, provider, mode)
    old = check_manifest(source)
    mode, protocol, api, version = paired_settings(provider, mode)
    if root.exists() and any(root.iterdir()):
        raise RuntimeError('Nonempty unsealed destination; inspect before preparing')
    root.mkdir(parents=True, exist_ok=True)
    populations = population_root(source, old)
    files = [(p, Path('contexts') / p.name) for p in sorted((source / 'contexts').glob('*.json'))]
    files += [(p, Path('populations') / p.name) for p in sorted((populations / 'populations').glob('*.json'))]
    files += [(source / 'selection_scores' / (cid + '.json'), Path('selection_scores') / (cid + '.json'))
              for cid in sorted({j['context'] for j in old['jobs']})]
    for src, relative in files:
        dst = root / relative
        dst.parent.mkdir(exist_ok=True)
        shutil.copyfile(src, dst)
    if protocol.is_file():
        shutil.copyfile(protocol, root / 'PROTOCOL.md')
    manifest = dict(version=version, provider=provider, mode=mode, source=str(source.resolve()),
                    jobs=old['jobs'], seeds=old['seeds'], arms=old['arms'],
                    ranks=old['ranks'], draws=old['draws'], config=old['config'],
                    frozen_at=time.time(), new_calls=len(old['jobs']),
                    reused_initial_calls=len(old['init_jobs']), api=api)
    manifest.update(generation_order=list(generation_arms(old['arms'])),
                    request_dispatch=old['request_dispatch'],
                    data_logs={arm: f'arm_logs/{arm}.jsonl' for arm in old['arms']})
    if provider == 'deepseek':
        manifest.update(historical_budget=6000, comparison='historical paired configuration comparison')
    else:
        manifest.update(mode=mode, comparison='same frozen populations and prompts; Qwen modes differ in thinking and supported output limits')
    write_json(root / 'manifest.json', manifest)
    write_arm_logs(root, manifest)
    return manifest


def release_parents(root, source, manifest):
    root, source = Path(root), Path(source)
    population.seal_selections(root, manifest)
    parents = []
    for cid in sorted({j['context'] for j in manifest['jobs']}):
        context = read_json(root / 'contexts' / (cid + '.json'))
        original = read_json(source / 'contexts' / (cid + '.json'))
        if context['parent'] != original['parent'] or context['seed'] != original['seed']:
            raise RuntimeError('Source parent differs from paired run: ' + cid)
        src = source / 'holdout' / (cid + '.json')
        if not src.is_file():
            raise FileNotFoundError(src)
        parents.append(src)
    for src in parents:
        dst = root / 'holdout' / src.name
        dst.parent.mkdir(exist_ok=True)
        shutil.copyfile(src, dst)
    release_holdout(root, historical_test_panel=True)


def verify(root, provider, mode, *, check_model=True):
    """Resolve a run by its manifest rather than by its directory spelling."""
    manifest = check_manifest(root)
    if 'init_jobs' not in manifest:
        kwargs = {} if check_model else {'model': manifest['api']['model']}
        _, _, api, version = paired_settings(provider, mode, **kwargs)
        if (manifest['version'] != version or manifest.get('mode', 'on') != mode
                or manifest.get('provider', manifest['api']['provider']) != provider):
            raise RuntimeError('Provider or mode identity changed')
        if manifest['api'] != api:
            raise RuntimeError('Request configuration changed')
        return manifest
    if (manifest['provider'], manifest.get('mode', 'off')) != (provider, mode):
        raise RuntimeError('Provider or mode identity changed')
    if check_model:
        if require_model(provider) != manifest['model']:
            raise RuntimeError('Request model differs from frozen manifest')
        api = specification('', provider, mode, model=manifest['model'])
        api.pop('prompt')
        if manifest.get('api', api) != api:
            raise RuntimeError('Request configuration changed')
    return manifest


def run_stages(root, manifest, provider, mode, stages, *, source=None,
               workers=24, api_workers=12, api_retries=3, arm=None, retry_incomplete_stream=False):
    """Execute shared phases; only initialization ownership changes parent handling."""
    root = Path(root)
    own_parents = 'init_jobs' in manifest
    if not own_parents and source is None:
        source = Path(manifest['source'])
    if own_parents and source is not None:
        raise ValueError('A run owning its parents cannot also have a paired source')
    model = manifest['model'] if own_parents else manifest['api']['model']
    kwargs = {'provider': provider, 'mode': mode, 'model': model}
    if api_retries != 3:
        kwargs['api_retries'] = api_retries
    if retry_incomplete_stream:
        kwargs['retry_incomplete_stream'] = True
    generate = partial(candidate_job, **kwargs)
    contexts = sorted({job['context'] for job in manifest['jobs']})
    children = [(str(root), 'child', job['id']) for job in manifest['jobs']]
    parents = [(str(root), 'parent', cid) for cid in contexts]
    with runner_lock(root, stages[0] if len(stages) == 1 else 'all'):
        for phase in stages:
            if phase == 'prepare':
                if own_parents:
                    if 'initial_source' not in manifest:
                        population.pool_run(population.prepare_seed,
                                            [(str(root), seed) for seed in manifest['seeds']],
                                            workers, root, phase, True)
                    population.make_prompts(root, manifest)
            elif phase in ('first', 'generate'):
                if own_parents:
                    population.make_prompts(root, manifest)
                if phase == 'first':
                    condition = arm or generation_arms(manifest['arms'])[0]
                    job = jobs_for_arm(root, manifest, condition)[0]
                    try:
                        result = generate((str(root), job))
                    finally:
                        write_arm_logs(root, manifest)
                    print(json.dumps(result), flush=True)
                else:
                    generate_conditions(root, manifest, api_workers, generate, arm)
            elif phase == 'select':
                for job in manifest['jobs']:
                    read_json(root / 'candidates' / (job['id'] + '.json'))
                population.pool_run(population.evaluation_job,
                                    (parents if own_parents else []) + children,
                                    workers, root, phase, True)
                population.seal_selections(root, manifest)
                write_arm_logs(root, manifest)
            elif phase == 'holdout':
                if own_parents:
                    population.seal_selections(root, manifest)
                    release_holdout(root)
                    population.pool_run(population.holdout_job, parents, workers, root, 'holdout_parents', True)
                else:
                    release_parents(root, source, manifest)
                population.pool_run(population.holdout_job, children, workers, root,
                                    'holdout_children' if own_parents else 'holdout', True)
                write_arm_logs(root, manifest)
                counts = {'candidates': len(children), 'contexts': len(contexts)}
                if own_parents:
                    counts['initial'] = len(manifest['init_jobs'])
                else:
                    counts['new_initial_calls'] = 0
                complete(root, **counts)
            else:
                raise ValueError(f'Unknown improvement phase: {phase}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['prepare', 'first', 'generate', 'select', 'holdout', 'all'])
    parser.add_argument('--provider', required=True, choices=['deepseek', 'qwen'])
    parser.add_argument('--mode', required=True, choices=['off', 'on'])
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--source', type=Path, help='Reuse the same frozen population, prompts and parent measurements.')
    parser.add_argument('--api-workers', type=int, default=12)
    parser.add_argument('--api-retries', type=int, default=3)
    parser.add_argument('--retry-incomplete-stream', action='store_true',
                        help='Explicitly permit bounded retries of EOF streams lacking a finish reason; archive each partial response.')
    parser.add_argument('--workers', type=int, default=24)
    parser.add_argument('--env-file', type=Path, default=Path(__file__).resolve().parents[2] / '.env')
    parser.add_argument('--arm', choices=SCORE_ARMS, help='Generate one condition after previous conditions finish.')
    args = parser.parse_args(argv)
    if min(args.workers, args.api_workers) < 1 or args.api_retries < 0:
        parser.error('Workers must be positive and api-retries cannot be negative')
    if args.arm is not None and args.stage not in ('first', 'generate'):
        parser.error('--arm belongs to the first or generate stage')
    if args.stage in ('first', 'generate', 'all') or (args.stage == 'prepare' and args.source is not None):
        os.environ.update(api_environment(args.env_file))
    root = args.output
    if args.source is not None and args.stage in ('prepare', 'all'):
        if root.resolve() == args.source.resolve():
            parser.error('--source and --output must be different directories in a paired run')
        manifest = prepare_paired(root, args.source, args.provider, args.mode)
        print(json.dumps({'prepared': str(root), 'requests': len(manifest['jobs']), 'api': manifest['api']}))
        if args.stage == 'prepare':
            return
    manifest = verify(root, args.provider, args.mode,
                      check_model=args.stage in ('first', 'generate', 'all'))
    stages = ['prepare', 'generate', 'select', 'holdout'] if args.stage == 'all' else [args.stage]
    run_stages(root, manifest, args.provider, args.mode, stages, source=args.source,
               workers=args.workers, api_workers=args.api_workers, api_retries=args.api_retries, arm=args.arm,
               retry_incomplete_stream=args.retry_incomplete_stream)


if __name__ == '__main__':
    main()
