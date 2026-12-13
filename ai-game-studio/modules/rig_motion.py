"""Resample a glTF action and fit it to an automatically bound upright character."""
import re
import numpy as np
from scipy.spatial.transform import Rotation, Slerp
from rig_glb import access

SIDES=('.L','.R')
BASE=('Hips','Spine','Spine1','Chest','Neck','Head')
LIMBS=('Thigh','Shin','Foot','Toe','Clavicle','UpperArm','LowerArm','Hand')
MIX=dict(zip(('upleg','leg','foot','toebase','shoulder','arm','forearm','hand'),LIMBS))

def semantic(name):
    name=re.sub(r'^mixamorig\d*:?','',name,flags=re.I)
    if name in ('Root',*BASE):return name
    if name=='Spine2':return 'Chest'
    for label,s in [('Left','.L'),('Right','.R')]:
        if name.startswith(label):return MIX.get(name[len(label):].lower(),'')+s
        if name.endswith(s) and name[:-2] in LIMBS:return name
    return None


def rotate(r,x):return np.einsum('...ij,...j->...i',r,x)
def length(a):return np.linalg.norm(a,axis=-1)
def unit(a):
    h=length(a)
    if np.any(h<1e-8):raise ValueError('Degenerate bone or missing bend pole')
    return a/h[...,None]


def align(a,b):
    """Minimum swing, leaving the twist of the source intact."""
    x=unit(a); y=unit(b)
    axis=np.cross(x,y)
    c=(x*y).sum(-1)
    if np.any(c<-.99995):raise ValueError('Inverted rest-pose limb. Check axes and landmark names.')
    q=np.concatenate([axis,1+c[...,None]],axis=-1)
    return Rotation.from_quat(q).as_matrix()


def skeleton(doc):
    if len(doc.get('skins',[]))!=1:raise ValueError('Expected one humanoid skin')
    nodes=doc['nodes']; ids=doc['skins'][0]['joints']
    if not 1<=len(ids)<=512 or len(nodes)>4096:raise ValueError('Skeleton too large')
    parents={}; lookup={}
    for i,n in enumerate(nodes):
        for k in n.get('children',[]):
            if k in parents or not 0<=k<len(nodes):raise ValueError('Invalid node hierarchy')
            parents[k]=i
    for i in ids:
        if type(i)!=int or not 0<=i<len(nodes):raise ValueError('Invalid joint index')
        name=semantic(nodes[i].get('name',''))
        if name and name not in SIDES:
            if name in lookup:raise ValueError('Ambiguous joint '+name)
            lookup[name]=i
    missing=set(BASE).union(k+s for k in LIMBS for s in SIDES)-set(lookup)
    if missing:raise ValueError('Missing source or target joints: '+', '.join(sorted(missing)))
    order=[]
    for k in lookup.values():
        stack=[]
        while k is not None and k not in order:
            if k in stack or len(stack)>80:raise ValueError('Cycle or excessive rig depth')
            stack.append(k);k=parents.get(k)
        order.extend(reversed(stack))
    return nodes,ids,parents,lookup,order


def read_action(doc,buf,clip,fps):
    nodes,_,parents,b,order=skeleton(doc)
    if not 0<=clip<len(doc.get('animations',[])):raise ValueError('No such source animation')
    ani=doc['animations'][clip]
    tracks={};end=0
    for c in ani['channels']:
        idx=c['target'].get('node');path=c['target']['path']
        if idx not in order:continue
        if path not in ('translation','rotation','scale'):raise ValueError('Unsupported track '+path)
        if (idx,path) in tracks:raise ValueError('Duplicate animation channel')
        s=ani['samplers'][c['sampler']]
        u=access(doc,buf,s['input']).astype(float).ravel()
        v=access(doc,buf,s['output']).astype(float)
        mode=s.get('interpolation','LINEAR')
        if mode not in ('LINEAR','STEP') or not len(u) or len(u)>100000 or v.shape!=(len(u),4 if path=='rotation' else 3):
            raise ValueError('Need sampled or linear tracks. Bake cubic actions first.')
        if u[0]<0 or np.any(np.diff(u)<=0) or not (np.isfinite(v).all() and np.isfinite(u).all()):
            raise ValueError('Invalid timeline')
        if path=='scale':
            if not np.allclose(v,1):raise ValueError('Apply animated bone scale first')
            continue
        tracks[idx,path]=(u,v,mode)
        end=max(end,u[-1])
    if end<=0 or end*fps>12000:raise ValueError('Empty motion or over 12,000 frames')
    count=int(round(end*fps))+1
    if count<2:raise ValueError('Motion too short at this sampling rate')
    times=np.linspace(0,end,count)
    def channel(i,key,default):
        base=np.asarray(nodes[i].get(key,default),float)
        if base.shape!=(len(default),) or not np.isfinite(base).all():raise ValueError('Malformed transform')
        if (i,key) not in tracks:return np.broadcast_to(base,(count+1,len(base)))
        u,v,mode=tracks[i,key]
        t=np.clip(times,u[0],u[-1])
        if mode=='STEP' or len(u)==1:
            a=v[np.searchsorted(u,t,side='right')-1]
        elif key=='rotation':
            a=Slerp(u,Rotation.from_quat(v))(t).as_quat()
        else:a=np.stack([np.interp(t,u,m) for m in v.T],axis=-1)
        return np.vstack([base,a])
    pos={};rot={}
    for i in order:
        n=nodes[i]
        if 'matrix' in n or not np.allclose(n.get('scale',[1]*3),1):
            raise ValueError('Bake transforms to unit-scale TRS before transfer')
        v=channel(i,'translation',[0,0,0])
        m=Rotation.from_quat(channel(i,'rotation',[0,0,0,1])).as_matrix()
        if i in parents:
            a=parents[i];v=pos[a]+rotate(rot[a],v);m=rot[a]@m
        pos[i]=v;rot[i]=m
    return times,{k:pos[i] for k,i in b.items()},{k:rot[i][1:]@rot[i][0].T for k,i in b.items()}


def retarget(target,source,buf,clip=0,fps=30):
    if not 1<=fps<=120:raise ValueError('fps must be in 1..120')
    nodes,ids,par,b,order=skeleton(target)
    if 'Root' not in b or len(ids)!=len(b) or len(ids)!=len(order):
        raise ValueError('Target must be an auto-rig output')
    target_names={i:k for k,i in b.items()}
    offsets={};rest={}
    for i in order:
        n=nodes[i]
        if 'matrix' in n or not np.allclose(n.get('rotation',[0,0,0,1]),[0,0,0,1]) or not np.allclose(n.get('scale',[1]*3),1):
            raise ValueError('Target must use the neutral auto-rig rest frame')
        k=target_names[i]
        offsets[k]=np.array(n['translation'],float)
        rest[k]=offsets[k]+(rest[target_names[par[i]]] if i in par else 0.)
    times,src,r=read_action(source,buf,clip,fps)
    if not (src['Thigh.L'][0,0]>src['Thigh.R'][0,0] and src['Head'][0,1]>src['Hips'][0,1]
            and src['Toe.L'][0,2]>src['Foot.L'][0,2]):
        raise ValueError('Expected source rest pose in +Y up, +Z forward coordinates')
    def height(d):return d['Hips'][1]-.5*(d['Foot.L'][1]+d['Foot.R'][1])
    d0={k:x[0] for k,x in src.items()}
    ratio=height(rest)/height(d0)
    if not np.isfinite(ratio) or not 0<ratio<10000:raise ValueError('Invalid leg scale')
    n=len(times)
    R={'Root':r.get('Root',np.broadcast_to(np.eye(3),(n,3,3)))}
    T={'Root':np.tile(rest['Root'],(n,1))}
    if 'Root' in src:T['Root']+=(src['Root'][1:]-d0['Root'])*ratio
    T['Hips']=rest['Hips']+(src['Hips'][1:]-d0['Hips'])*ratio
    for k in BASE:
        R[k]=r[k]
        if k!='Hips':
            parent=target_names[par[b[k]]]
            T[k]=T[parent]+rotate(R[parent],offsets[k])
    residual={}
    adjustment={}
    for s in SIDES:
        clav='Clavicle'+s
        R[clav]=r[clav]
        T[clav]=T['Chest']+rotate(R['Chest'],offsets[clav])
        for arm in (False,True):
            a,j,e=[k+s for k in (('UpperArm','LowerArm','Hand') if arm else ('Thigh','Shin','Foot'))]
            parent=clav if arm else 'Hips'
            A=T[parent]+rotate(R[parent],offsets[a])
            l1,l2=length(offsets[j]),length(offsets[e])
            # Preserve hip-relative wrist contact and world-space foot trajectories.
            wanted=rest['Hips']+ratio*(src[e][1:]-d0['Hips'])
            desired=wanted.copy()
            pole=src[j][1:]-src[a][1:]
            if arm:
                # Move the shoulder by rotating (never translating) the clavicle.
                # Concentrate the change near the edge of the reach envelope.
                reach=l1+l2
                D=length(wanted-A)
                span=A-T[clav]
                # Only compensate if mapped arm lengths exceed this rig.
                # A natural full reach on a matched skeleton stays unchanged.
                animated=ratio*(length(pole)+length(src[e][1:]-src[j][1:]))
                stretch=np.clip((animated/reach-1.)/0.03,0.,1.)
                stretch=stretch**2*(3-2*stretch)
                towards=wanted-T[clav]
                axis_span=unit(span)
                normal=np.cross(axis_span,towards)
                sin=length(normal)
                theta=np.arctan2(sin,(axis_span*towards).sum(-1))
                u=np.clip((D/reach-.88)/.20,0.,1.)
                swing=stretch*u*u*(3-2*u)*np.minimum(theta,np.deg2rad(22))
                # Collinear goals offer no preferred swing axis.
                axis=normal/np.maximum(sin,1e-4*reach)[:,None]
                change=Rotation.from_rotvec(axis*swing[:,None]).as_matrix()
                R[clav]=change@R[clav]
                A=T[clav]+rotate(change,span)
                # Keep a soft elbow bend at full extension. Below the transition
                # wrist contacts stay exact. Avoid a straight-arm lock and a kink.
                D=length(wanted-A)
                margin=0.085*reach
                above=np.maximum(D-(reach-margin),0.)
                projected=np.minimum(D,reach-margin)+margin*(-np.expm1(-above/margin))
                wanted+=unit(wanted-A)*((projected-D)*stretch)[:,None]
            axis=unit(wanted-A)
            dist=np.clip(length(wanted-A),abs(l1-l2)+1e-6*ratio,(l1+l2)*.99998)
            E=A+axis*dist[:,None]
            bend=pole-axis*(pole*axis).sum(-1,keepdims=True)
            # A near-straight limb has an indeterminate pole. Transport the last good one.
            for t in np.nonzero(length(bend)<.005*l1/ratio)[0]:
                hint=bend[t-1] if t else np.array([0.,0.,-1. if arm else 1.])
                bend[t]=hint-axis[t]*np.dot(hint,axis[t])
            x=(l1*l1-l2*l2+dist*dist)/(2*dist)
            J=A+x[:,None]*axis+np.sqrt(np.maximum(l1*l1-x*x,0))[:,None]*unit(bend)
            T[a],T[j],T[e]=A,J,E
            for bone,child,vec in [(a,j,J-A),(j,e,E-J)]:
                R[bone]=align(rotate(r[bone],offsets[child]),vec)@r[bone]
            R[e]=r[e]
            if arm:
                # A stretched source can leave the palm pointing across the
                # adjusted forearm. Ease only the excess swing, keeping twist.
                meta=nodes[b[e]].get('extras')
                if isinstance(meta,dict) and 'tail' in meta:
                    tail=np.asarray(meta['tail'],float)
                    if tail.shape!=(3,) or not np.isfinite(tail).all():
                        raise ValueError('Invalid hand tail')
                    if length(tail-rest[e])>1.e-6*reach:
                        palm=unit(rotate(r[e],tail-rest[e]))
                        forearm=unit(E-J)
                        normal=np.cross(palm,forearm)
                        angle=np.arctan2(length(normal),(palm*forearm).sum(-1))
                        beyond=np.maximum(angle-np.deg2rad(8),0.)
                        excess=beyond+np.deg2rad(9)*np.expm1(-beyond/np.deg2rad(9))
                        open_arm=np.clip((dist/reach-.72)/.18,0.,1.)
                        lateral=abs(((E-T["Chest"])*R["Chest"][:,:,0]).sum(-1))
                        free=np.clip((lateral/reach-.2)/.27,0.,1.)
                        follow=stretch*open_arm**2*(3.-2.*open_arm)*free**2*(3.-2.*free)
                        turn=follow*np.minimum(excess,np.deg2rad(18))
                        correction=normal*(turn/length(normal).clip(.01))[:,None]
                        R[e]=Rotation.from_rotvec(correction).as_matrix()@R[e]
            if not arm:
                toe='Toe'+s
                R[toe]=r[toe]
                T[toe]=E+rotate(R[e],offsets[toe])
            adjustment[e]=float(length(E-desired).max())
            residual[e]=float(length(E-wanted).max())
    rotations=[];local=[]
    for i in ids:
        k=target_names[i]
        if i in par:
            parent=target_names[par[i]]
            inv=R[parent].transpose(0,2,1)
            q=inv@R[k]
            v=rotate(inv,T[k]-T[parent])
            if k!='Hips':
                if not np.allclose(v,offsets[k],atol=1.e-5*ratio):raise ValueError('Unexpected bone length change: '+k)
                v[:]=offsets[k]
        else:q=R[k];v=T[k]
        rotations.append(Rotation.from_matrix(q).as_quat());local.append(v)
    rot=np.stack(rotations,1)
    dots=(rot[1:]*rot[:-1]).sum(-1)
    turn=2*np.degrees(np.arccos(abs(dots).clip(0,1)))
    ti,ji=np.unravel_index(np.argmax(turn),turn.shape)
    rot[1:]*=np.cumprod(np.where(dots<0,-1,1),axis=0)[...,None]
    return times,np.stack(local,1),rot,dict(frames=n,source_joints=len(source['skins'][0]['joints']),
        target_joints=len(ids),scale=float(ratio),max_reach_error=residual,max_source_adjustment_m=adjustment,
        maximum_turn_degrees=float(turn[ti,ji]),turn_frame=int(ti+1),joint=target_names[ids[ji]])

