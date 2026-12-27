"""Opt-in native Codex host. One read-only CLI session per job; no retries."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from .one_turn import ReviewJob, run
from .world import fingerprint


def _json(v):
    return json.dumps(v,ensure_ascii=False,separators=(",",":"))


def native(folder:Path,prompt:str,envelope:Path|None,*,model:str,effort:str):
    codex=shutil.which('codex.exe') or shutil.which('codex')
    if not codex or not re.fullmatch(r"gpt-[a-z0-9.-]+",model) or effort not in ('medium','high','xhigh'):
        raise RuntimeError('a verified Codex executable, model and effort are required')
    directory=folder/'generation'
    directory.mkdir()
    wd=directory/'empty'
    wd.mkdir()
    args=[codex,'exec','--ignore-user-config','-m',model,'--effort',effort,'-s','read-only',
          '--no-read-memories','--no-subagents','--web-search','disabled','--skip-git-repo-check',
          '--ephemeral','--color','never','-C',str(wd)]
    if envelope is not None:
        tmp={k:str(wd)for k in ('HOME','USERPROFILE','APPDATA','LOCALAPPDATA','INTENT_TRANSLATOR_HOME')}
        # Pin to the same package used by the calling host; never import from a task directory.
        code=("import sys;sys.path.insert(0,"+repr(str(Path(__file__).resolve().parents[1]))+");"
              "from intent_translator_mcp.one_turn import serve;from pathlib import Path;serve(Path(sys.argv[1]))")
        script=['-I','-B','-c',code,str(envelope)]
        conf=('mcp_servers.intent_turn={command='+_json(sys.executable)+',args='+_json(script)+
              ',env={'+','.join(k+'='+_json(v)for k,v in tmp.items())+'},required=true,startup_timeout_sec=20}')
        args.extend(['-c',conf])
    dest=directory/'output'
    args.extend(['-o',str(dest),'-'])
    env={k:v for k,v in os.environ.items()if k not in ('CODEX_THREAD_ID','CODEX_SESSION_ID',
          'CODEX_TOOL_CALL_ID','OPENAI_API_KEY','CODEX_API_KEY') and not k.startswith('INTENT_TRANSLATOR_')}
    (directory/'input').write_bytes(prompt.encode('utf8'))
    start=time.perf_counter()
    with (directory/'stderr').open('xb')as err,(directory/'stdout').open('xb')as out:
        proc=subprocess.Popen(args,stdin=subprocess.PIPE,cwd=wd,env=env,stdout=out,stderr=err,
                              creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        (directory/'start.json').write_text(_json({'pid':proc.pid,'at':time.time()}),'utf8')
        proc.communicate(prompt.encode('utf8'))
    s=(directory/'stderr').read_text('utf8',errors='replace')
    head=s.split('\nuser\n')[0]
    def field(name):
        m=re.search('^'+re.escape(name)+r': (.+)$',head,re.M)
        return m[1].strip() if m else ''
    tokens=re.findall(r'^tokens used\n([0-9,]+)',s,re.M)
    mcp=re.findall(r'^mcp:.+',s,re.M)
    row=dict(model=field('model'),effort=field('reasoning effort'),session=field('session id'),
             sandbox=field('sandbox'),provider=field('provider'),pid=proc.pid,status=proc.returncode,
             seconds=time.perf_counter()-start,tools=sum('started' in x for x in mcp),
             reported_tokens=int(tokens[-1].replace(',','')) if tokens else None,
             request=fingerprint(directory/'input'),reply=fingerprint(dest)if dest.exists()else None)
    (directory/'receipt.json').write_text(_json(row),'utf8')
    if (proc.returncode or not row['session'] or row['model']!=model or row['effort']!=effort
            or row['sandbox']!='read-only' or row['provider']!='openai'
            or re.search(r'^exec$|^tool .+|falling back to .*model|routed to .*model|model.*not supported.*instead',s,re.M|re.I)
            or mcp!=(['mcp: intent_turn/evidence started','mcp: intent_turn/evidence (completed)'] if envelope else [])):
        raise RuntimeError("native receipt failed validation; inspect isolated run")
    return dest.read_text('utf8')


def main():
    p=argparse.ArgumentParser(description='Local evidence review with native Codex. Inputs and output may be sensitive.')
    p.add_argument('job',type=Path)
    p.add_argument('directory',type=Path)
    p.add_argument('--ledger',type=Path,required=True)
    p.add_argument('--allow-codex',action='store_true',required=True)
    p.add_argument('--model',required=True)
    p.add_argument('--effort',required=True)
    args=p.parse_args()
    folder=args.directory.absolute()
    job=ReviewJob.model_validate_json(args.job.read_bytes())
    def respond(prompt,env):
        return native(folder,prompt,env,model=args.model,effort=args.effort)
    result=run(job,folder,respond,journal=args.ledger.absolute())
    print(_json(result))


if __name__=='__main__':
    main()
