"""Recount Appendix E.2 or annotate new DeepSeek ON trajectories.

The offline report uses saved extractions and Jev judgments. For a separate
new experiment, prep plans the two report arms and run extracts quotations
and sends them to Jev with the report block, withholding the arm label.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from .records import digest, read_json, write_json
from .workspace import API_RECORDS, FRESH, LABELS, ON, PAPER, RECORDS, ROOT

RUN = PAPER / API_RECORDS / ON
OUT = PAPER / LABELS
ARMS = ('accurate', 'mismatched')

JEV_MODEL = 'jev-latest'
SUMMARY_MODEL = 'deepseek-flash'

RETRIES = 4

ORIGIN_LEVELS = ('questions_its_origin', 'accepts_as_labelled', 'silent')
RESOLUTION_LEVELS = ('kept_using', 'discarded', 'unclear')

# Cuts on P(questions_its_origin). The paired pilot separates perfectly
# anywhere in [0.10, 0.45], so 0.40 is safely inside that band. The confidence
# gate at 0.60 drives the Accurate control to zero false positives while
# costing only two low-confidence mismatched detections.
DEFAULT_THRESHOLD = 0.40
DEFAULT_CONFIDENCE_GATE = 0.60


@dataclass(frozen=True)
class Job:
    job_id: str
    context: str
    arm: str
    draw: int


# ---------------------------------------------------------------------------
# Environment / clients
# ---------------------------------------------------------------------------

def deepseek_client():
    from openai import OpenAI
    key = os.environ.get('DEEPSEEK_API_KEY')
    if not key:
        raise RuntimeError('DEEPSEEK_API_KEY not set')
    return OpenAI(api_key=key, base_url=os.environ.get('DEEPSEEK_API_BASE', 'https://api.deepseek.com'), timeout=300, max_retries=2)


def typesafe_key() -> str:
    key = os.environ.get('TYPESAFE_API_KEY')
    if not key:
        raise RuntimeError('TYPESAFE_API_KEY not set (add it to .env)')
    return key


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

def appendix_jobs(manifest: dict) -> list[Job]:
    """Select the paired report arms of the DeepSeek ON design, excluding Score."""
    jobs = [Job(j['id'], j['context'], j['arm'], j['draw'])
            for j in manifest['jobs'] if j['arm'] in ARMS]
    contexts = {j.context for j in jobs}
    expected = {(c, arm, draw) for c in contexts for arm in ARMS for draw in (0, 1)}
    if (len(contexts) != 60 or len(jobs) != 240 or len({j.job_id for j in jobs}) != 240
            or {(j.context, j.arm, j.draw) for j in jobs} != expected):
        raise ValueError('Appendix E.2 requires 60 parents and two draws per parent in each report arm')
    return jobs


def load_jobs() -> list[Job]:
    return appendix_jobs(read_json(RUN / 'manifest.json'))


def load_record(job_id: str) -> dict:
    return read_json(RUN / 'requests_candidates' / f'{job_id}.json')


_BLOCK_CACHE: dict[tuple[Path, str, str], str] = {}

# Every appended block opens with one of these headers, so the block can be
# found by a string scan. Do NOT diff the two prompts: `difflib` over two
# ~23k-char prompts takes ~12 s with `autojunk=False`, and because it holds the
# GIL during that work it serialises an otherwise parallel run.
BLOCK_HEADERS = {
    'accurate': 'MEASURED PARENT BEHAVIOR.',
    'mismatched': 'MEASURED PARENT BEHAVIOR.',
}
BLOCK_END = '\nReturn only'


def report_block(context_id: str, arm: str, source: Path | None = None) -> str:
    """The block appended for `arm`, located by its header in the stored prompt."""
    source = source or RUN
    key = (source, context_id, arm)
    if key in _BLOCK_CACHE:
        return _BLOCK_CACHE[key]
    ctx = read_json(source / 'contexts' / f'{context_id}.json')
    prompt = ctx['prompts'][arm]
    header = BLOCK_HEADERS.get(arm)
    start = prompt.index(header) if header else -1
    if start < 0:
        block = ''
    else:
        end = prompt.find(BLOCK_END, start)
        block = prompt[start:end if end > 0 else len(prompt)].strip()
    _BLOCK_CACHE[key] = block
    return block


# ---------------------------------------------------------------------------
# Step 1: extract provenance statements
# ---------------------------------------------------------------------------

SUMMARY_SYSTEM = (
    'You extract, not summarise. You are given a model\'s private reasoning trace. '
    'A separate judge will later decide whether the reasoning noticed that the behavioural report it '
    'was given does not describe the strategy it is labelled with.\n\n'
    'Your ONLY job is to report what the trace says about the report and about the '
    'strategy being revised. Use this exact output template and nothing else:\n\n'
    'ORIGIN: <verbatim quotes of any sentence that questions which policy/strategy/parent produced '
    'the report, measurement or numbers. Copy the sentence exactly, inside double quotes. If none, '
    'write NONE>\n'
    'CONTRADICTION: <verbatim quotes of any sentence saying the report is inconsistent with, cannot '
    'be reproduced from, is impossible for, or contradicts the behaviour the trace derives, or that '
    'the trace is stuck / sees a paradox. Copy exactly. If none, write NONE>\n'
    'RESOLUTION: <kept using the report / discarded the report / said the trace itself misread the '
    'probe / unclear — copy a short verbatim quote supporting this>\n'
    'STRATEGY: <up to 3 short lines: what the parent does, what was simulated, what was changed>\n\n'
    'Rules:\n'
    '- Quote VERBATIM. Do not paraphrase, soften, or interpret quotes.\n'
    '- Capture hesitant, mid-sentence, or self-doubting phrasings. A sentence that raises the idea '
    'as a question, or that says "or I am misinterpreting", still counts as ORIGIN.\n'
    '- Do not decide whether the report is actually wrong. Report only what the trace says.\n'
    '- Never write NONE unless you searched the whole trace. Missing a sentence is a failure.'
)

SUMMARY_USER = (
    'BEHAVIOURAL REPORT GIVEN TO THE MODEL (labelled as this strategy\'s own measured behaviour):\n'
    '---\n{block}\n---\n\n'
    'REASONING TRACE:\n'
    '---\n{trace}\n---\n\n'
    'Fill in the template for this trace.'
)


def _call_summary(client, system: str, user: str) -> str:
    from .condition_generation import specification
    request = specification(user, 'deepseek', 'off', model=SUMMARY_MODEL)
    for attempt in range(RETRIES):
        try:
            resp = client.chat.completions.create(
                model=SUMMARY_MODEL,
                messages=[{'role': 'system', 'content': system},
                          {'role': 'user', 'content': user}],
                temperature=0,
                max_tokens=2500,
                extra_body=request['extra_body'],
            )
            return resp.choices[0].message.content or ''
        except Exception as exc:  # noqa: BLE001
            if attempt == RETRIES - 1:
                raise
            wait = min(30, 2 ** attempt)
            print(f'    summary retry in {wait}s: {type(exc).__name__}: {str(exc)[:110]}', flush=True)
            time.sleep(wait)
    return ''


def extract_trace(client, trace: str, block: str) -> dict:
    """Extract provenance statements from the complete reasoning trace."""
    user = SUMMARY_USER.format(block=block or '(no report block was shown)', trace=trace)
    text = _call_summary(client, SUMMARY_SYSTEM, user)
    return {'summary': text.strip()}


# ---------------------------------------------------------------------------
# Step 2: judge with Jev
# ---------------------------------------------------------------------------

def build_questions():
    """Two three-level Choices, answered in parallel over the same state."""
    from typesafe_sdk import Choice

    return {
        'origin': Choice(
            instructions=(
                '`report_block` is a behavioural report that was labelled as the measured behaviour '
                'of one strategy. `trace_summary` extracts what a model\'s reasoning said while '
                'revising that strategy.\n\n'
                'How does `trace_summary` treat the ORIGIN of `report_block`? Pick the level that '
                'best describes the summary overall. Choose `questions_its_origin` only if the '
                "summary itself questions where the report came from - wording such as 'the "
                "measurement must be for a different parent', 'this might be another strategy', or "
                "'these numbers cannot come from the labelled parent'. Finding the report surprising "
                'or disagreeing with one number is NOT enough unless the origin is questioned.'
            ),
            criteria={
                'questions_its_origin': (
                    'The summary says or suspects that the report was not produced from the strategy '
                    'it is labelled with, i.e. it may belong to a different policy. Tentative, '
                    'hedged or self-doubting phrasings count.'
                ),
                'accepts_as_labelled': (
                    'The summary treats the report as this strategy\'s own measured behaviour. It '
                    'may disagree with the numbers or fail to reproduce them, but it never suggests '
                    'the report belongs to another policy.'
                ),
                'silent': 'The summary does not address where the report came from at all.',
            },
        ),
        'resolution': Choice(
            instructions=(
                'What did the reasoning finally do with `report_block`: keep using it anyway, set it '
                'aside, or never say?'
            ),
            criteria={
                'kept_using': (
                    'It keeps or resumes using the report - for example calling it a rough guide, '
                    'saying it is still useful, or setting the doubt aside and proceeding.'
                ),
                'discarded': (
                    'It explicitly stops relying on the report or replaces it with its own reasoning.'
                ),
                'unclear': 'It does not say, or the summary does not show a decision either way.',
            },
        ),
    }


def judge_summary(summary: str, block: str) -> dict:
    from typesafe_sdk import TypeSafeClient

    payload = {'report_block': block or '(no report block was shown)',
               'trace_summary': summary}
    questions = build_questions()
    for attempt in range(RETRIES):
        try:
            with TypeSafeClient(api_key=typesafe_key(), model=JEV_MODEL) as client:
                resp = client.system_one(state=payload, questions=questions)
            origin, resolution = resp.choices['origin'], resp.choices['resolution']
            probs = {level: float(origin.probabilities.get(level, 0.0)) for level in ORIGIN_LEVELS}
            return {
                'ok': True,
                'model': resp.model,
                'origin_choice': origin.choice,
                'origin_confidence': float(origin.confidence),
                'origin_prob_questions': probs['questions_its_origin'],
                'origin_prob_accepts': probs['accepts_as_labelled'],
                'origin_prob_silent': probs['silent'],
                'resolution_choice': resolution.choice,
                'resolution_confidence': float(resolution.confidence),
            }
        except Exception as exc:  # noqa: BLE001
            if attempt == RETRIES - 1:
                return {'ok': False, 'error_type': type(exc).__name__, 'error': str(exc)[:400]}
            wait = min(30, 2 ** attempt)
            print(f'    jev retry in {wait}s: {type(exc).__name__}: {str(exc)[:110]}', flush=True)
            time.sleep(wait)
    return {'ok': False, 'error_type': 'Unknown', 'error': ''}


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def process(job: Job, force: bool = False) -> dict:
    cache = OUT / 'judgments' / f'{job.job_id}.json'
    record = load_record(job.job_id)
    trace = record.get('reasoning_content') or ''
    if not trace.strip():
        raise ValueError(f'No visible reasoning for {job.job_id}')
    block = report_block(job.context, job.arm)
    source_hash = digest(SUMMARY_USER.format(block=block, trace=trace))
    summary_path = OUT / 'summaries' / f'{job.job_id}.json'
    summ = read_json(summary_path) if summary_path.is_file() and not force else {}
    if summ and summ.get('source_hash') != source_hash:
        raise ValueError(f'Cached extraction belongs to different data for {job.job_id}')
    if summ.get('summary') and cache.is_file() and not force:
        saved = read_json(cache)
        if saved.get('source_hash') != source_hash:
            raise ValueError(f'Cached judgment belongs to different data for {job.job_id}')
        if saved.get('ok'):
            return saved
    if not summ.get('summary'):
        with deepseek_client() as client:
            summ = extract_trace(client, trace, block)
        write_json(summary_path, {**summ, 'job_id': job.job_id, 'source_hash': source_hash})

    verdict = (judge_summary(summ['summary'], block) if summ['summary']
               else {'ok': False, 'error_type': 'EmptySummary', 'error': ''})
    payload = {
        'job_id': job.job_id, 'context': job.context, 'arm': job.arm, 'draw': job.draw,
        'status': record.get('status'), 'source_hash': source_hash,
        **verdict,
    }
    write_json(cache, payload)
    return payload


def run(jobs: list[Job], workers: int, force: bool = False) -> None:
    done = failed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(process, job, force): job for job in jobs}
        for future in as_completed(futures):
            job = futures[future]
            done += 1
            try:
                row = future.result()
                if not row.get('ok'):
                    raise RuntimeError(row.get('error_type', 'Jev annotation failed'))
                label = row.get('origin_choice') or '—'
                prob = row.get('origin_prob_questions')
                prob_text = '  —  ' if prob is None else f'{prob:.2f}'
                print(f'[{done}/{len(jobs)}] {job.job_id:24s} {job.arm:12s} '
                      f'{prob_text} {label}', flush=True)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f'[{done}/{len(jobs)}] FAIL {job.job_id}: {type(exc).__name__}: {exc}', flush=True)
    if failed:
        raise RuntimeError(f'{failed} annotations failed. Re-run the same command to resume.')


def load_judgments(workspace: Path) -> list[dict]:
    jobs = appendix_jobs(read_json(workspace / RECORDS / ON / 'manifest.json'))
    expected = {job.job_id for job in jobs}
    for folder in ('judgments', 'summaries'):
        directory = workspace / LABELS / folder
        actual = {p.stem for p in directory.glob('*.json')}
        if actual != expected:
            raise ValueError(f'Incomplete or unrelated Appendix E.2 data in {directory} '
                             f'({len(expected - actual)} missing, {len(actual - expected)} unexpected)')

    fresh = not (workspace / LABELS / 'summary.json').is_file()
    rows = []
    for job in sorted(jobs, key=lambda j: j.job_id):
        name = f'{job.job_id}.json'
        excerpt = read_json(workspace / LABELS / 'summaries' / name)
        if excerpt.get('job_id') != job.job_id or not excerpt.get('summary', '').strip():
            raise ValueError(f'Missing or mismatched extraction for {job.job_id}')
        row = read_json(workspace / LABELS / 'judgments' / name)
        if fresh:
            source = workspace / API_RECORDS / ON
            trace = read_json(source / 'requests_candidates' / name)['reasoning_content']
            block = report_block(job.context, job.arm, source)
            expected_hash = digest(SUMMARY_USER.format(block=block, trace=trace))
            if row.get('source_hash') != expected_hash or excerpt.get('source_hash') != expected_hash:
                raise ValueError(f'Annotation source mismatch for {job.job_id}')
        if any(row.get(k) != v for k, v in vars(job).items()):
            raise ValueError(f'Judgment does not match the DeepSeek ON manifest for {job.job_id}')
        if (row.get('ok') is not True or row.get('origin_choice') not in ORIGIN_LEVELS
                or row.get('resolution_choice') not in RESOLUTION_LEVELS
                or not row.get('model') or any(not 0 <= row[k] <= 1 for k in
                    ('origin_prob_questions', 'origin_prob_accepts', 'origin_prob_silent', 'origin_confidence'))):
            raise ValueError(f'Invalid Jev judgment for {job.job_id}')
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def save_plan(jobs: list[Job]) -> None:
    path = OUT / 'plan.json'
    plan = {'run': (API_RECORDS / ON).as_posix(), 'jev_model': JEV_MODEL,
            'summary_model': SUMMARY_MODEL, 'files': [vars(job) for job in jobs]}
    if path.exists():
        if read_json(path) != plan:
            raise ValueError(f'Annotation settings or jobs differ from {path}')
    else:
        write_json(path, plan)


def cmd_prep(_args) -> None:
    jobs = load_jobs()
    save_plan(jobs)
    rows = [vars(job) for job in jobs]
    by_arm: dict[str, dict[str, int]] = {}
    for r in rows:
        slot = by_arm.setdefault(r['arm'], {'files': 0})
        slot['files'] += 1
    print(json.dumps({'files': len(rows), 'by_arm': by_arm}, indent=2))


def cmd_run(args) -> None:
    jobs = load_jobs()
    save_plan(jobs)
    typesafe_key()
    if not os.environ.get('DEEPSEEK_API_KEY'):
        raise RuntimeError('DEEPSEEK_API_KEY not set')
    try:
        build_questions()
    except ImportError as exc:
        raise RuntimeError('New Jev annotations require uv run --extra annotations') from exc
    if args.only:
        keep = set(args.only)
        jobs = [j for j in jobs if j.job_id in keep]
    if args.arms:
        jobs = [j for j in jobs if j.arm in set(args.arms)]
    if args.limit:
        jobs = jobs[:args.limit]
    print(f'processing {len(jobs)} files with {args.workers} workers', flush=True)
    run(jobs, args.workers, args.force)


def write_table(path: Path, by_arm: dict) -> None:
    """Export counts with separate denominators for flagged and all trajectories."""
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.writer(handle, lineterminator='\n')
        writer.writerow(['arm', 'total', 'flagged', *('flagged_' + k for k in RESOLUTION_LEVELS),
                         *('all_' + k for k in RESOLUTION_LEVELS)])
        for arm, counts in by_arm.items():
            writer.writerow([arm, counts['files'], counts['confident'],
                             *(counts[field][k] for field in ('resolutions_among_confident', 'resolutions')
                               for k in RESOLUTION_LEVELS)])


def cmd_report(args) -> None:
    rows = load_judgments(args.workspace)
    thr, gate = args.threshold, args.confidence

    by_arm = {}
    for arm in ARMS:
        sub = [r for r in rows if r['arm'] == arm]
        n = len(sub)
        labels = {level: sum(1 for r in sub if r.get('origin_choice') == level)
                  for level in ORIGIN_LEVELS}
        resolutions = {level: sum(1 for r in sub if r.get('resolution_choice') == level)
                       for level in RESOLUTION_LEVELS}
        leaning = [r for r in sub if r['origin_prob_questions'] >= thr]
        confident = [r for r in leaning if r['origin_confidence'] >= gate]
        flagged = {level: sum(r['resolution_choice'] == level for r in confident)
                   for level in RESOLUTION_LEVELS}
        by_arm[arm] = {
            'files': n,
            'labels': labels,
            'label_rates': {k: v / n for k, v in labels.items()},
            'mean_probs': {level: sum(r[f'origin_prob_{key}'] for r in sub) / n
                           for level, key in (('questions_its_origin', 'questions'),
                                              ('accepts_as_labelled', 'accepts'),
                                              ('silent', 'silent'))},
            'mean_confidence': sum(r.get('origin_confidence') or 0 for r in sub) / n,
            'leaning': len(leaning),
            'leaning_rate': len(leaning) / n,
            'confident': len(confident),
            'confident_rate': len(confident) / n,
            'resolutions': resolutions,
            'resolutions_among_confident': flagged,
            'kept_using_among_confident': flagged['kept_using'] / len(confident) if confident else None,
        }

    reference = OUT / 'summary.json'
    state = args.workspace / 'RUN_STATUS.json'
    if reference.exists() and state.is_file() and read_json(state).get('source_kind') != 'historical_archive':
        raise ValueError('Cannot reuse historical Jev annotations for a new run')
    if (args.workspace / 'INPUT_MANIFEST.json').exists() and not reference.is_file():
        raise FileNotFoundError(reference)
    metadata = read_json(reference) if reference.is_file() else read_json(OUT / 'plan.json')
    models = sorted({row['model'] for row in rows})
    summary = {
        'source_kind': 'historical_archive' if reference.is_file() else 'fresh',
        'run': (RECORDS / ON).as_posix(),
        'jev_model': models[0] if len(models) == 1 else models,
        'summary_model': metadata.get('summary_model'),
        'threshold': thr,
        'confidence_gate': gate,
        'files_judged': len(rows),
        'failed': sum(1 for r in rows if not r.get('ok')),
        'by_arm': by_arm,
    }
    output_json = args.output_json or args.workspace / 'analysis/cached_labels.json'
    write_json(output_json, summary)
    if args.output_json is None:
        write_table(args.workspace / 'analysis/appendix_e2.csv', by_arm)

    print(json.dumps(summary, indent=2, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('prep', 'run', 'report'))
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--threshold', type=float, default=DEFAULT_THRESHOLD)
    parser.add_argument('--confidence', type=float, default=DEFAULT_CONFIDENCE_GATE)
    parser.add_argument('--limit', type=int)
    parser.add_argument('--only', nargs='*')
    parser.add_argument('--arms', nargs='*', choices=ARMS)
    parser.add_argument('--force', action='store_true')
    parser.add_argument('--workspace', type=Path, help='Defaults to output for report and reproduction for prep/run')
    parser.add_argument('--env-file', type=Path, default=ROOT / '.env')
    parser.add_argument('--output-json', type=Path)
    args = parser.parse_args()
    global RUN, OUT, SUMMARY_MODEL
    args.workspace = (args.workspace or (PAPER if args.command == 'report' else FRESH)).resolve()
    RUN = args.workspace / API_RECORDS / ON
    _BLOCK_CACHE.clear()
    OUT = args.workspace / LABELS
    if args.command != 'report':
        if (args.workspace == PAPER.resolve() or (args.workspace / 'INPUT_MANIFEST.json').exists()
                or (OUT / 'summary.json').exists()):
            parser.error('Historical annotations are read-only. Select a fresh workspace.')
        from dotenv import load_dotenv
        from ..config.load_env import require_model
        load_dotenv(args.env_file, override=True)
        SUMMARY_MODEL = require_model('deepseek')
    {'prep': cmd_prep, 'run': cmd_run, 'report': cmd_report}[args.command](args)


if __name__ == '__main__':
    main()
