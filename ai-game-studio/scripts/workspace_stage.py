"""Owner CLI only: journaled, authenticated V2 uploads in an existing exact workspace."""
import contextlib
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

import compute

MIB=1<<20
MIN_PART=MIB//2
MAX_PART=2*MIB
MAX_BYTES=2<<30
RESERVE_SECONDS=360
MAX_TRANSIENT=8
NAMES=re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,100}\Z')
PIN=re.compile(r'[a-f0-9]{64}\Z')

# These deliberately standalone functions also run inside the already-owned VM.
def remote_check(path, size, expected):
    import hashlib, os, stat
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return 'missing'
    except OSError:
        return 'unsafe'
    with os.fdopen(fd,'rb') as src:
        st=os.fstat(src.fileno())
        if not stat.S_ISREG(st.st_mode):return 'unsafe'
        if st.st_size!=size:return 'mismatch'
        h=hashlib.sha256()
        for b in iter(lambda:src.read(1<<20),b''):h.update(b)
    return 'match' if h.hexdigest()==expected else 'mismatch'

def remote_commit(root, artifact, records, total, digest, key):
    import fcntl, hashlib, os, re, stat, tempfile
    from pathlib import Path
    base=Path(root); dest=base/artifact
    directory=os.open(base,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
    try:
        fcntl.flock(directory,fcntl.LOCK_EX)
        found=remote_check(dest,total,digest)
        if found=='match':return 'match'
        if found!='missing':return 'conflict'
        overall=hashlib.sha256();offset=0
        with tempfile.NamedTemporaryFile(dir=base,prefix='.ags-assembly-',delete=False) as out:
            tmp=Path(out.name)
            try:
                for r in records:
                    if (r['offset']!=offset or not re.fullmatch('ags-wire-'+key+'-[0-9]{5}',r['name']) or not 0<r['size']<=2<<20 or not re.fullmatch('[0-9a-f]{64}',r['sha'])):raise ValueError('bad assembly plan')
                    h=hashlib.sha256();count=0
                    with os.fdopen(os.open(base/r['name'],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as src:
                        info=os.fstat(src.fileno())
                        if not stat.S_ISREG(info.st_mode) or info.st_size!=r['size']:raise ValueError('remote part size mismatch')
                        for b in iter(lambda:src.read(1<<20),b''):
                            h.update(b);overall.update(b);out.write(b);count+=len(b)
                    if count!=r['size'] or h.hexdigest()!=r['sha']:raise ValueError('remote part checksum mismatch')
                    offset+=count
                if offset!=total or overall.hexdigest()!=digest:raise ValueError('complete archive checksum mismatch')
                out.flush();os.fsync(out.fileno());os.link(tmp,dest)
            finally:tmp.unlink(missing_ok=True)
        return 'match'
    finally:os.close(directory)

def valid(artifact,pin,internal):
    if not isinstance(artifact,str) or not NAMES.fullmatch(artifact) or (artifact.startswith('ags-') and not (internal and re.fullmatch('ags-(archive|scene|renderer|worker)-[0-9a-f]{32}',artifact))):raise ValueError('expected a plain workspace artifact filename')
    if not isinstance(pin,str) or not PIN.fullmatch(pin):raise ValueError('expected a lowercase SHA-256')

def safe_file(path):
    return os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb')
def pin_file(path):
    with safe_file(path) as src:
        info=os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0<info.st_size<=MAX_BYTES:raise ValueError('expected a nonempty regular file within 2 GiB')
        h=hashlib.sha256()
        for b in iter(lambda:src.read(MIB),b''):h.update(b)
        return info.st_size,h.hexdigest()

def checkpoint(path,state):
    with tempfile.NamedTemporaryFile(mode='w',dir=path.parent,delete=False) as f:
        tmp=Path(f.name)
        try:
            json.dump(state,f,separators=(',',':'));f.flush();os.fsync(f.fileno());os.replace(tmp,path)
            fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
        finally:tmp.unlink(missing_ok=True)

class Bridge:
    """All remote operations go through the pinned campaign route; never use a bearer URL."""
    def __init__(self,e,session,guard):
        self.e=e;self.session=session;self.guard=guard;self.root=compute.remote(e.job)
    def left(self):
        self.guard()
        return min(self.e.left(),self.e.job['workspace_deadline']-time.time())
    def call(self,code):
        self.left()
        raw=self.e.call('exec',*self.session,code=code)
        rows=[x[12:] for x in raw.splitlines() if x.startswith('AGS_V2_JSON ')]
        if len(rows)!=1:raise ValueError('invalid authenticated workspace response')
        return json.loads(rows[0])
    def check(self,n,k,h):
        return self.call('from pathlib import Path\nimport json\n'+inspect.getsource(remote_check)+
            f"\nprint('AGS_V2_JSON '+json.dumps(remote_check(Path({self.root!r})/{n!r},{k},{h!r})))")
    def put(self,path,name):
        self.left();self.e.call('upload',*self.session,path,self.root+'/'+name)
    def disk(self,n):
        return self.call(f"from pathlib import Path\nimport shutil,json\np=Path({self.root!r})\nprint('AGS_V2_JSON '+json.dumps(p.is_dir() and not p.is_symlink() and shutil.disk_usage(p).free>{n}))")
    def commit(self,dest,rows,n,h,k):
        code='from pathlib import Path\nimport json\n'+inspect.getsource(remote_check)+'\n'+inspect.getsource(remote_commit)
        return self.call(code+f"\nprint('AGS_V2_JSON '+json.dumps(remote_commit({self.root!r},{dest!r},{rows!r},{n},{h!r},{k!r})))")

def stage(bridge,journals,rid,source,dest,pin,reserve=RESERVE_SECONDS,*,internal=False):
    valid(dest,pin,internal)
    if not re.fullmatch(r'[a-f0-9]{32}',rid):raise ValueError('invalid workspace ID')
    total,observed=pin_file(source)
    if observed!=pin:raise ValueError('source SHA-256 differs from pin; nothing uploaded')
    identity=[rid,dest,total,pin]
    key=hashlib.sha256(json.dumps(identity,separators=(',',':')).encode()).hexdigest()
    journal=journals/('stage-v2-'+key+'.json')
    if journal.exists():
        with safe_file(journal) as src:
            info=os.fstat(src.fileno())
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode)!=0o600 or info.st_uid!=os.getuid() or info.st_nlink!=1 or info.st_size>4*MIB:raise ValueError('unsafe transfer journal')
            state=json.load(src)
        if state.get('identity')!=identity:raise ValueError('transfer checkpoint identity mismatch')
    else:state=dict(identity=identity,rows=[],pending=None,number=0,goal=MIB,errors=0)
    rows=state['rows'];offset=0;seen=set()
    if not isinstance(rows,list) or len(rows)>MAX_BYTES//MIN_PART+32 or state['goal'] not in (MIN_PART,MIB,MAX_PART) or not 0<=state['number']<10000 or not 0<=state['errors']<=MAX_TRANSIENT:raise ValueError('invalid local transfer checkpoint')
    for section in (rows,[state['pending']] if state['pending'] else []):
        for r in section:
            if (set(r)!={'name','offset','size','sha'} or not re.fullmatch('ags-wire-'+key+'-[0-9]{5}',r['name']) or r['name'] in seen or type(r['offset']) is not int or r['offset']!=offset or type(r['size']) is not int or not 0<r['size']<=MAX_PART or offset+r['size']>total or not PIN.fullmatch(r['sha'])):raise ValueError('unsafe transfer checkpoint row')
            seen.add(r['name'])
            if section is rows:offset+=r['size']
    def result(reused):
        return dict(artifact=dest,bytes=total,sha256=pin,workspace_id=rid,cloud_bytes_verified=True,
                    verified_parts=len(rows),transient_recoveries=state.get('timeouts',0),probe_matched_pending=state.get('matches',0),reused=reused,allocated=False)
    found=bridge.check(dest,total,pin)
    if found=='match':return result(True)
    if found!='missing':raise ValueError('workspace destination already exists with different data')
    if not bridge.disk(max(0,total-offset)+total+32*MIB):raise ValueError('insufficient workspace disk')
    tick=time.monotonic();base_offset=offset;recent=[]
    with safe_file(source) as src,tempfile.TemporaryDirectory(dir=journals) as td:
        while state['pending'] or offset<total:
            left=bridge.left()
            if left<=reserve:raise ValueError('insufficient lease time; stop or resume original workspace')
            if offset-base_offset>=8*MIB and len(recent)>=4:
                speed=min((offset-base_offset)/max(.001,time.monotonic()-tick),sum(i[0] for i in recent)/max(.001,sum(i[1] for i in recent)))
                if (total-offset)/speed*1.1>left-reserve:raise ValueError('measured throughput insufficient for this lease')
            p=state['pending']
            if p:
                # This may have reached Colab even if the process died before acknowledgement.
                status=bridge.check(p['name'],p['size'],p['sha'])
                if status=='match':
                    state['matches']=state.get('matches',0)+1;rows.append(p);offset+=p['size'];state['pending']=None;checkpoint(journal,state);continue
                if status not in ('missing','mismatch'):raise ValueError('cannot confirm original pending chunk identity')
                state['errors']+=1
                if state['errors']>MAX_TRANSIENT or (p['size']<=MIN_PART and state.get('small_failed')==offset):raise ValueError('bounded upload retries exhausted; stop exact workspace')
                if p['size']<=MIN_PART:state['small_failed']=offset
                state['goal']=max(MIN_PART,state['goal']//2);state['pending']=None;checkpoint(journal,state)
            limit=min(state['goal'],total-offset);src.seek(offset);block=src.read(limit)
            if len(block)!=limit:raise ValueError('source changed during transfer')
            state['number']+=1
            p=dict(name=f"ags-wire-{key}-{state['number']:05d}",offset=offset,size=limit,sha=hashlib.sha256(block).hexdigest())
            local=Path(td)/'piece';local.write_bytes(block)
            state['pending']=p;checkpoint(journal,state)
            started=time.monotonic()
            try:bridge.put(local,p['name'])
            except compute.TransientTransport:
                # Verify before retrying. An unknown probe aborts rather than rewriting in place.
                state['timeouts']=state.get('timeouts',0)+1;checkpoint(journal,state)
                if state['timeouts']>MAX_TRANSIENT:raise ValueError('bounded transient budget exhausted')
                continue
            took=max(.001,time.monotonic()-started);recent=(recent+[(limit,took)])[-10:]
            rows.append(p);offset+=limit;state['pending']=None
            if took<6:state['goal']=min(MAX_PART,2*state['goal'])
            elif took>10:state['goal']=max(MIN_PART,state['goal']//2)
            checkpoint(journal,state)
    if bridge.commit(dest,rows,total,pin,key)!='match':raise ValueError('workspace object failed complete verification')
    return result(False)
