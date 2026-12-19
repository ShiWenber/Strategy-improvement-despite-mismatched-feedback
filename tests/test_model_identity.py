"""Model overrides must not relabel archived data or leak into offline audits."""
from pathlib import Path

import pytest

from experiments.direct_reciprocity import condition_generation as generation
from experiments.direct_reciprocity import improve, qwen_analysis, thinking_control_analysis
from experiments.direct_reciprocity.figures import plot_results_three_figures as plots
from experiments.direct_reciprocity.records import write_json


@pytest.fixture(autouse=True)
def isolate_model_environment(monkeypatch):
    for name in ('DEEPSEEK_MODEL', 'QWEN_MODEL'):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize('provider,frozen,override', [
    ('qwen', 'archived-qwen-fixture', 'configured-qwen-fixture'),
    ('deepseek', 'archived-deepseek-fixture', 'configured-deepseek-fixture'),
])
def test_model_resolution_requires_configuration_and_accepts_frozen_identity(monkeypatch, provider, frozen, override):
    env_name = provider.upper() + '_MODEL'
    with pytest.raises(ValueError, match=env_name):
        generation.specification('prompt', provider, 'off')
    assert generation.specification('prompt', provider, 'on', model=frozen)['model'] == frozen
    monkeypatch.setenv(env_name, override)
    assert generation.specification('prompt', provider, 'off')['model'] == override
    assert generation.specification('prompt', provider, 'on', model='  ' + frozen + '  ')['model'] == frozen


@pytest.mark.parametrize('model', ['', '   '])
def test_explicit_blank_model_does_not_fall_back_to_environment(monkeypatch, model):
    monkeypatch.setenv('QWEN_MODEL', 'configured-qwen-fixture')
    with pytest.raises(ValueError):
        generation.specification('prompt', 'qwen', 'off', model=model)


def test_paired_manifest_version_tracks_requested_qwen_model(monkeypatch):
    monkeypatch.setenv('QWEN_MODEL', 'qwen3.7-flash')
    mode, api, version = improve.paired_settings('qwen', 'off')
    assert (mode, api['model'], version) == ('off', 'qwen3.7-flash', 'qwen3.7-flash-v2')
    monkeypatch.setenv('QWEN_MODEL', 'another-qwen-fixture')
    assert improve.paired_settings('qwen', 'on')[-1] == 'another-qwen-fixture-v2'
    monkeypatch.setenv('DEEPSEEK_MODEL', 'configured-deepseek-fixture')
    _, api, version = improve.paired_settings('deepseek', 'on')
    assert api['model'] == 'configured-deepseek-fixture' and version == 'thinking-384k-v2'


def write_audit_fixture(root, provider, mode, model):
    job = {'id': 'child', 'context': 'parent', 'arm': 'score'}
    manifest = {'jobs': [job], 'draws': 1, 'frozen_at': 1, 'mode': mode, 'api': {'model': model}}
    request = generation.specification('frozen prompt', provider, mode, model=model)
    request.update(status='valid', started_at=2, returned_model=model, finish_reason='stop',
                   reasoning_content='reasoning' if mode == 'on' else '', usage={'prompt_tokens': 10,
                       'completion_tokens': 20, 'total_tokens': 30})
    metrics = {setting: {metric: 0 for metric in ('score', 'cooperation', 'worst_score')}
               for setting in ('default', 'noise01', 'long')}
    write_json(root / 'COMPLETE.json', {})
    write_json(root / 'SELECTIONS_SEALED.json', {'rows': [{}, {}, {}]})
    write_json(root / 'contexts/parent.json', {'prompts': {'score': 'frozen prompt'}})
    write_json(root / 'requests_candidates/child.json', request)
    write_json(root / 'candidates/child.json', {'valid': True, 'child': None})
    write_json(root / 'holdout/parent.json', {'measured': metrics})
    write_json(root / 'holdout/child.json', {'deployed': metrics, 'delta': metrics,
                                          'fallback': {setting: False for setting in metrics}})
    return manifest


@pytest.mark.parametrize('provider,mode,model', [('qwen', 'off', 'qwen3.7-flash'),
                                               ('deepseek', 'on', 'deepseek-flash')])
def test_offline_audits_use_manifest_model_despite_environment(tmp_path, monkeypatch, provider, mode, model):
    manifest = write_audit_fixture(tmp_path, provider, mode, model)
    monkeypatch.setenv(provider.upper() + '_MODEL', 'unrelated-model')
    if provider == 'qwen':
        report = qwen_analysis.audit(tmp_path, manifest)
    else:
        monkeypatch.setattr(thinking_control_analysis, 'seal_selections', lambda *args, **kwargs: {'rows': [{}, {}, {}]})
        report = thinking_control_analysis.audit(tmp_path, manifest)
    assert report['issues'] == []
    assert report['requests'] == 1


def test_qwen_summary_records_manifest_model_and_rejects_mixed_pair(tmp_path, monkeypatch):
    for mode in ('off', 'on'):
        write_json(tmp_path / mode / 'manifest.json', {'api': {'model': 'qwen3.7-flash'}})
    monkeypatch.setattr(qwen_analysis, 'audit', lambda *args: pytest.fail('Normal analysis must not run optional audits'))
    report = {'raw': {arm: {'metrics': {'default/score': {'seed_values': values}}}
                      for arm, values in [('accurate', [.1, .2]), ('mismatched', [.0, .0])]}}
    monkeypatch.setattr(qwen_analysis, 'aggregate', lambda *args: report)
    result = qwen_analysis.analyze(tmp_path)
    assert result['model'] == 'qwen3.7-flash'
    assert all(set(payload) == {'result'} for payload in result['modes'].values())
    assert not list(tmp_path.rglob('AUDIT*.json'))
    write_json(tmp_path / 'on/manifest.json', {'api': {'model': 'qwen3.8-flash'}})
    with pytest.raises(ValueError, match='same model'):
        qwen_analysis.analyze(tmp_path)


def test_thinking_analysis_does_not_require_audit_or_saved_historical_summary(tmp_path, monkeypatch):
    arms, settings = ('accurate', 'mismatched'), ('default', 'noise01', 'long')
    write_json(tmp_path / 'manifest.json', {'arms': list(arms), 'seeds': [1, 2]})
    def metric(arm):
        return {'seed_values': [.1, .2] if arm == 'accurate' else [0., 0.]}
    result = {
        'raw': {arm: {'metrics': {setting + '/score': metric(arm) for setting in settings}} for arm in arms},
        'selected': {rule + '/' + arm: {'metrics': {setting: metric(arm) for setting in settings}}
                     for rule in ('S1', 'S2', 'S3') for arm in arms},
    }
    monkeypatch.setattr(thinking_control_analysis, 'audit',
                        lambda *args: pytest.fail('Normal analysis must not run optional audits'))
    monkeypatch.setattr(thinking_control_analysis, 'aggregate', lambda *args: result)
    output = thinking_control_analysis.analyze(tmp_path, tmp_path / 'source')
    assert output['thinking'] == result and output['historical'] == result
    assert 'audit' not in output
    assert not list(tmp_path.rglob('AUDIT*.json'))


def test_plot_labels_use_recorded_models_before_environment(monkeypatch):
    monkeypatch.setenv('QWEN_MODEL', 'environment-qwen')
    monkeypatch.setenv('DEEPSEEK_MODEL', 'environment-deepseek')
    manifests = {'deepseek_off': {'model': 'deepseek-flash'},
                 'deepseek_on': {'api': {'model': 'deepseek-flash'}},
                 'qwen_off': {'api': {'model': 'qwen3.7-flash'}},
                 'qwen_on': {'api': {'model': 'qwen3.7-flash'}}}
    assert plots.display_models(manifests) == {'DeepSeek': 'deepseek-flash', 'Qwen': 'qwen3.7-flash'}
    manifests['qwen_on']['api']['model'] = 'qwen3.8-flash'
    with pytest.raises(ValueError, match='same model'):
        plots.display_models(manifests)
    missing = {cell: {} for cell in manifests}
    assert plots.display_models(missing) == {'DeepSeek': 'environment-deepseek', 'Qwen': 'environment-qwen'}
    monkeypatch.delenv('QWEN_MODEL')
    monkeypatch.delenv('DEEPSEEK_MODEL')
    assert plots.display_models(missing) == plots.DEFAULT_DISPLAY_MODELS


def test_only_paper_archive_expands_the_recorded_deepseek_alias():
    manifests = {'deepseek_off': {'model': 'deepseek-flash'},
                 'deepseek_on': {'api': {'model': 'deepseek-flash'}},
                 'qwen_off': {'model': 'qwen3.8-flash'},
                 'qwen_on': {'model': 'qwen3.8-flash'}}
    assert plots.display_models(manifests)['DeepSeek'] == 'deepseek-flash'
    for name in ('deepseek_off', 'deepseek_on'):
        manifests[name]['archive_projection'] = {'date': '2026-10-05'}
    assert plots.display_models(manifests)['DeepSeek'] == 'deepseek-v4.1-flash'
    assert manifests['deepseek_off']['model'] == 'deepseek-flash'


@pytest.mark.parametrize('provider', ['deepseek', 'qwen'])
@pytest.mark.parametrize('mode', ['off', 'on'])
def test_qwen_physical_backend_uses_native_qwen_settings_but_keeps_logical_provider(provider, mode):
    spec = generation.specification('fixture', provider, mode, model='qwen3.7-flash')
    assert spec['provider'] == provider
    assert spec['model'] == 'qwen3.7-flash'
    assert spec['extra_body'] == {'enable_thinking': mode == 'on'}
    assert spec['max_tokens'] == generation.TOKEN_LIMITS['qwen', mode]
    assert spec['stream'] is True
