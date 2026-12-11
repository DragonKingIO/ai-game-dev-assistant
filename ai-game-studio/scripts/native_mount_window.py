"""Change only the one selected official SDK mount invocation for one verified lease."""
import hashlib, re
from pathlib import Path
import window_policy as w
ORIGINAL="from google.colab import drive\ndrive.mount('/content/drive')"
MOUNT=f"from google.colab import drive\ndrive.mount('/content/drive',timeout_ms={w.SDK*1000})"
READY="from pathlib import Path\nimport os\nif os.path.ismount('/content/drive') and Path('/content/drive/MyDrive').is_dir():\n    print('STUDIO_DRIVE_READY')"
AUTOMATION_SHA='ab7ed156f0b80de1696cebf2140377f4f612a3d4bc16dc8e4e7d91872bc4b867'
RUNTIME_SHA='33e3daf0e2ccef3cfa94a1283e631f7da45b4310e91dc55de82e4b3cc9f005d0'
def validate_cli(module):
    from colab_cli import runtime
    if hashlib.sha256(Path(runtime.__file__).read_bytes()).hexdigest()!=RUNTIME_SHA: raise ValueError('unreviewed official CLI runtime')
    if module.INTERACTIVE_AUTOMATION_TIMEOUT_SEC!=600 or hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()!=AUTOMATION_SHA:
        raise ValueError('unreviewed official CLI Drive integration')
def wrap(upstream,expected_name):
 def invoke(name,op,code,allow_stdin=False,path=None,timeout=None):
  if not re.fullmatch('studio-[0-9a-f]{32}',expected_name) or (name,op,code,allow_stdin,path,timeout)!=(expected_name,'drivemount',ORIGINAL,True,'/content/drive',600):
      raise ValueError('unexpected_native_mount_shape')
  return upstream(name,op,MOUNT,allow_stdin=True,path='/content/drive',timeout=w.CLI)
 return invoke
def kernel_failed(event,data):
 return event=='automation_result' and isinstance(data,dict) and data.get('op')=='drivemount' and any(isinstance(o,dict) and o.get('output_type')=='error' for o in data.get('outputs',[]))
def guarded_echo(upstream,refusal):
 def emit(message=None,*a,**k):
  if isinstance(message,str) and message.startswith('[colab] Error propagating: '):raise refusal('native_drive_authorization_failed')
  return upstream(message,*a,**k)
 return emit
