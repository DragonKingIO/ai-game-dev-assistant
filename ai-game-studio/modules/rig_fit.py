"""A-pose landmark fit and seam-aware skin diffusion. Inputs remain in glTF axes."""
import numpy as np
from scipy import sparse


def ramp(x, a, b):
    t = np.clip((x-a)/(b-a), 0., 1.)
    return t*t*(3.-2.*t)


def fit(points, triangles):
    if not 300 <= len(points) <= 2_500_000 or not 200 <= len(triangles) <= 5_000_000:
        raise ValueError("Expected 300–2.5M vertices and 200–5M triangles")
    valid = np.bincount(triangles.reshape(-1).astype(np.int64), minlength=len(points)) > 0
    used = points[valid].astype(float)
    lo, hi = used.min(0), used.max(0)
    h = hi[1]-lo[1]
    if not (np.isfinite(used).all() and h>1.e-6 and .35 < (hi[0]-lo[0])/h < .86
            and .055 < (hi[2]-lo[2])/h < .39):
        raise ValueError("Expected a single upright humanoid in A-pose, +Y up, +Z front")
    origin = np.array([(hi[0]+lo[0])*.5,lo[1],0.])
    scale = h/1.858
    # Find the midline from the gap between the two boots. The nose or a ponytail
    # may be the deepest point of the model; neither is an ankle landmark.
    u = (used-origin)/scale
    y = u[:,1]
    shin = u[(y>.12)&(y<.30)]
    if len(shin)<8:
        raise ValueError("No separated lower legs")
    side = [shin[shin[:,0]*s>0] for s in (1,-1)]
    if min(map(len,side)) < 4 or np.percentile(abs(shin[:,0]),3)<.022:
        raise ValueError("The lower legs must be visible and separated")
    center = np.mean([np.median(b,axis=0) for b in side],axis=0)
    # Estimate the sagittal plane from boot and waist sections. Tall cuffs
    # and shin armour can shift the median calf by several centimetres.
    waist = u[(abs(y-.988)<.023)&(abs(u[:,0])<.16)]
    boots = u[abs(y-.087)<.012]
    if min(len(waist),len(boots)) >= 8:
        center[2] = np.mean([np.percentile(b[:,2],[4,96]).mean() for b in (boots,waist)])
    origin[[0,2]] += center[[0,2]]*scale
    u = (used-origin)/scale
    def section(s,y,a,b,window=.02):
        for span in (window,window*2.2):
            q=u[(abs(u[:,1]-y)<span)&(u[:,0]*s>a)&(u[:,0]*s<b)]
            if len(q)>=6:
                c=np.percentile(q,[4,96],axis=0).mean(0)
                c[1]=y
                return c
        raise ValueError(f"Unclear A-pose landmark at height {y/1.858:.2f} on side {s}")
    joints=[]
    ids={}
    def add(name,parent,pt,tip):
        ids[name]=len(joints)
        joints.append([name,ids[parent] if parent else -1,np.array(pt),np.array(tip)])
    shoulder_width=[]
    limbs={}
    for sg,suffix in [(1,'.L'),(-1,'.R')]:
        ankle=section(sg,.087,.03,.35)
        shin_top=section(sg,.37,.018,.34)
        toes=u[(u[:,1]<.095)&(u[:,0]*sg>.015)]
        reach=np.percentile(toes[:,2],98)-ankle[2]
        if reach<.065 or reach<np.percentile(ankle[2]-toes[:,2],96):
            raise ValueError("Feet must face +Z. Check mesh axes before binding")
        # Find an actual armpit gap rather than guessing the sleeve boundary.
        ar=u[(abs(u[:,1]-1.19)<.04)&(u[:,0]*sg>0)]
        xs=np.sort(ar[:,0]*sg)
        if len(xs)<10:raise ValueError("Unable to locate arm")
        splits=np.where((xs[1:]> .135)&(xs[:-1]<.39),np.diff(xs),0)
        k=splits.argmax()
        if splits[k]<.012 or k<3 or len(xs)-k<4:
            raise ValueError("Need A-pose with a gap between arms and torso")
        border=(xs[k+1]+xs[k])*.5
        elbow=section(sg,1.19,border,.67)
        fore=section(sg,1.094,border,.72)
        wrist=section(sg,1.028,max(border,abs(fore[0])-.046),.76,.012)
        palm=section(sg,.946,max(border,abs(wrist[0])-.045),.79)
        sh=u[(abs(u[:,1]-1.45)<.032)&(u[:,0]*sg>.07)]
        if len(sh)<5: raise ValueError("Unable to locate shoulder")
        half=np.percentile(sh[:,0]*sg,97)*.855
        if not .121<half<.287 or not half+.07<sg*wrist[0]<.72:
            raise ValueError("A-pose shoulder or wrist outside supported range")
        shoulder_width.append(half)
        shoulder=np.array([sg*half,1.449,np.clip(np.median(sh[:,2]),-.055,.022)])
        hip=np.array([sg*np.clip(abs(ankle[0])*.54,.074,.121),.988,-.009])
        knee=.39*hip+.61*shin_top
        knee[1]=.531
        knee[2]=.35*(hip[2]+ankle[2])+.30*shin_top[2]
        ball=np.array([.25*np.median(toes[:,0])+.75*ankle[0],.036,ankle[2]+.72*reach])
        tip=ball.copy();tip[2]=ankle[2]+reach
        limbs[suffix]=(hip,knee,ankle,ball,tip,shoulder,elbow,wrist,palm,border)
    if abs(np.diff(shoulder_width)[0])>.048:
        raise ValueError("Asymmetric stance; return to a neutral A-pose")
    add('Root',None,(0,0,0),(0,0,.075))
    trunk=[('Hips',.988,-.009),('Spine',1.078,0.),('Spine1',1.222,0.),
           ('Chest',1.334,.003),('Neck',1.495,0.),('Head',1.596,.005),('',1.792,.015)]
    for i,(name,y,z) in enumerate(trunk[:-1]):
        add(name,'Root' if i==0 else trunk[i-1][0],(0,y,z),(0,*trunk[i+1][1:]))
    for side,parts in limbs.items():
        hip,knee,ankle,ball,tip,shoulder,elbow,wrist,palm,border=parts
        s=1 if side=='.L' else -1
        for base,parent,a,b in [('Thigh','Hips',hip,knee),('Shin','Thigh',knee,ankle),
          ('Foot','Shin',ankle,ball),('Toe','Foot',ball,tip),
          ('Clavicle','Chest',[s*.034,1.454,-.008],shoulder),('UpperArm','Clavicle',shoulder,elbow),
          ('LowerArm','UpperArm',elbow,wrist),('Hand','LowerArm',wrist,palm)]:
            add(base+side,parent if parent in ('Hips','Chest') else parent+side,a,b)
    bones=[[n,j,(a*scale+origin).tolist(),(b*scale+origin).tolist()] for n,j,a,b in joints]
    return bones,limbs,origin,scale,valid


def skin(points, triangles):
    bones,limbs,origin,scale,valid=fit(points,triangles)
    ids={row[0]:i for i,row in enumerate(bones)}
    p=((points-origin)/scale).astype('f4')
    # Merge UV seams for the diffusion pass only. Never edit the rendering mesh.
    _,first,inv=np.unique(np.rint(p*40000).astype('i4'),axis=0,return_index=True,return_inverse=True)
    inv=inv.reshape(-1)
    v=p[first]
    x,y,z=v.T
    scores=np.zeros((len(v),len(bones)),'f4')
    def put(key,value):scores[:,ids[key]]=value
    # Reserve a narrow volume behind the collar for long hair.
    hair=ramp(-z,.067,.157)*ramp(y,1.31,1.53)*ramp(y,1.698,1.596)*ramp(abs(x),.162,.022)
    for side,parts in limbs.items():
        sg=1 if side=='.L' else -1
        hip,knee,ankle,ball,tip,sh,el,wr,palm,border=parts
        edge=np.interp(y,[.87,wr[1],el[1],1.336,1.46],
          [abs(palm[0])-.103,abs(wr[0])-.088,border,abs(sh[0])*.80,abs(sh[0])*.70])
        fade=.027+.067*ramp(y,1.13,1.37)
        arm=(1-hair)*ramp(x*sg,edge-fade,edge+fade)*ramp(y,1.548,1.442)*ramp(y,.790,.865)
        lower=ramp(y,el[1]+.079,el[1]-.068)
        clav=ramp(y,1.361,1.506)
        direction=wr-el
        palm_weight=ramp((v-wr)@(direction/np.linalg.norm(direction)),-.03,.027)
        for k,q in [('Clavicle',clav),('UpperArm',(1-clav)*(1-lower)),
                    ('LowerArm',lower*(1-palm_weight)),('Hand',lower*palm_weight)]:
            put(k+side,arm*q)
        # Transfer the centre seam into the pelvis before the legs diverge.
        mid=ramp(y,.705,.935)
        span=.017+.070*mid
        top=hip[1]-.078*ramp(abs(x),.135,.012)
        leg=(1-arm)*ramp(y,top+.087,top-.139)*ramp(x*sg,-span,span)
        # The inside of a bent knee needs a longer blend over bulky clothing.
        # Avoid a foldover from interpolating two rotations across a thin band.
        width=.163+.169*ramp(knee[2]-z,-.105,.073)
        t=np.clip((knee[1]-y)/width,-1.,1.)
        calf=.5+.625*t-.125*t**5
        boot=ramp(y,ankle[1]+.056,ankle[1]-.023)
        toe=ramp(z,ball[2]-.046,ball[2]+.027)
        for k,q in [('Thigh',1-calf),('Shin',calf*(1-boot)),('Foot',calf*boot*(1-toe)),('Toe',calf*boot*toe)]:
            put(k+side,leg*q)
    trunk=np.maximum(0,1-scores.sum(1))
    head=trunk*hair
    trunk-=head
    for name,lo,hi in [('Hips',1.035,1.16),('Spine',1.157,1.291),('Spine1',1.302,1.368),
                      ('Chest',1.475,1.546),('Neck',1.547,1.59)]:
        q=trunk*(1-ramp(y,lo,hi))
        put(name,q)
        trunk-=q
    put('Head',head+trunk)
    f=inv[triangles].astype('i4')
    n=len(v)
    graph=sparse.csr_matrix((np.ones(f.size,'f4'),(f.ravel(),f[:,[1,2,0]].ravel())),shape=(n,n))
    graph=graph+graph.T
    graph.data.fill(1)
    deg=np.asarray(graph.sum(axis=1)).reshape(-1)
    graph=sparse.diags(1/np.maximum(1,deg))@graph
    # Keep the smooth analytic knee gradient on irregular fine tessellation.
    # Uneven one-ring spacing can otherwise introduce a local fold.
    blur=(.38*ramp(abs(y-.531),.14,.24)).astype('f4')[:,None]
    for _ in range(3):
        scores+=blur*((graph@scores)-scores)
    joint_ids=np.argpartition(-scores,3,axis=1)[:,:4].copy()
    weights=np.take_along_axis(scores,joint_ids,axis=1)
    weights/=weights.sum(axis=1,keepdims=True)
    if not np.isfinite(weights).all() or weights.min()<0:raise ValueError("Invalid weights")
    out_ids=joint_ids[inv].astype('u2')
    out_weights=weights[inv].astype('f4')
    out_ids[~valid]=0
    out_weights[~valid]=[1,0,0,0]
    return bones,out_ids,out_weights,dict(vertices=len(points),triangles=len(triangles),
           graph_vertices=n,unused_vertices=int((~valid).sum()),height_m=scale*1.858,
           joints=len(bones),normalization_error=float(abs(out_weights.sum(1)-1).max()))

