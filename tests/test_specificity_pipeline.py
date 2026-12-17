"""Offline synthetic integration: no network, no production result writes."""
from dataclasses import asdict
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from experiments.direct_reciprocity import specificity as runner
from experiments.direct_reciprocity import specificity_analysis as analysis
from experiments.direct_reciprocity import improve, condition_generation
from experiments.direct_reciprocity.baselines import TRAIN
from experiments.direct_reciprocity.core import Policy, Config
from experiments.direct_reciprocity.records import write_json, read_json
from experiments.direct_reciprocity.specificity_assets import probes, ARMS, SCORE_ARMS


def synthetic_generate(self, identity, prompt, cfg):
    # A higher selection score deliberately accompanies a worse held-out payoff.
    p = Policy(identity, TRAIN[1 if '-d0-' in identity else 0].code)
    write_json(self.directory / (identity + '.json'), {
        'prompt': prompt, 'status': 'valid', 'started_at': time.time(),
        'content': p.code,
        'returned_model': 'offline-synthetic-fixture',
        'usage': {'total_tokens': 0, 'prompt_tokens': 0, 'completion_tokens': 0}})
    return p


def synthetic_selection(candidate, pop, slot, cfg):
    return {s: {'status': 'ok', 'score': 2. if candidate.code == TRAIN[1].code else 1.}
            for s in ('S1', 'S2', 'S3')}


def synthetic_holdout(candidate, cfg):
    score = 0. if candidate.code == TRAIN[1].code else 3.
    output = {s: {'status': 'ok', 'score': score, 'cooperation': score / 3,
                  'worst_score': score, 'families': {f: score for f in ('recovery', 'exploitation', 'random', 'memory')}}
              for s in ('default', 'noise01', 'long')}
    output['behavior'] = {'status': 'ok', 'probes': probes(candidate, cfg, 'H', repeats=1)}
    return output


class PipelineTest(unittest.TestCase):
    def setUp(self):
        configured = patch.dict('os.environ', {'DEEPSEEK_MODEL': 'offline-deepseek', 'QWEN_MODEL': 'offline-qwen'})
        configured.start()
        self.addCleanup(configured.stop)

    def test_prepare_continues_with_recorded_initialization_fallbacks(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            manifest = runner.freeze(root, seeds=[901], ranks=[1])
            for job in manifest['init_jobs']:
                write_json(root / 'initial' / (job['id'] + '.json'), {'fallback': 'invalid_generation'})
            with patch('sys.argv', ['improve', 'prepare', '--provider', 'deepseek', '--mode', 'off', '--output', str(root)]), \
                 patch.object(runner, 'pool_run') as prepare, patch.object(runner, 'make_prompts') as prompts:
                improve.main()
            prepare.assert_called_once()
            prompts.assert_called_once_with(root, manifest)

    def test_reports_keep_their_full_content_without_length_matching(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            manifest = runner.freeze(root, seeds=[901], ranks=[1])
            write_json(root / 'populations/s901.json', {
                'population': [asdict(p) for p in TRAIN[:2]],
                'selected_slots': {'1': 0}, 'mapping': [1, 0],
                'diagnostics': ['parent', 'donor'],
                'assessment': [{'fitness': 1.}, {'fitness': 2.}]})
            accurate, mismatched = 'Short report.', 'Full donor report. ' * 100
            with patch.object(runner, 'diagnostic_block', side_effect=[accurate, mismatched]):
                runner.make_prompts(root, manifest)
            context = read_json(root / 'contexts/s901-rank1.json')
            self.assertIn(accurate, context['prompts']['accurate'])
            self.assertIn(mismatched, context['prompts']['mismatched'])
            self.assertNotIn(accurate, context['prompts']['score'])
            self.assertNotIn(mismatched, context['prompts']['score'])
            self.assertNotIn('block_tokens', context)

    def test_failed_parent_is_recorded_and_children_are_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            root.mkdir(exist_ok=True)
            write_json(root / 'SELECTIONS_SEALED.json', {'rows': []})
            write_json(root / 'H_RELEASED.json', {'status': 'released'})
            parent = Policy('parent', TRAIN[0].code)
            child = Policy('child', TRAIN[1].code)
            write_json(root / 'contexts/s1-rank1.json', {
                'seed': 1, 'parent': asdict(parent)})
            write_json(root / 'candidates/c1.json', {
                'id': 'c1', 'context': 's1-rank1', 'child': asdict(child)})

            failed = {s: {'status': 'failed', 'error_type': 'PolicyError'}
                      for s in ('default', 'noise01', 'long', 'behavior')}
            with patch.object(runner, 'holdout_measure', return_value=failed):
                parent_result = runner.holdout_job((str(root), 'parent', 's1-rank1'))
                child_result = runner.holdout_job((str(root), 'child', 'c1'))

            self.assertEqual(parent_result['status'], 'runtime_failure')
            self.assertEqual(child_result['skipped'], True)
            self.assertEqual(read_json(root / 'holdout/s1-rank1.json')['status'], 'runtime_failure')
            self.assertEqual(read_json(root / 'holdout/c1.json')['status'], 'skipped')

    def test_frozen_flow_selects_without_holdout_and_audits(self):
        self.exercise_flow(ARMS)

    def test_score_flow_uses_the_same_generation_selection_and_analysis(self):
        self.exercise_flow(SCORE_ARMS)

    def exercise_flow(self, arms):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with patch.object(runner, 'SEEDS', (901, 902)), patch.object(runner, 'RANKS', (1,)), \
                 patch.object(runner.Generator, 'generate', synthetic_generate), \
                 patch.object(runner, 'evaluate', lambda pop, archive, cfg, gen: [{'fitness': i} for i in range(len(pop))]), \
                 patch.object(runner, 'measured_selection', synthetic_selection), \
                 patch.object(runner, 'holdout_measure', synthetic_holdout):
                manifest = runner.freeze(root, arms=arms)
                for job in manifest['init_jobs']:
                    runner.initial_job((str(root), job))
                for seed in (901, 902):
                    runner.prepare_seed((str(root), seed))
                sealed = runner.make_prompts(root, manifest)
                self.assertEqual(sealed['effective_mismatch_contexts'], 0)
                self.assertNotIn('rows', sealed)
                self.assertNotIn('length_control', manifest)
                self.assertNotIn('tokenizer', manifest['assets'])
                with patch.object(runner, 'make_contexts', side_effect=AssertionError('Already prepared')):
                    self.assertEqual(runner.make_prompts(root, manifest), sealed)
                for job in manifest['jobs']:
                    condition_generation.candidate_job((str(root), job))
                identities = [('parent', f's{s}-rank1') for s in (901, 902)]
                identities += [('child', j['id']) for j in manifest['jobs']]
                for kind, identity in identities:
                    runner.evaluation_job((str(root), kind, identity))
                selection = runner.seal_selections(root, manifest)
                self.assertTrue(all(r['accepted'] for r in selection['rows']))
                self.assertEqual(manifest['arms'], list(arms))
                self.assertEqual(len(manifest['jobs']), 4 * len(arms))
                if 'score' in arms:
                    context = read_json(root / 'contexts/s901-rank1.json')
                    self.assertNotIn('block_tokens', context)
                    self.assertIn('CUMULATIVE TRAINING FITNESS:', context['prompts']['score'])
                self.assertFalse((root / 'holdout').exists())
                write_json(root / 'H_RELEASED.json', {'status': 'released'})
                for kind, identity in identities:
                    runner.holdout_job((str(root), kind, identity))
                write_json(root / 'COMPLETE.json', {'synthetic': True})
                result = analysis.analyze(root)
                self.assertNotIn('audit', result)
                audited = analysis.audit(root, manifest)
                self.assertEqual(audited['issues'], [])
                self.assertEqual(audited['n_requests'], 24 + 4 * len(arms))
                self.assertEqual(result['selected']['S3/accurate']['metrics']['default']['mean'], -3)
                if 'score' in arms:
                    self.assertEqual(result['selected']['S3/score']['metrics']['default']['mean'], -3)
                    for provider, name in [('deepseek', 'on'), ('qwen', 'qwen3_8/off'), ('qwen', 'qwen3_8/on')]:
                        paired = root / name
                        prepared = improve.prepare_paired(paired, root, provider, Path(name).name)
                        self.assertEqual(prepared['arms'], list(SCORE_ARMS))
                        self.assertEqual(prepared['new_calls'], 12)
                        self.assertEqual(prepared['jobs'], manifest['jobs'])
                        self.assertEqual(improve.verify(paired, provider, Path(name).name), prepared)
                        for job in prepared['jobs']:
                            context = read_json(paired / 'contexts' / (job['context'] + '.json'))
                self.assertFalse((root / 'REPORT.md').exists())

                reused = root / 'reused'
                subset = runner.freeze(reused, seeds=[901], ranks=[1], source=root, arms=ARMS)
                self.assertEqual(subset['requested_calls']['total'], 4)
                self.assertEqual(runner.population_root(reused), root.resolve())
                runner.make_prompts(reused, subset)
                for job in subset['jobs']:
                    condition_generation.candidate_job((str(reused), job))
                identities = [('parent', 's901-rank1')] + [('child', j['id']) for j in subset['jobs']]
                for kind, identity in identities:
                    runner.evaluation_job((str(reused), kind, identity))
                runner.seal_selections(reused, subset)
                write_json(reused / 'H_RELEASED.json', {'status': 'released'})
                for kind, identity in identities:
                    runner.holdout_job((str(reused), kind, identity))
                write_json(reused / 'COMPLETE.json', {'synthetic': True})
                small = analysis.analyze(reused, '_reproduct')
                self.assertNotIn('audit', small)
                audited = analysis.audit(reused, subset)
                self.assertEqual(audited['n_new_requests'], 4)
                self.assertEqual(audited['n_reused_initial_requests'], 12)
                self.assertEqual(small['primary']['n_seeds'], 1)
                self.assertFalse((reused / 'REPORT_reproduct.md').exists())
                self.assertFalse((reused / 'initial').exists())
                self.assertFalse((reused / 'populations').exists())
                population = root / 'populations/s901.json'
                population.write_text(population.read_text(encoding='utf-8') + '\n', encoding='utf-8')
                runner.check_manifest(reused)


if __name__ == '__main__':
    unittest.main()
