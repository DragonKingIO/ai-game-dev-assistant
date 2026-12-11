"""Human-present local handoff for an isolated already-owned lease. No credentials or provider calls here; Enter is forwarded only after the worker observes the owner's own Google consent via the official read-only dry-run, or the owner presses the fallback button."""
import html, json, os, re, secrets, signal, stat, subprocess, tempfile, threading, time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit
from drive_ui import _LoopbackServer
import window_policy as w

def private_write(p,value):
    fd,temp=tempfile.mkstemp(prefix='.ue-window-',dir=p.parent)
    with os.fdopen(fd,'w') as f:f.write(value)
    os.replace(temp,p)
def official(p):
    try:
        with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
            s=os.fstat(f.fileno())
            if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.getuid() or s.st_nlink!=1 or stat.S_IMODE(s.st_mode)!=0o600 or not 0<s.st_size<=16385:return None
            raw=f.read(16386)
        if not raw.endswith(b'\n'):return None
        uri=raw[:-1].decode('ascii');v=urlsplit(uri)
        if re.fullmatch('[!-~]{1,16384}',uri) and v.scheme=='https' and v.netloc=='accounts.google.com' and v.path in ('/o/oauth2/auth','/o/oauth2/v2/auth') and v.query and not v.fragment:return uri
    except (OSError,ValueError,UnicodeError):pass
    return None

def auto_observed(folder):
    p=Path(folder)/'drive-consent-observed'
    try:
        with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
            s=os.fstat(f.fileno())
            if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.getuid() or s.st_nlink!=1 or stat.S_IMODE(s.st_mode)!=0o600 or not 0<s.st_size<=4096:return False
            v=json.loads(f.read(4097))
        return isinstance(v,dict) and v.get('lease')==Path(folder).name and v.get('observed') is True
    except (OSError,ValueError):return False

class Bridge:
    def __init__(self,folder,window):
        self.folder=Path(folder);self.window=window;self.token=secrets.token_urlsafe(30)
        self.lease=self.folder.name;self.lock=threading.RLock();self.changed=threading.Event()
        self.gate=None;self.uri=None;self.closed=False;self.receipt={}
    def record(self,phase):
        self.receipt[phase]=round(time.time(),4)
        private_write(self.folder/'drive-window-events.json',json.dumps({'lease':self.lease,'events':self.receipt,'provider_mount_proven':False}))
    def publish(self,uri):
        with self.lock:
            if self.uri is None:
                self.window.mark_prompt();self.uri=uri;self.record('genuine_prompt')
                private_write(self.folder/'drive-window-public.json',json.dumps(dict(lease=self.lease,expires_unix=self.window.epoch(),max_owner_seconds=w.OWNER,google_link_expiry_known=False)))
                private_write(self.folder/'drive-local.url','http://'+self.host+'/'+self.token)
    def snapshot(self):
        with self.lock:
            if self.closed or self.window.expired():return 410,'本次确认窗口已结束。不要再次授权。'
            if not self.uri:return 409,'尚未收到本次实例的 Google 请求；无需操作。'
            if self.gate:return 200,'本次操作已收到。授权和挂载是否成功，以云端独立核验为准。'
            cn,utc=self.window.dates()
            return 200,('<meta charset="utf-8"><meta http-equiv="refresh" content="5"><title>本次 Drive 授权</title>'
                '<h2>授权本次 Colab 实例读取私人 Drive</h2><p>用本次任务指定的 Google 账号完成 Google 同意，完成后回到本页点击「② 已完成 Google 同意，继续挂载」；若后台已检测到授权，会直接继续。'
                '无需发送密码、授权码或截图。</p>'
                f'<p>本机确认截止：北京时间 {cn}（UTC {utc}）；本次工具剩余 {self.window.left()} 秒。Google 页面可能更早失效。</p>'
                f'<p><a target="_blank" rel="noreferrer" href="{html.escape(self.uri,quote=True)}">① 打开 Google 授权页</a></p>'
                '<form method="post"><button>② 已完成 Google 同意，继续挂载</button></form>'
                f'<form method="post" action="/{self.token}/cancel"><button>取消本次操作并释放实例</button></form>')
    def accept(self,action):
        with self.lock:
            if self.closed or self.window.expired():return 410
            if self.uri is None or self.gate is not None:return 409
            self.gate=action;self.record('owner_'+action);self.changed.set();return 200
    def __enter__(self):
        p=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_):pass
            def reply(self,n,msg=''):
                raw=msg.encode();self.send_response(n)
                for k,v in {'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store','Referrer-Policy':'no-referrer','X-Frame-Options':'DENY','Content-Security-Policy':"default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",'Content-Length':str(len(raw))}.items():self.send_header(k,v)
                self.end_headers();self.wfile.write(raw)
            def do_GET(self):
                if self.headers.get('Host')!=p.host or self.path!='/'+p.token:return self.reply(404)
                return self.reply(*p.snapshot())
            def do_POST(self):
                if self.headers.get('Host')!=p.host or self.headers.get('Origin')!='http://'+p.host:return self.reply(403)
                paths={'/'+p.token:'confirmed','/'+p.token+'/cancel':'cancelled'}
                if self.path not in paths:return self.reply(404)
                status=p.accept(paths[self.path]);self.reply(status,'已收到本次操作。' if status==200 else '本次确认无效或已结束。')
        self.server=_LoopbackServer(Handler);self.host='127.0.0.1:'+str(self.server.server_port)
        self.thread=threading.Thread(target=self.server.serve_forever,kwargs={'poll_interval':.04},daemon=True);self.thread.start()
        return self
    def __exit__(self,*_):
        with self.lock:self.closed=True;self.changed.set()
        self.server.shutdown();self.server.server_close();self.server.disconnect_clients();self.thread.join(1)
        for n in ('drive-local.url','drive-window-public.json'): (self.folder/n).unlink(missing_ok=True)

def mount(cmd,env,state,seconds):
    st=Path(state)
    if not re.fullmatch('studio-[0-9a-f]{32}',st.name) or not w.PIPE-.1<=seconds<=w.PIPE or env.get('STUDIO_DRIVE_LOCAL_PAGE')!='1':raise ValueError('isolated bound native handoff required')
    marker=st/'drive-window-started'
    fd=os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600);os.close(fd) # no retries or leftover nonce for a lease
    for name in ('drive-authorization.done','drive-authorization.url','drive-local.url','drive-window-events.json','drive-window-public.json','drive-consent-observed','drive-consent-watch.json','drive-cli-failure.json'):
        if os.path.lexists(st/name):raise ValueError('prior handoff state present; no reuse')
    window=w.Window();deadline=window.started+seconds;submitted=None;reason=None
    with Bridge(st,window) as b,tempfile.TemporaryFile() as normal,tempfile.TemporaryFile() as errors:
        p=subprocess.Popen(cmd,env=dict(env,PYTHONUNBUFFERED='1'),stdin=subprocess.PIPE,stdout=normal,stderr=errors,start_new_session=True)
        try:
            while p.poll() is None:
                now=window.t()
                if b.uri is None:
                    u=official(st/'drive-authorization.url')
                    if u is not None:
                        try:b.publish(u)
                        except TimeoutError:reason='official_prompt_not_received';break
                    elif now-window.started>=w.PROMPT:reason='official_prompt_not_received';break
                with b.lock:
                    if b.gate=='cancelled':reason='owner_cancelled';break
                    if b.gate is None and b.uri is not None and auto_observed(st):b.gate='auto_observed';b.record('consent_auto_observed')
                    if b.gate in ('confirmed','auto_observed') and submitted is None:
                        try:p.stdin.write(b'\n');p.stdin.flush();p.stdin.close()
                        except BrokenPipeError:pass
                        submitted=now;b.record('forwarded_to_official_cli')
                    if b.gate is None and window.expired():reason='owner_callback_expired';break
                    b.changed.clear()
                if now>=deadline or (submitted is not None and now-submitted>=w.PROPAGATE+45):
                    reason='official_prompt_incomplete';break
                b.changed.wait(.10)
            if reason:
                b.record(reason)
                return subprocess.CompletedProcess(cmd,1,'',reason)
            # No success inferred: actual official CLI status plus compute.mount_drive independent exec is mandatory.
            errors.seek(0);err=errors.read().decode(errors='replace').strip()
            safe=err if err in ('native_drive_kernel_mount_failed','native_drive_authorization_failed','official Drive authorization required') or re.fullmatch('native_drive_cli_[a-z_]{1,40}',err) else 'provider operation failed' if p.returncode else ''
            b.record('official_cli_returned' if p.returncode==0 else 'official_cli_failed')
            return subprocess.CompletedProcess(cmd,p.returncode,'',safe)
        finally:
            if p.poll() is None:
                try:p.kill()
                except ProcessLookupError:pass
            p.wait()
            if not p.stdin.closed:
                try:p.stdin.close()
                except BrokenPipeError:pass
            (st/'drive-authorization.url').unlink(missing_ok=True)
