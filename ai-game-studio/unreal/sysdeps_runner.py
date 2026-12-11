"""Root-only Colab system-library preflight for UnrealEditor (round4 package set). Writes sysdeps.json then sysdeps.exit; prints nothing secret."""
import json,os,re,subprocess,sys,time
from pathlib import Path
root=Path(sys.argv[1]);t0=time.monotonic();r={'ok':False}
COMMON=['vulkan-tools','libvulkan1','libxkbcommon-x11-0','libxcb-cursor0','libxcb-xinerama0','libxi6','libxrandr2','libxcursor1','libxcomposite1','libgl1','libegl1','libpulse0','libnss3','xkb-data','xvfb','iproute2','libseccomp2']
T64=['libatk1.0-0t64','libatk-bridge2.0-0t64','libatspi2.0-0t64','libasound2t64']
LEGACY=['libatk1.0-0','libatk-bridge2.0-0','libatspi2.0-0','libasound2']
NEED=['libatk-1.0.so.0','libatk-bridge-2.0.so.0','libXcomposite.so.1','libatspi.so.0']
ENV=dict(os.environ,DEBIAN_FRONTEND='noninteractive')
def apt(args,log,timeout):
    with (root/log).open('ab') as f:
        try:return subprocess.run(['apt-get','-o','DPkg::Lock::Timeout=120',*args],stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,env=ENV,timeout=timeout).returncode
        except subprocess.TimeoutExpired:return 'timeout'
try:
    assert os.geteuid()==0,'root required'
    m=re.search(r'^VERSION_ID="?([\w.]{1,16})',Path('/etc/os-release').read_text(),re.M);r['os']=m.group(1) if m else None
    r['apt_update']=apt(['-qq','update'],'sysdeps-apt.log',180)
    r['variant']='t64';r['apt_install']=apt(['-qy','install',*COMMON,*T64],'sysdeps-apt.log',360)
    if r['apt_install']!=0:r['variant']='legacy';r['apt_install']=apt(['-qy','install',*COMMON,*LEGACY],'sysdeps-apt.log',360)
    r['dotnet_install']=apt(['-qy','install','dotnet-sdk-10.0'],'sysdeps-dotnet.log',300)
    try:
        v=subprocess.run(['/usr/bin/dotnet','--version'],capture_output=True,text=True,timeout=60,env=dict(ENV,DOTNET_CLI_TELEMETRY_OPTOUT='1',DOTNET_NOLOGO='1')).stdout.strip()
        r['dotnet_version']=v if re.fullmatch(r'[\w.+-]{1,40}',v) else None
    except (OSError,subprocess.TimeoutExpired):r['dotnet_version']=None
    cache=subprocess.run(['ldconfig','-p'],capture_output=True,text=True,timeout=60).stdout
    have=set(re.findall(r'^\s*(\S+)\s',cache,re.M))
    r['missing']=[n for n in NEED if n not in have];r['ok']=not r['missing']
except Exception as e:r['error']=type(e).__name__
finally:
    r['seconds']=round(time.monotonic()-t0,1)
    (root/'sysdeps.json').write_text(json.dumps(r))
    (root/'sysdeps.exit').write_text('0' if r['ok'] else '1')
