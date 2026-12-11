"""Isolated UE handoff policy. Operator readiness is not Google approval; no network calls."""
from datetime import datetime, timezone, timedelta
import hashlib, math, os, re, stat, time
from pathlib import Path

OWNER=900; PROMPT=75; PROPAGATE=90; SDK=1080; CLI=1125; PIPE=1170; PROBE=60
READY_MARGIN=30; ALLOCATE_MARGIN=180; CONTROLLER=PIPE+PROBE+READY_MARGIN+ALLOCATE_MARGIN+30
assert PROMPT+OWNER+PROPAGATE <= SDK < CLI < PIPE < CONTROLLER
assert PIPE+PROBE+READY_MARGIN+ALLOCATE_MARGIN < CONTROLLER
APPROVED_ALIAS='ue-lab-example'
def room(left):
    if not math.isfinite(left) or left < PIPE+PROBE+READY_MARGIN:
        raise ValueError("insufficient verified lease time for complete Drive handoff")
    return PIPE

def ready_credit(state,account,hardware,native,seconds,cap,*,consume,env=None,now=None):
    env=os.environ if env is None else env; now=time.time() if now is None else now
    if (account,hardware,native)!=(APPROVED_ALIAS,'T4',True):
        raise ValueError('wrong account, accelerator, or mount for isolated UE adapter')
    if (env.get('STUDIO_INTERACTIVE_DRIVE'),env.get('STUDIO_DRIVE_LOCAL_PAGE'))!=('1','1'):
        raise ValueError('owner-facing interactive local page required')
    if seconds < CONTROLLER+90 or float(cap)>5 or not 0<float(cap):
        raise ValueError('handoff and release reserve unavailable before allocation')
    ref=env.get('STUDIO_UE_OWNER_READY_REF','')
    if not re.fullmatch(r'(?:Sentinel_[A-Fa-f0-9]{32}|[a-f0-9-]{36})',ref):
        raise ValueError('fresh private owner readiness message required before reservation')
    try: dt=datetime.fromisoformat(env['STUDIO_UE_OWNER_READY_UTC'].replace('Z','+00:00'))
    except (KeyError,ValueError,TypeError): raise ValueError('invalid readiness time') from None
    if dt.tzinfo is None or not 0<=now-dt.timestamp()<=120: raise ValueError('readiness missing or expired')
    if not consume:return
    key=hashlib.sha256(ref.encode()).hexdigest()
    # Under the package's official campaign lock. Once per actual incoming message, even if setup fails.
    p=Path(state)/('ue-owner-readiness-used-'+key)
    fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'w') as f:f.write('used for a coordinated allocation; not Google authorization\n');f.flush();os.fsync(f.fileno())
class Window:
    def __init__(self,t=time.monotonic,wall=time.time):
        self.t=t;self.wall=wall;self.started=t();self.opened=None;self.end=None;self.end_epoch=None
    def mark_prompt(self):
        now=self.t()
        if self.opened is None:
            if now-self.started>PROMPT:raise TimeoutError('no current Google prompt inside discovery limit')
            self.opened=now;self.end=min(now+OWNER,self.started+SDK-PROPAGATE);self.end_epoch=int(self.wall()+self.end-now)
    def left(self):
        return 0 if self.end is None else max(0,int(self.end-self.t()))
    def expired(self):return self.end is not None and self.t()>=self.end
    def epoch(self):
        return self.end_epoch
    def dates(self):
        d=datetime.fromtimestamp(self.epoch(),timezone.utc)
        return (d.astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S'),d.strftime('%H:%M:%S'))
