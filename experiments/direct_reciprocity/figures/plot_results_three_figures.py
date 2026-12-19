"""Render the two Results figures from frozen summaries, without inference.

Exports figure2/3 assets from the supplied analysis files.
"""
from __future__ import annotations
import argparse
import json
import os
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]
os.environ.setdefault('MPLCONFIGDIR', str(ROOT / 'tmp/results_figure_mplconfig'))
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import to_hex, to_rgb
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
import numpy as np
from .results_plot_style import save_figure, apply_style, panel_heading, panel_legend, shade_payoff_rows, BLUE, ORANGE, DARK, GREY, GREEN
from .plot_data import fit_axis, interval_values, draw_intervals, finite_values
INPUTS = {}
ORDER = ['DeepSeek/OFF', 'DeepSeek/ON', 'Qwen/OFF', 'Qwen/ON']
DEFAULT_DISPLAY_MODELS = {'DeepSeek': 'deepseek-v4.1-flash', 'Qwen': 'qwen3.8-flash'}
DISPLAY_MODELS = dict(DEFAULT_DISPLAY_MODELS)
SEEDS = []
ARMS = ['accurate', 'mismatched']
GAIN_CONDITIONS = ['mismatched', 'accurate', 'score']

def raw_tint(color):
    """Use the Fig. 3 condition color, mixed with 60% white, for Raw bars."""
    return to_hex(0.4 * np.asarray(to_rgb(color)) + 0.6)

GAIN_COLORS = {'mismatched': (raw_tint(ORANGE), ORANGE),
               'accurate': (raw_tint(BLUE), BLUE),
               'score': (raw_tint(GREEN), GREEN)}
GAIN_KEYS = [f'{stage}_{arm}' for arm in GAIN_CONDITIONS for stage in ['raw', 's3']]
WIDTH, HEIGHT = (175 / 25.4, 138 / 25.4)

def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def vector(report, stage, arm):
    if stage == 'raw':
        values = report['raw'][arm]['metrics']['default/score']['seed_values']
    else:
        values = report['selected']['S3/' + arm]['metrics']['default']['seed_values']
    result = np.asarray(values, dtype=float)
    assert result.ndim == 1 and result.size and np.isfinite(result).all()
    return result


def display_models(manifests):
    """Use recorded model identities and disambiguate aliases shared by providers."""
    labels = {}
    for provider, cells in [('DeepSeek', ('deepseek_off', 'deepseek_on')),
                            ('Qwen', ('qwen_off', 'qwen_on'))]:
        models = {manifests[cell].get('api', {}).get('model') or manifests[cell].get('model')
                  for cell in cells}
        models.discard(None)
        models.discard('')
        if len(models) > 1:
            raise ValueError(provider + ' OFF and ON manifests must use the same model')
        labels[provider] = (next(iter(models)) if models else
                            os.environ.get(provider.upper() + '_MODEL') or DEFAULT_DISPLAY_MODELS[provider])
    # Provider identity is an experiment factor, not the API model alias.
    # Identical configured aliases must not collapse the four logical groups.
    # The underlying model IDs remain recorded in each frozen manifest.
    if len(set(labels.values())) < len(labels):
        return {provider: provider for provider in labels}
    # Only the archived paper runs have a documented expansion of this API alias.
    if labels['DeepSeek'] == 'deepseek-flash' and all(
            manifests[cell].get('archive_projection') for cell in ('deepseek_off', 'deepseek_on')):
        labels['DeepSeek'] = DEFAULT_DISPLAY_MODELS['DeepSeek']
    return labels


def load(figure='all'):
    global SEEDS, DISPLAY_MODELS
    if figure == '3':
        return {}, {}, read(INPUTS['opponents']), read(INPUTS['behavior'])
    manifests = {mode: read(INPUTS[f'qwen_{mode}_manifest']) for mode in ('off', 'on')}
    SEEDS = manifests['off']['seeds']
    if not SEEDS or len(set(SEEDS)) != len(SEEDS) or manifests['on']['seeds'] != SEEDS:
        raise ValueError('Configurations must use the same nonempty ordered population seeds')
    all_manifests = {'qwen_' + mode: manifest for mode, manifest in manifests.items()}
    for name in ('deepseek_off', 'deepseek_on'):
        all_manifests[name] = read(INPUTS[name].parent / 'manifest.json')
        if all_manifests[name]['seeds'] != SEEDS:
            raise ValueError('DeepSeek and Qwen population seed orders differ')
    DISPLAY_MODELS = display_models(all_manifests)
    cross = read(INPUTS['cross_model'])['statistics']
    ds_off = read(INPUTS['deepseek_off'])
    ds_on = read(INPUTS['deepseek_on'])['thinking']
    reports = {'DeepSeek/OFF': ds_off, 'DeepSeek/ON': ds_on}
    pairs = {}
    for cell, report in [('DeepSeek/OFF', ds_off), ('DeepSeek/ON', ds_on)]:
        pairs[cell] = {stage: np.mean([vector(report, stage, arm) for arm in ARMS], axis=0)
                       for stage in ['raw', 'S3']}
    for mode in ['off', 'on']:
        report = read(INPUTS[f'qwen_{mode}_analysis'])['result']
        reports['Qwen/' + mode.upper()] = report
        pairs['Qwen/' + mode.upper()] = {stage: np.mean([vector(report, stage, arm) for arm in ARMS], axis=0) for stage in ['raw', 'S3']}
    for cell in ORDER:
        report = reports[cell]
        for arm in GAIN_CONDITIONS:
            for stage in ['raw', 's3']:
                metric = (report['raw'][arm]['metrics']['default/score'] if stage == 'raw'
                          else report['selected']['S3/' + arm]['metrics']['default'])
                key = f'{stage}_{arm}'
                cross[cell][key] = metric
    opponents = read(INPUTS['opponents']) if figure == 'all' else {}
    behavior = read(INPUTS['behavior']) if figure == 'all' else {}
    return (cross, pairs, opponents, behavior)

def clean(ax, direction='x', zero=True):
    ax.grid(axis=direction, color='#E8E8E8', linewidth=0.5, zorder=0)
    if zero:
        if direction == 'x':
            ax.axvline(0, color='#888888', linewidth=0.7, zorder=1)
        else:
            ax.axhline(0, color='#888888', linewidth=0.7, zorder=1)
    numeric_y = direction == 'y'
    ax.tick_params(axis='y', left=numeric_y, direction='out', pad=3.5 if numeric_y else 5)
    ax.spines['left'].set_visible(numeric_y)

def point_interval(ax, row, y, color, marker, key='ci95', fill=True):
    mean, (low, high) = (row['mean'], row[key])
    draw_intervals(ax, y, low, high, color=color, elinewidth=1, capsize=2, capthick=0.8, zorder=4)
    ax.plot(mean, y, marker=marker, color=color, markerfacecolor=color if fill else 'white',
            markeredgewidth=.9, markersize=4.6, zorder=4, linestyle='none')

def register_style(fig, headings, legend_specs):
    for _, ax, handles, labels, ncol in legend_specs:
        panel_legend(ax, handles, labels, ncol=ncol)
    fig._results_headings = headings
    fig._results_legend_specs = legend_specs


def figure2(cross, pairs):
    apply_style()
    fig = plt.figure(figsize=(WIDTH, HEIGHT), facecolor='white')
    # Keep the data areas level. Each legend sits above its own axes.
    bottom, height = 0.580, 0.235
    axa = fig.add_axes([0.105, bottom, 0.40, height])
    axb = fig.add_axes([0.72, bottom, 0.26, height])
    count = len(ORDER)
    axb.set_ylim(count - .5, -.5)
    axb.set_yticks(range(count), [f'{DISPLAY_MODELS[model]}\n{mode}' for model, mode in (cell.split('/') for cell in ORDER)])
    clean(axb)
    axb.spines['left'].set_visible(True)
    axb.tick_params(axis='y', left=True, pad=3.5)
    for key, offset in zip(GAIN_KEYS, [-0.325, -0.215, -0.055, 0.055, 0.215, 0.325]):
        stage, arm = key.split('_')
        color = GAIN_COLORS[arm][stage == 's3']
        rows = [cross[cell][key] for cell in ORDER]
        means = np.asarray([row['mean'] for row in rows])
        intervals = np.asarray([row['ci95'] for row in rows])
        positions = np.arange(count) + offset
        axa.bar(positions, means, width=0.10, color=color, zorder=3)
        draw_intervals(axa, positions, intervals[:, 0], intervals[:, 1], axis='y',
                       ecolor='black', elinewidth=.7, capsize=1, capthick=.7, zorder=4)
    for index, cell in enumerate(ORDER):
        point_interval(axb, cross[cell]['raw_accurate_minus_mismatched'], index, DARK, 'o')
    axa.set_xlim(-.55, count - .45)
    fit_axis(axa, interval_values([cross[cell][key] for cell in ORDER for key in GAIN_KEYS]),
             axis='y', include_zero=True, nbins=5)
    axa.set_xticks(range(count), [cell.split('/')[1] for cell in ORDER])
    for model, center in [('DeepSeek', 0.5), ('Qwen', 2.5)]:
        axa.text(center, -0.24, DISPLAY_MODELS[model], transform=axa.get_xaxis_transform(),
                 ha='center', va='top', fontsize=8.5)
    clean(axa, 'y')
    gain_label = 'Payoff gain vs parent'
    axa.set_ylabel(gain_label)
    contrasts = interval_values([cross[cell]['raw_accurate_minus_mismatched'] for cell in ORDER])
    extent = np.max(np.abs(contrasts))
    fit_axis(axb, [-extent, extent])
    axb.set_xlabel('Raw Accurate − Mismatched', labelpad=6)
    headings = [panel_heading(fig, 'a', 'Three information conditions', 0.025, 0.947),
                panel_heading(fig, 'b', 'Correct report matching', 0.535, 0.947),
                panel_heading(fig, 'c', 'Same-pool selection', 0.025, 0.450)]
    lefts = [0.165, 0.3775, 0.59, 0.8025]
    pair_values = np.concatenate([finite_values(row[stage]) for row in pairs.values() for stage in ('raw', 'S3')])
    for i, (cell, left) in enumerate(zip(ORDER, lefts)):
        ax = fig.add_axes([left, 0.065, 0.1775, 0.260])
        row = pairs[cell]
        for raw, s3 in zip(row['raw'], row['S3']):
            ax.plot([0, 1], [raw, s3], color='#C1C1C1', linewidth=0.65, alpha=0.8, zorder=2)
        means = [float(row['raw'].mean()), float(row['S3'].mean())]
        ax.plot([0], [means[0]], marker='o', color=GREY, markerfacecolor='white', markersize=6, zorder=5)
        ax.plot([1], [means[1]], marker='s', color=DARK, markersize=5.5, zorder=5)
        ax.set_xlim(-0.22, 1.22)
        fit_axis(ax, pair_values, axis='y', include_zero=True, nbins=8, headroom=.04)
        ax.set_xticks([0, 1], ['Raw', 'S3'])
        if i == 0:
            ax.set_ylabel(gain_label)
        else:
            ax.tick_params(labelleft=False)
        clean(ax, 'y')
        model, mode = cell.split('/')
        ax.set_title(f'{DISPLAY_MODELS[model]}\n{mode}', fontsize=9, pad=5)
    a_legend_ax = fig.add_axes([0.105, 0.825, 0.40, 0.112], frameon=False)
    b_legend_ax = fig.add_axes([0.72, 0.835, 0.26, 0.065], frameon=False)
    c_legend_ax = fig.add_axes([0.105, 0.395, 0.875, 0.050], frameon=False)
    for legend_ax in (a_legend_ax, b_legend_ax, c_legend_ax):
        legend_ax.set_axis_off()
        legend_ax.set_xticks([])
        legend_ax.set_yticks([])
    register_style(fig, headings, [
        ('a', a_legend_ax,
         [Patch(facecolor=GAIN_COLORS[arm][index]) for index in range(2) for arm in GAIN_CONDITIONS],
         [f'{stage}-{arm.capitalize()}' for stage in ['Raw', 'S3'] for arm in GAIN_CONDITIONS], 2),
        ('b', b_legend_ax, [Line2D([], [], color=DARK, marker='o', lw=0)],
         ['Mean contrast'], 1),
        ('c', c_legend_ax, [Line2D([], [], color=GREY, marker='o', markerfacecolor='white', lw=0),
                          Line2D([], [], color=DARK, marker='s', lw=0),
                          Line2D([], [], color='#C1C1C1', lw=.65)],
         ['Raw mean', 'S3 mean', 'Population pair'], 3),
    ])
    # Tick precision depends on the new sample. Keep the rotated y-label
    # inside the fixed manuscript canvas without changing the data limits.
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    label_left = axa.yaxis.label.get_window_extent(renderer).x0
    clearance = fig.bbox.x0 + .015 * fig.bbox.width
    shift = max(0., (clearance - label_left) / fig.bbox.width)
    if shift:
        position = axa.get_position()
        axa.set_position([position.x0 + shift, position.y0,
                          position.width - shift, position.height])
    return fig

def figure3(opponents, behavior):
    apply_style()
    fig = plt.figure(figsize=(WIDTH, 130 / 25.4), facecolor='white')
    headings = []
    legend_specs = []
    families = opponents['families']
    names = {'recovery': 'Recovery', 'exploitation': 'Exploitation',
             'random': 'Random', 'memory': 'Memory-one'}
    family_names = [names.get(family, family.replace('_', ' ').capitalize()) for family in families]
    ypos = list(reversed(range(len(families))))
    payoff_values = interval_values([
        opponents['configs'][config]['summaries'][stage][arm][family]
        for config in ('non_thinking', 'thinking') for stage in ('raw', 'S3')
        for arm in ARMS for family in families], 'ci95_exploratory_unadjusted')
    payoff_columns = [('non_thinking', 'OFF', 0.135), ('thinking', 'ON', 0.395)]
    payoff_width = 0.235
    payoff_left = payoff_columns[0][2]
    payoff_span = payoff_columns[-1][2] + payoff_width - payoff_left
    legend_height = 0.055
    for panel, stage, bottom, heading_y, title in [
        ('a', 'raw', 0.59, 0.96, 'Raw candidates'),
        ('b', 'S3', 0.09, 0.48, 'S3 outputs'),
    ]:
        legend_bottom = heading_y - legend_height
        # Leave the same space for the Thinking titles in both rows.
        plot_top = legend_bottom - 0.060
        # Separate thinking modes into aligned columns, leaving only four
        # opponent-family rows in each plotting area.
        for column, (config, mode, left) in enumerate(payoff_columns):
            ax = fig.add_axes([left, bottom, payoff_width, plot_top - bottom])
            shade_payoff_rows(ax, ypos)
            for j, family in enumerate(families):
                y = ypos[j]
                for arm, color, marker, offset in [('accurate', BLUE, 'o', 0.26), ('mismatched', ORANGE, 's', -0.26)]:
                    row = opponents['configs'][config]['summaries'][stage][arm][family]
                    point_interval(ax, row, y + offset, color, marker, 'ci95_exploratory_unadjusted')
            ax.set_yticks(ypos, family_names if column == 0 else [])
            ax.set_ylim(-.6, len(families) - .4)
            fit_axis(ax, payoff_values, include_zero=True)
            clean(ax)
            ax.spines['left'].set_visible(True)
            ax.set_title(f'Thinking {mode}', fontsize=9, pad=3)
            ax.set_xlabel('Payoff')
        headings.append(panel_heading(fig, panel, title, 0.03, heading_y))
        legend_ax = fig.add_axes([payoff_left, legend_bottom, payoff_span, legend_height],
                                 frameon=False)
        legend_ax.set_axis_off()
        legend_specs.append((panel, legend_ax,
            [Line2D([], [], color=BLUE, marker='o', lw=0),
             Line2D([], [], color=ORANGE, marker='s', lw=0)],
            ['Accurate', 'Mismatched'], 2))
    behavior_left, behavior_width = 0.70, 0.275
    for panel, metric, bottom, heading_y, title, ylabel in [
        ('c', 'defection_exposure', 0.59, 0.96, 'Unilateral cooperation', 'Late unilateral cooperation (%)'),
        ('d', 'recovery_rounds', 0.09, 0.48, 'Capped recovery time', 'Capped recovery time (rounds)'),
    ]:
        legend_bottom = heading_y - legend_height
        plot_top = legend_bottom - 0.020
        ax = fig.add_axes([behavior_left, bottom, behavior_width, plot_top - bottom])
        key = 'controlled/pooled/' + metric
        scale = 100 if metric == 'defection_exposure' else 1
        baseline = behavior['configs']['non_thinking']['summaries'][key]['parent']
        pm, (plo, phi) = (baseline['mean'] * scale, np.asarray(baseline['ci95_exploratory']) * scale)
        for config, offset, marker, ls in [('non_thinking', -0.045, 'o', '-'), ('thinking', 0.045, '^', '--')]:
            summaries = behavior['configs'][config]['summaries'][key]
            rows = [summaries['raw'], summaries['S3']]
            x = np.asarray([1, 2]) + offset
            means = np.asarray([row['mean'] for row in rows]) * scale
            intervals = np.asarray([row['ci95_exploratory'] for row in rows]) * scale
            ax.plot([0, *x], [pm, *means], color=DARK, linestyle=ls, linewidth=1, zorder=2)
            draw_intervals(ax, x, intervals[:, 0], intervals[:, 1], axis='y', color=DARK,
                           capsize=2, capthick=.8, elinewidth=1, zorder=4)
            ax.plot(x, means, linestyle='none', marker=marker, color=DARK,
                    markerfacecolor=DARK if config == 'non_thinking' else 'white', markersize=4.7, zorder=4)
        draw_intervals(ax, [0], [plo], [phi], axis='y', color=DARK, capsize=2, elinewidth=1, zorder=5)
        ax.plot([0], [pm], linestyle='none', marker='s', color=DARK, markerfacecolor='#A0A0A0', markersize=4.8, zorder=5)
        ax.set_xticks([0, 1, 2], ['Shared\nparent', 'Raw', 'S3'])
        ax.set_xlim(-0.22, 2.22)
        values = interval_values([behavior['configs'][config]['summaries'][key][stage]
                                  for config in ('non_thinking', 'thinking')
                                  for stage in ('parent', 'raw', 'S3')], 'ci95_exploratory') * scale
        fit_axis(ax, values, axis='y', nonnegative=True, headroom=.12, nbins=5)
        ax.set_ylabel(ylabel)
        clean(ax, 'y', zero=False)
        headings.append(panel_heading(fig, panel, title, 0.68, heading_y))
        legend_ax = fig.add_axes([behavior_left, legend_bottom, behavior_width, legend_height],
                                 frameon=False)
        legend_ax.set_axis_off()
        legend_specs.append((panel, legend_ax,
            [Line2D([], [], color=DARK, marker='o', lw=1, linestyle='-'),
             Line2D([], [], color=DARK, marker='^', markerfacecolor='white', lw=1, linestyle='--'),
             Line2D([], [], color=DARK, marker='s', markerfacecolor='#A0A0A0', lw=0)],
            ['OFF', 'ON', 'Parent'], 3))
    register_style(fig, headings, legend_specs)
    return fig

def save(fig, directory, stem):
    result = save_figure(fig, stem, directory, dpi=300)
    plt.close(fig)
    return result

def main():
    global INPUTS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--cross-model', type=Path)
    parser.add_argument('--deepseek-off', type=Path)
    parser.add_argument('--deepseek-on', type=Path)
    parser.add_argument('--qwen-off-manifest', type=Path)
    parser.add_argument('--qwen-off-analysis', type=Path)
    parser.add_argument('--qwen-on-manifest', type=Path)
    parser.add_argument('--qwen-on-analysis', type=Path)
    parser.add_argument('--opponent-profiles', type=Path)
    parser.add_argument('--behavior-analysis', type=Path)
    parser.add_argument('--figure', choices=['all', '2', '3'], default='all',
                        help='Render a single figure without rewriting the other figure assets.')
    args = parser.parse_args()
    paths = {
        'cross_model': args.cross_model,
        'deepseek_off': args.deepseek_off,
        'deepseek_on': args.deepseek_on,
        'qwen_off_manifest': args.qwen_off_manifest,
        'qwen_off_analysis': args.qwen_off_analysis,
        'qwen_on_manifest': args.qwen_on_manifest,
        'qwen_on_analysis': args.qwen_on_analysis,
        'opponents': args.opponent_profiles,
        'behavior': args.behavior_analysis,
    }
    required = (list(paths) if args.figure == 'all' else
                ['opponents', 'behavior'] if args.figure == '3' else
                [name for name in paths if name not in ('opponents', 'behavior')])
    missing = [name for name in required if paths[name] is None]
    if missing:
        parser.error('Missing figure inputs: ' + ', '.join(missing))
    INPUTS = {name: path.resolve() for name, path in paths.items() if path is not None}
    output = args.output_dir.resolve()
    cross, pairs, opponents, behavior = load(args.figure)
    exports = {}
    if args.figure in ['all', '2']:
        exports['figure2'] = save(figure2(cross, pairs), output, 'fig2')
    if args.figure in ['all', '3']:
        exports['figure3'] = save(figure3(opponents, behavior), output, 'fig3')
    print(json.dumps(exports, ensure_ascii=False, indent=2))
if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    main()
