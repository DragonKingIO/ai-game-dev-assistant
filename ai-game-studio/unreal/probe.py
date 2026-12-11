"""Read-only ABI/smi facts plus an ephemeral graphics-queue device. Unix Linux-x86-64 guest only; never mounts Drive or handles an engine."""
import csv,ctypes as C,hashlib,json,os,platform,re,shutil,subprocess,sys,tempfile
from pathlib import Path
U=C.c_uint32; I=C.c_int32; H=C.c_void_p; F=C.c_float; SZ=C.c_size_t; BY=C.byref
class App(C.Structure):_fields_=[('sType',U),('next',H),('app',C.c_char_p),('appVer',U),('eng',C.c_char_p),('engVer',U),('api',U)]
class Inst(C.Structure):_fields_=[('sType',U),('next',H),('flags',U),('app',C.POINTER(App)),('layers',U),('layerNames',H),('ext',U),('extNames',H)]
class Ext(C.Structure):_fields_=[('name',C.c_char*256),('spec',U)]
class PCI(C.Structure):_fields_=[('sType',U),('next',H),('domain',U),('bus',U),('device',U),('function',U)]
class IDs(C.Structure):_fields_=[('sType',U),('next',H),('devUUID',C.c_ubyte*16),('driverUUID',C.c_ubyte*16),('luid',C.c_ubyte*8),('mask',U),('valid',U)]
class Properties(C.Structure):_fields_=[('sType',U),('next',H),('api',U),('driver',U),('vendor',U),('device',U),('type',U),('name',C.c_char*256),('remainder',C.c_uint64*208)]
class Q(C.Structure):_fields_=[('flags',U),('count',U),('bits',U),('grain',U*3)]
class QueueInfo(C.Structure):_fields_=[('sType',U),('next',H),('flags',U),('family',U),('count',U),('priorities',C.POINTER(F))]
class Device(C.Structure):_fields_=[('sType',U),('next',H),('flags',U),('nqueue',U),('queueInfos',C.POINTER(QueueInfo)),('nlayers',U),('layers',H),('nextensions',U),('extensions',H),('features',H)]
def ck(v,m):
    if not v:raise ValueError(m)
def safe_name(s):return bool(re.fullmatch(r'[A-Za-z0-9 ._-]{1,100}',s))
def pci(s):
    m=re.fullmatch(r'([0-9a-fA-F]{4,8}):([0-9a-fA-F]{2}):([0-9a-fA-F]{2})\.([0-7])',s);ck(m,'invalid_pci_bdf');return tuple(int(x,16) for x in m.groups())
def parse_smi(txt):
    rows=list(csv.reader(txt.strip().splitlines()));ck(len(rows)==1 and len(rows[0])==6,'not_one_visible_gpu');n,b,h,u,m,d=(x.strip() for x in rows[0])
    ck(safe_name(n) and re.fullmatch(r'0[xX][a-fA-F0-9]{8}',h) and re.fullmatch(r'GPU-[a-fA-F0-9-]{36}',u) and re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,4}){1,3}',d),'unverified_nvidia_identity')
    return dict(name=n,pci=pci(b),pci_combined=int(h,16),uuid=u[4:].replace('-','').lower(),mib=int(m),driver=d)
def smi_matches(s,v,model):
    tag=lambda n:bool(re.fullmatch(r'(?:NVIDIA )?(?:Tesla )?'+re.escape(model),n,re.I))
    return (model in ('T4','L4') and tag(s['name']) and tag(v['name']) and s['pci']==v['pci'] and s['uuid']==v['uuid']
            and v['vendor']==0x10de and v['device']==s['pci_combined']>>16 and (s['pci_combined']&0xffff)==0x10de and v['type']==2)
def actual(dev,fn,model,s):
    def proc(name,rest,*args):
        f=getattr(fn,name);f.argtypes=list(args);f.restype=rest;return f
    ex=proc('vkEnumerateDeviceExtensionProperties',I,H,H,C.POINTER(U),C.POINTER(Ext));n=U();ck(ex(dev,None,BY(n),None)==0 and 0<n.value<=4096,'vulkan_extension_count_unconfirmed')
    arr=(Ext*n.value)();ck(ex(dev,None,BY(n),arr)==0,'vulkan_extension_enumeration_failed');extensions={a.name.decode('ascii') for a in arr}
    if 'VK_EXT_pci_bus_info' not in extensions:return None
    ids=IDs(1000071004);pci_info=PCI(1000212000,C.cast(BY(ids),H));props=Properties(1000059001,C.cast(BY(pci_info),H))
    proc('vkGetPhysicalDeviceProperties2',None,H,C.POINTER(Properties))(dev,BY(props))
    v=dict(name=props.name.decode('utf-8',errors='replace'),pci=(pci_info.domain,pci_info.bus,pci_info.device,pci_info.function),uuid=bytes(ids.devUUID).hex(),vendor=props.vendor,device=props.device,type=props.type)
    if not smi_matches(s,v,model):return None
    z=proc('vkGetPhysicalDeviceQueueFamilyProperties',None,H,C.POINTER(U),C.POINTER(Q));nc=U();z(dev,BY(nc),None);ck(0<nc.value<=256,'no_vulkan_queue');qs=(Q*nc.value)();z(dev,BY(nc),qs)
    choices=[i for i,q in enumerate(qs) if q.count and q.flags&1];ck(choices,'graphics_queue_unavailable');priority=F(1.0);qi=QueueInfo(2,None,0,choices[0],1,C.pointer(priority));dc=Device(3,None,0,1,C.pointer(qi));handle=H()
    ck(proc('vkCreateDevice',I,H,C.POINTER(Device),H,C.POINTER(H))(dev,BY(dc),None,BY(handle))==0 and bool(handle),'cannot_create_graphics_device')
    try:
        queue=H();proc('vkGetDeviceQueue',None,H,U,U,C.POINTER(H))(handle,choices[0],0,BY(queue));ck(bool(queue),'cannot_get_graphics_queue')
        ck(proc('vkQueueWaitIdle',I,H)(queue)==0,'graphics_queue_wait_failed')
    finally:proc('vkDestroyDevice',None,H,H)(handle,None)
    return dict(vk_name=v['name'],vk_vendor=hex(v['vendor']),vk_device=hex(v['device']),pci_bdf='%04x:%02x:%02x.%d'%v['pci'],uuid_sha256=hashlib.sha256(v['uuid'].encode()).hexdigest(),identity='matched_nvidia_smi_and_vulkan_PCI_BDF_vendor_device_UUID',api=[props.api>>22,(props.api>>12)&0x3ff,props.api&0xfff],graphics_queue_created=True,queue_family=choices[0],queue_flags=int(qs[choices[0]].flags),VK_KHR_shader_atomic_int64='VK_KHR_shader_atomic_int64' in extensions)
def scan(model,s):
    lib=C.CDLL('libvulkan.so.1');a=App(0,None,b'ColabVulkanCheck',1,b'no-UE',1,(1<<22)|(1<<12));ci=Inst(1,None,0,C.pointer(a));ins=H()
    def f(name,ret,*args):p=getattr(lib,name);p.restype=ret;p.argtypes=args;return p
    ck(f('vkCreateInstance',I,C.POINTER(Inst),H,C.POINTER(H))(BY(ci),None,BY(ins))==0 and bool(ins),'cannot_create_vulkan_instance')
    try:
        enum=f('vkEnumeratePhysicalDevices',I,H,C.POINTER(U),C.POINTER(H));n=U();ck(enum(ins,BY(n),None)==0 and 0<n.value<=32,'no_vulkan_gpu');devs=(H*n.value)();ck(enum(ins,BY(n),devs)==0,'no_vulkan_inventory')
        out=[v for d in devs if (v:=actual(d,lib,model,s))];ck(len(out)==1,'no_unambiguous_same_graphics_gpu');return out[0]
    finally:f('vkDestroyInstance',None,H,H)(ins,None)
def smoke(model='T4'):
    r=dict(schema=1,backend='nvidia-vulkan-graphics-queue',booked_model=model,engine_launched=False,selected_UE_RHI_verified=False,PIE_verified=False,native_drive_mounted_by_probe=False)
    try:
        ck(sys.platform=='linux' and platform.machine()=='x86_64','wrong_guest_os_or_arch')
        r.update(linux_kernel=platform.release(),libc=list(platform.libc_ver()),ram_bytes=int(re.search(r'^MemTotal:\s+(\d+) kB$',Path('/proc/meminfo').read_text(),re.M)[1])*1024,free_var_tmp_bytes=shutil.disk_usage('/var/tmp').free)
        r['meets_32GiB_RAM_recommendation']=r['ram_bytes']>=32*(1<<30)
        r['exact_engine_staging_capacity_verified']=False
        data=subprocess.run(['nvidia-smi','--query-gpu=name,pci.bus_id,pci.device_id,uuid,memory.total,driver_version','--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=6,check=True)
        s=parse_smi(data.stdout);r.update(smi_name=s['name'],vram_mib=s['mib'],driver=s['driver']);ck(s['mib']>=8192 and int(s['driver'].split('.')[0])>=570,'vram_or_driver_below_epic_5_8_recommendation')
        with tempfile.TemporaryDirectory(prefix='ue-icd-') as private:
            # Isolated child only: mirror unmodified renderer's stock Colab driver selection, no system installs.
            if not (os.getenv('VK_DRIVER_FILES') or os.getenv('VK_ICD_FILENAMES')) and Path('/usr/lib64-nvidia').is_dir():
                lib=Path('/usr/lib64-nvidia')/('libEGL_nvidia.so.'+s['driver']);ck(lib.is_file(),'nvidia_userspace_driver_unavailable')
                p=Path(private)/'nvidia.json';p.write_text(json.dumps({'file_format_version':'1.0.0','ICD':{'library_path':str(lib),'api_version':'1.3.0'}}))
                os.environ['VK_DRIVER_FILES']=str(p);os.environ['VK_ICD_FILENAMES']=str(p)
            r.update(scan(model,s))
        ck(r['api'][:2]>=[1,2],'vulkan_below_smoke_floor');r['smoke_passed']=True
    except Exception as ex:
        m=str(ex)
        r.update(smoke_passed=False,reason=m if re.fullmatch('[a-z_0-9]{1,80}',m) else type(ex).__name__)
    return r
if __name__=='__main__':print(json.dumps(smoke()))
