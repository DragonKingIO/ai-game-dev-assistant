"""Optional motion sources. Single frontal performer, or CMU optical markers."""
from pathlib import Path
import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.spatial.transform import Rotation
from rig_motion import align, length, rotate, skeleton, unit


def video_points(path, model, crop=None):
    """Run an explicitly supplied MediaPipe Pose Landmarker locally. No downloads."""
    if not model or not Path(model).is_file():
        raise ValueError('Video capture requires a trusted --pose-model pose_landmarker.task')
    try:
        import mediapipe as mp
        import cv2
    except ImportError as ex:
        raise ValueError('Video capture needs mediapipe and opencv-python-headless') from ex
    vision=mp.tasks.vision
    options=vision.PoseLandmarkerOptions(base_options=mp.tasks.BaseOptions(model_asset_path=str(model)),
        running_mode=vision.RunningMode.VIDEO, num_poses=1)
    cap=cv2.VideoCapture(str(path))
    try:
        fps=cap.get(cv2.CAP_PROP_FPS)
        if not cap.isOpened() or not 1<=fps<=120:
            raise ValueError('Use a decodable constant-rate single-person clip, 1–120 fps')
        frames=[];timestamps=[]
        with vision.PoseLandmarker.create_from_options(options) as pose:
            while True:
                ok,img=cap.read()
                if not ok:break
                if len(frames)>=3600:raise ValueError('Trim video to 3600 frames or fewer')
                if crop:
                    x,y,w,h=crop
                    if min(x,y)<0 or min(w,h)<32 or x+w>img.shape[1] or y+h>img.shape[0]:
                        raise ValueError('Crop must be inside the video')
                    img=img[y:y+h,x:x+w]
                timestamps.append(cap.get(cv2.CAP_PROP_POS_MSEC))
                # A few MPEG decoders omit the final PTS. Predict one
                # sample for the tracker and validate the complete clock on EOF.
                stamp=timestamps[-1]-timestamps[0]
                if len(timestamps)>3 and timestamps[-1]==0 and timestamps[-2]>0:
                    stamp=timestamps[-2]-timestamps[0]+1000/clock_rate(timestamps[:-1],fps)
                elif stamp==0:
                    stamp=1000*len(frames)/fps
                if not np.isfinite(stamp) or (frames and round(stamp)<=previous):
                    raise ValueError('Non-monotonic video timestamps. Use CFR input')
                previous=round(stamp)
                rgb=cv2.cvtColor(img,cv2.COLOR_BGR2RGB)
                result=pose.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB,data=rgb),
                                            previous)
                values=np.full((33,4),np.nan)
                if result.pose_world_landmarks:
                    values[:]=[(v.x,-v.y,-v.z,v.visibility) for v in result.pose_world_landmarks[0]]
                frames.append(values)
        if len(frames)<5:raise ValueError('Not enough frames')
        # MPEG containers can report a nominal 25 fps for 29.97 fps content.
        # Use presentation intervals when available. Only short CFR clips
        # are supported, so a long or variable gap must not be hidden.
        fps=clock_rate(timestamps,fps)
        return np.array(frames),fps
    finally:
        cap.release()


def clock_rate(stamps,nominal):
    if len(stamps)>3 and stamps[-1]==0 and stamps[-2]>0:
        stamps=stamps[:-1]
    dt=np.diff(stamps)
    if not np.any(dt):return nominal
    step=np.median(dt)
    if not np.isfinite(dt).all() or not 8.3<=step<=1001 or np.any(dt<=0):
        raise ValueError('Non-monotonic video timestamps. Use CFR input')
    if np.max(np.abs(dt[1:]-step))>max(1.5,.12*step) or not .6*step<=dt[0]<=2.1*step:
        raise ValueError('Irregular video timestamps. Use CFR input')
    return min(120.,1000/step)


def optical(path):
    try:
        import ezc3d
    except ImportError as ex:
        raise ValueError('Optical capture requires ezc3d in the rig environment') from ex
    if Path(path).stat().st_size>64*1024**2:raise ValueError('C3D exceeds 64 MiB')
    d=ezc3d.c3d(str(path))
    params=d['parameters']['POINT']
    if params['UNITS']['value'][0].strip().lower()!='mm':
        raise ValueError('Expected CMU markers in millimetres')
    names=[k.strip().split(':')[-1].upper() for k in params['LABELS']['value']]
    pts=d['data']['points']
    rate=d['header']['points']['frame_rate']
    keys=['C7','CLAV']+[s+k for s in 'LR' for k in
          ('SHO','ELB','WRA','WRB','FWT','BWT','KNE','ANK','TOE','HEE')]
    if any(names.count(k)!=1 for k in keys):raise ValueError('Need one CMU marker set with paired wrist markers')
    p={}
    for k in keys:
        i=names.index(k)
        p[k]=pts[[1,2,0],i].T.copy()/1000
        p[k][pts[3,i]<0]=np.nan
    return p,rate


def _sample(raw,rate,fps):
    if not 1<=rate<=480 or not 1<=fps<=120:raise ValueError('Unsupported motion rate')
    n=len(next(iter(raw.values())))
    if n<5 or n>50000:raise ValueError('Unsupported capture length')
    t=np.arange(int((n-1)*fps/rate+1e-5)+1)/fps
    if not 2<=len(t)<=12000:raise ValueError('Trim capture or adjust fps')
    out={};missing={}
    for k,x in raw.items():
        if x.shape!=(n,3):raise ValueError('Inconsistent capture shape')
        valid=np.flatnonzero(np.isfinite(x).all(1))
        if len(valid)<.85*n or np.diff(np.r_[-1,valid,n]).max()-1>rate*.2:
            raise ValueError('Capture has a long tracking gap at '+k)
        missing[k]=int(n-len(valid))
        z=np.stack([np.interp(np.arange(n),valid,v[valid]) for v in x.T],1)
        z=gaussian_filter1d(z,rate*.024,axis=0,mode='nearest')
        out[k]=np.stack([np.interp(t*rate,np.arange(n),v) for v in z.T],1)
    return t,out,missing


def from_video(points):
    if points.ndim!=3 or points.shape[1:]!=(33,4):raise ValueError('Expected 33 pose landmarks')
    def marker(i):
        a=points[:,i,:3].copy()
        a[~(points[:,i,3]>=.45)]=np.nan
        return a
    return {s+k:marker(i+j) for i,s in enumerate('LR')
            for j,k in [(11,'SHO'),(13,'ELB'),(15,'WRI'),(23,'HIP'),(25,'KNE'),(27,'ANK'),(29,'HEE'),(31,'TOE')]}


def _basis(side,up):
    x=unit(side)
    z=unit(np.cross(x,up))
    return np.stack([x,np.cross(z,x),z],-1)


def _mix(a,b,w):
    delta=Rotation.from_matrix(b@a.transpose(0,2,1)).as_rotvec()
    return Rotation.from_rotvec(delta*w).as_matrix()@a


def solve(doc,raw,rate,fps,kind):
    """Map directions to a neutral auto-rig. Never rescale animated limbs."""
    times,p,gaps=_sample(raw,rate,fps)
    optical_source=kind=='c3d'
    if optical_source:
        for side in 'LR':
            p[side+'WRI']=(p[side+'WRA']+p[side+'WRB'])/2
            p[side+'HIP']=(p[side+'FWT']+p[side+'BWT'])/2
    mid=lambda k:(p['L'+k]+p['R'+k])*.5
    side=lambda k:p['L'+k]-p['R'+k]
    # A fixed, level basis retains turns instead of cancelling root yaw each frame.
    x=np.median(side('HIP')[:max(1,round(.15*fps))]+side('SHO')[:max(1,round(.15*fps))],0)
    x[1]=0
    if not optical_source and x[0]<=0:raise ValueError('Use a frontal, unmirrored start pose')
    basis=_basis(x,np.array([0.,1.,0.]))
    for k in p:p[k]=p[k]@basis
    nodes,ids,parents,idx,order=skeleton(doc)
    if len(idx)!=len(ids) or len(ids)!=23 or 'Root' not in idx or len(order)!=23:
        raise ValueError('Capture requires a neutral 23-joint Skill target')
    names={v:k for k,v in idx.items()}
    rest={};offset={}
    for i in order:
        node=nodes[i]
        if 'matrix' in node or not np.allclose(node.get('rotation',[0,0,0,1]),[0,0,0,1]) or not np.allclose(node.get('scale',[1]*3),1):
            raise ValueError('Capture requires a neutral rest frame')
        k=names[i];offset[k]=np.array(node['translation'],float)
        rest[k]=offset[k]+(rest[names[parents[i]]] if i in parents else 0)
    n=len(times)
    ident=np.tile(np.eye(3),(n,1,1))
    up=ident[:,:,1]
    hips=_basis(side('HIP'),up)
    thorax=_basis(side('SHO'),mid('SHO')-mid('HIP'))
    rot=dict(Root=ident,Hips=hips,Spine=_mix(hips,thorax,.32),Spine1=_mix(hips,thorax,.68),
             Chest=thorax,Neck=_mix(thorax,hips,.4),Head=_mix(thorax,hips,.7))
    for s in 'LR':
        tag='.'+s
        point=lambda k:p[s+k]
        for parent,chain,markers in [('Hips',('Thigh','Shin','Foot'),('HIP','KNE','ANK')),
                                      ('Chest',('UpperArm','LowerArm','Hand'),('SHO','ELB','WRI'))]:
            a,b,c=[k+tag for k in chain]
            if parent=='Chest':
                parent='Clavicle'+tag
                rot[parent]=thorax
            m,j,e=[point(k) for k in markers]
            for current,child,direction in [(a,b,j-m),(b,c,e-j)]:
                base=rot[parent]
                rot[current]=align(rotate(base,offset[child]),direction)@base
            if c.startswith('Hand'):
                # Suppress unreliable twist when digits are occluded.
                tail=np.array(nodes[idx[c]].get('extras',{}).get('tail',rest[c]+offset[c]))
                rot[c]=align(rotate(rot[b],tail-rest[c]),e-j)@rot[b]
            else:
                v=point('TOE')-point('HEE')
                rot[c]=align(hips[:,:,2],v)@hips
                rot['Toe'+tag]=rot[c]
    q=[];v=[]
    for i in ids:
        k=names[i]
        rr=rot[k] if i not in parents else rot[names[parents[i]]].transpose(0,2,1)@rot[k]
        q.append(Rotation.from_matrix(rr).as_quat())
        v.append(np.tile(offset[k],(n,1)))
    q=np.stack(q,axis=1);v=np.stack(v,axis=1)
    if optical_source:
        src=np.median([length(p[k+'HIP']-p[k+'KNE'])+length(p[k+'KNE']-p[k+'ANK']) for k in 'LR'])
        if not .25<src<2:raise ValueError('Invalid leg scale')
        scale=np.mean([length(offset['Shin.'+s])+length(offset['Foot.'+s]) for s in 'LR'])/src
        v[:,ids.index(idx['Hips'])]+=(mid('HIP')-mid('HIP')[0])*scale
    turn=2*np.degrees(np.arccos(abs((q[1:]*q[:-1]).sum(2)).clip(0,1)))
    it,ij=np.unravel_index(turn.argmax(),turn.shape)
    if turn[it,ij]>90:raise ValueError('Motion jump over 90 degrees. Check occlusion, tracking and fps.')
    return times,v,q,dict(source=kind,frames=n,source_fps=float(rate),target_joints=len(ids),
                          missing_samples=gaps,root_translation=optical_source,
                          maximum_turn_degrees=float(turn[it,ij]),turn_frame=int(it+1),joint=names[ids[ij]])


def capture(doc,path,fps,model=None,crop=None):
    if path.suffix.lower()=='.c3d':
        if model or crop:raise ValueError('Video options require a video input')
        return solve(doc,*optical(path),fps,'c3d')
    if path.suffix.lower() not in ('.mp4','.mov','.mpg','.avi','.m4v'):
        raise ValueError('Use an animated GLB, CMU C3D or a single-person video')
    points,rate=video_points(path,model,crop)
    return solve(doc,from_video(points),rate,fps,'mediapipe')
