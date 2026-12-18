"""Durable LLM request records and resumable generation-level experiments."""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import time

from .core import Config, Policy, evaluate, ranking, update_archive, versus, match
from .baselines import TRAIN, TEST
from .diagnostics import population_behavior
from .records import (read_json, write_json, initial_identity, request_budget,
                                             configure_run, cached_request, begin_request)
from .reuse import reuse_initial
from .workspace import API_RECORDS, FRESH
from .selection import selection_plan
from .prompts import build_prompt
from ..config.load_env import get_api_key, get_base_url, api_environment, require_model


def validate(record, identity, cfg):
    """Reuse terminal outcomes or validate a newly received program against TRAIN."""
    if record['status'] == 'invalid':
        return None
    if not record.get('content') or record.get('finish_reason') == 'length':
        record.update(status='invalid', validation_error='Missing or truncated program output',
                      error_kind='incomplete_response')
        return None
    code = record['content']
    if code.strip().startswith('```'):
        lines = code.strip().splitlines()
        if lines[-1].strip() == '```':
            code = '\n'.join(lines[1:-1])
    policy = Policy(identity, code)
    if record['status'] == 'valid':
        return policy
    try:
        policy.compile()
        for opponent in TRAIN:
            match(policy, opponent, replace(cfg, repeats=1), 12345)
    except Exception as exc:
        record.update(status='invalid', validation_error=f'{type(exc).__name__}: {exc}')
        return None
    record.update(status='valid')
    return policy


class Generator:
    def __init__(self, directory, provider, model, temperature):
        self.directory = Path(directory)
        self.provider,self.model,self.temperature = provider,model,temperature
        self.client = None

    def generate(self, request_id, prompt, cfg):
        path = self.directory/(request_id+'.json')
        # The logical provider can point to a different physical model.
        # Initialization uses the same native OFF setting as candidate generation,
        # but remains a non-streaming request for backward-compatible records.
        from .condition_generation import (_archive_failed_request, is_recoverable_billing_error,
                                           provider_failure_metadata, transport_diagnostics,
                                           specification as request_specification)
        if self.provider in ('deepseek', 'qwen'):
            specification = request_specification(prompt, self.provider, 'off', model=self.model)
            specification.pop('stream', None)
            specification.pop('stream_options', None)
            specification['temperature'] = self.temperature
        else:
            specification = {'prompt':prompt,'provider':self.provider,'model':self.model,
                             'temperature':self.temperature, 'max_tokens':6000, 'extra_body':{}}
        record=cached_request(path,specification,retry_failed=True)
        resume_billing = record is not None and is_recoverable_billing_error(record)
        if record is not None and record['status'] == 'api_error':
            # A provider-confirmed payment rejection is safe to retry on a new
            # invocation, unlike uncertain or unclassified request outcomes.
            if not resume_billing:
                raise RuntimeError('Uncertain or failed saved request; inspect '+str(path))
            if any(record.get(name) != value for name, value in specification.items()):
                raise RuntimeError('Saved billing failure request configuration differs; inspect '+str(path))
        if record is None or resume_billing:
            key = getattr(self.client, 'api_key', '')
            key = key if isinstance(key, str) else ''
            if self.client is None:
                from openai import OpenAI
                key=get_api_key(self.provider)
                if not key:
                    raise RuntimeError('Provider not configured: '+self.provider)
                client_options = {}
                if os.getenv('DIRECT_RECIPROCITY_API_DIRECT') == '1':
                    import httpx
                    client_options['http_client'] = httpx.Client(trust_env=False, timeout=180)
                self.client=OpenAI(api_key=key,base_url=get_base_url(self.provider),
                                   timeout=180,max_retries=0, **client_options)
            if resume_billing:
                _archive_failed_request(self.directory.parent, path, record)
            record=begin_request(path,specification)
            try:
                response=self.client.chat.completions.create(model=self.model,
                    messages=[{'role':'user','content':prompt}],temperature=self.temperature,
                    max_tokens=6000, extra_body=specification['extra_body'])
                record.update(status='received',content=response.choices[0].message.content,
                              response_id=response.id,returned_model=response.model,
                              usage=response.usage.model_dump() if response.usage else None,
                              finish_reason=response.choices[0].finish_reason)
            except Exception as exc:
                record.update(status='api_error',error_type=type(exc).__name__,
                              http_status=getattr(exc, 'status_code', None),
                              exception_chain=transport_diagnostics(exc, key),
                              finished_at=time.time())
                record.update(provider_failure_metadata(exc, key))
                write_json(path,record)
                if is_recoverable_billing_error(record):
                    raise RuntimeError('API failure Arrearage; restore the account balance and rerun; request saved at '+str(path)) from None
                raise RuntimeError('API failure '+type(exc).__name__+'; request saved at '+str(path)) from None
            record['finished_at']=time.time()
            write_json(path,record)
        status = record['status']
        policy = validate(record, request_id, cfg)
        if status != record['status']:
            write_json(path, record)
        return policy


def run(cfg, root, provider, model, initial_source=None):
    root=Path(root)
    directory=root/f'{cfg.prompt}__{cfg.selection}__seed{cfg.seed}'
    metadata=configure_run(directory,cfg,provider,model,initial_source,TRAIN,TEST)
    # Shared initialization identity excludes treatment, includes game and model.
    init_cfg=replace(cfg,prompt='minimal',selection='paper_truncation')
    initial_key=initial_identity(init_cfg,provider,model)
    generator=Generator(root/'initial'/initial_key,provider,model,cfg.temperature)
    population=[]
    for i in range(cfg.population_size):
        prompt=build_prompt(init_cfg)+f'\nIndependent candidate {i}; replicate {cfg.seed}.\n'
        request_id=f'initial-{i}'
        p=reuse_initial(Path(initial_source)/'initial'/initial_key if initial_source else None,
                        generator.directory/(request_id+'.json'),request_id,init_cfg,provider,model,read_json,write_json)
        if p is None:
            p=generator.generate(request_id,prompt,init_cfg)
        if p is None:
            raise RuntimeError('Invalid initial policy; complete shared initial population before proceeding')
        population.append(p)
    initial_directory=root/'initial'/initial_key
    metadata['initial_directory']=str(initial_directory.resolve())
    # Stored separately to keep configuration identity independent of path spelling.
    write_json(directory/'initial_reference.json',{'path':str(initial_directory.resolve())})
    archive=list(TRAIN)
    generator=Generator(directory/'requests',provider,model,cfg.temperature)
    for generation in range(cfg.generations):
        state_path=directory/f'generation_{generation:03d}.json'
        if state_path.exists():
            state=read_json(state_path)
            if state['status']=='complete':
                population=[Policy(**p) for p in state['next_population']]
                archive=[Policy(**p) for p in state['next_archive']]
                continue
        assessment=evaluate(population,archive,cfg,generation)
        champion=population[ranking(population,assessment)[0]]
        tests={}
        for label, rounds, noise in [('default',cfg.rounds,0),('noise01',cfg.rounds,0.01),
                                      ('long',2*cfg.rounds,0)]:
            tests[label]=versus(champion,TEST,replace(cfg,rounds=rounds,noise=noise),
                                'holdout-'+label,generation)
        fixed=versus(champion,TRAIN,cfg,'fixed',generation)
        state={'status':'evaluated','generation':generation,
               'population':[asdict(p) for p in population],'assessment':assessment,
               'archive_keys':[p.key for p in archive],'champion':asdict(champion),
               'fixed_baselines':fixed,'holdout':tests,
               'code_diversity':len({p.key for p in population}),
               'behavior_diagnostics':population_behavior(population),
               'budget_at_evaluation':request_budget([initial_directory,directory/'requests'],generation),
               'test_configs':{'default':{'rounds':cfg.rounds,'noise':0},
                               'noise01':{'rounds':cfg.rounds,'noise':0.01},
                               'long':{'rounds':2*cfg.rounds,'noise':0}}, 'changes':[]}
        next_archive=update_archive(archive,population,assessment,cfg.archive_add)
        next_population=list(population)
        write_json(state_path,state)
        if generation<cfg.generations-1:
            kept,jobs=selection_plan(population,assessment,cfg,generation)
            for destination,source in kept.items():
                next_population[destination]=population[source]
            for ordinal,(destination,parent) in enumerate(jobs):
                request=f'g{generation+1:03d}-child{ordinal:03d}'
                prompt=build_prompt(cfg,population[parent],population,assessment)
                child=generator.generate(request,prompt,cfg)
                next_population[destination]=child if child is not None else population[destination]
                state['changes'].append({'request':request,'destination':destination,'parent':parent,
                                          'parent_key':population[parent].key,
                                          'child_key':child.key if child else None,'valid':child is not None})
                write_json(state_path,state)
        state.update(status='complete',next_population=[asdict(p) for p in next_population],
                     next_archive=[asdict(p) for p in next_archive])
        write_json(state_path,state)
        print(json.dumps({'generation':generation,'run':directory.name,'champion':champion.key[:12],
                          'fitness':max(r['fitness'] for r in assessment),
                          'holdout_score':tests['default']['score']},ensure_ascii=False),flush=True)
        population,archive=next_population,next_archive
    write_json(directory/'complete.json',{'generations':cfg.generations})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path, default=FRESH / API_RECORDS / 'direct_reciprocity')
    parser.add_argument('--provider',default='deepseek')
    parser.add_argument('--model')
    parser.add_argument('--env-file',type=Path,default=Path(__file__).resolve().parents[2]/'.env')
    parser.add_argument('--initial-source',type=Path)
    parser.add_argument('--seed',type=int,default=0)
    parser.add_argument('--prompt',choices=['minimal','score','full'],default='minimal')
    # Only the truncation rule remains; the flag is kept as the run-identity field.
    parser.add_argument('--selection',choices=['paper_truncation'],default='paper_truncation')
    parser.add_argument('--generations',type=int,default=10)
    parser.add_argument('--population-size',type=int,default=12)
    parser.add_argument('--eliminate',type=int,default=6)
    parser.add_argument('--rounds',type=int,default=100)
    parser.add_argument('--repeats',type=int,default=5)
    parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--matrix',action='store_true')
    parser.add_argument('--workers',type=int,default=2)
    parser.add_argument('--seeds',type=int,nargs='+',default=[0,1,2,3,4])
    args=parser.parse_args()
    os.environ.update(api_environment(args.env_file))
    cfg=Config(seed=args.seed,prompt=args.prompt,selection=args.selection,generations=args.generations,
               population_size=args.population_size,eliminate=args.eliminate,rounds=args.rounds,repeats=args.repeats)
    model=require_model(args.provider, {args.provider.upper()+'_MODEL':args.model}
                        if args.model is not None else None)
    if args.matrix:
        from .matrix import run_matrix
        return run_matrix(args,model)
    if args.dry_run:
        print(json.dumps({'config':asdict(cfg),'model':model,'provider':args.provider,
                          'configured':bool(get_api_key(args.provider))},indent=2))
    else:
        try:
            run(cfg,args.output,args.provider,model,args.initial_source)
        except Exception as exc:
            write_json(Path(args.output)/f'{cfg.prompt}__{cfg.selection}__seed{cfg.seed}'/'failure.json',
                       {'error_type':type(exc).__name__,'message':str(exc),'time':time.time()})
            raise


if __name__=='__main__':
    main()
