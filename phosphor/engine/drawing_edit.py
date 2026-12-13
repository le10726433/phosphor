"""Pure geometric edits for immutable custom drawings and freehand strokes."""
from dataclasses import replace
import numpy as np
from phosphor.engine.custom_shape import Drawing,Curve,paths
from phosphor.engine.drawing_motion import reconcile

ALIGN_MODES = ('left', 'hcenter', 'right', 'top', 'vcenter', 'bottom')


def _indices(drawing,indices):
    try:chosen=set(indices)
    except TypeError as error:raise ValueError('Select valid drawing segments.') from error
    if any(not isinstance(k,(int,np.integer)) or not 0<=k<len(drawing.segments) for k in chosen):
        raise ValueError('Select valid drawing segments.')
    return chosen


def groups(drawing, indices) -> tuple[frozenset, ...]:
    """Return whole connected shapes in segment order."""
    remaining=_indices(drawing,indices);result=[]
    while remaining:
        component=drawing.connected((min(remaining),))
        result.append(component);remaining.difference_update(component)
    return tuple(sorted(result,key=min))


def bounds(drawing, indices) -> tuple[float, float, float, float]:
    """Measure drawn paths, including the tessellated extent of curves."""
    chosen=_indices(drawing,indices)
    if not chosen:raise ValueError('Select a shape first.')
    drawn=paths(drawing);points=np.concatenate([drawn[k] for k in sorted(chosen)])
    return tuple(float(x) for x in (*points.min(axis=0),*points.max(axis=0)))


def align(drawing, indices, mode) -> Drawing:
    if mode not in ALIGN_MODES:raise ValueError('Choose a valid alignment mode.')
    shapes=groups(drawing,indices)
    if len(shapes)<2:raise ValueError('Select at least two shapes to align.')
    axis=0 if mode in ALIGN_MODES[:3] else 1
    def coordinate(box):
        if mode in ('left','bottom'):return box[axis]
        if mode in ('right','top'):return box[axis+2]
        return (box[axis]+box[axis+2])/2
    target=coordinate(bounds(drawing,set().union(*shapes)));result=drawing
    for shape in shapes:
        delta=[0.,0.];delta[axis]=target-coordinate(bounds(drawing,shape))
        result=result.translate(shape,delta)
    return reconcile(result).validate()


def distribute(drawing, indices, axis) -> Drawing:
    if axis not in ('x','y'):raise ValueError('Choose the x or y axis.')
    shapes=groups(drawing,indices)
    if len(shapes)<3:raise ValueError('Select at least three shapes to distribute.')
    dimension=0 if axis=='x' else 1
    measured=sorted(((shape,bounds(drawing,shape)) for shape in shapes),key=lambda item:item[1][dimension])
    sizes=[box[dimension+2]-box[dimension] for _,box in measured]
    span=measured[-1][1][dimension+2]-measured[0][1][dimension]
    gap=(span-sum(sizes))/(len(shapes)-1)
    cursor=measured[0][1][dimension]+sizes[0]+gap;result=drawing
    for k,(shape,box) in enumerate(measured[1:-1],1):
        delta=[0.,0.];delta[dimension]=cursor-box[dimension]
        result=result.translate(shape,delta);cursor+=sizes[k]+gap
    return reconcile(result).validate()


def _corner(drawing,node,amount,rounded):
    incident=[edge for edge in drawing.edges if node in edge]
    notice='Select a corner where two straight lines meet.'
    if len(incident)!=2 or any(node in c.nodes for c in drawing.curves):raise ValueError(notice)
    positions={i:np.array((x,y),dtype=float) for i,x,y in drawing.nodes}
    if node not in positions:raise ValueError(notice)
    corner=positions[node]
    vectors=np.array([positions[next(i for i in edge if i!=node)]-corner for edge in incident])
    lengths=np.linalg.norm(vectors,axis=1)
    if np.any(lengths<=1e-8):raise ValueError(notice)
    units=vectors/lengths[:,None]
    theta=float(np.arccos(np.clip(np.dot(*units),-1.,1.)))
    if abs(np.pi-theta)<1e-6:
        raise ValueError('The lines at this corner are straight; there is nothing to round.')
    if theta<=0:raise ValueError(notice)
    size_notice='The radius is too large for these lines.' if rounded else 'The distance is too large for these lines.'
    try:amount=float(amount)
    except (TypeError,ValueError,OverflowError) as error:raise ValueError(size_notice) from error
    cut=amount/np.tan(theta/2) if rounded else amount
    if not np.isfinite(amount) or amount<=0 or cut<=1e-6 or cut>=min(lengths)-1e-6:
        raise ValueError(size_notice)
    first=max(positions)+1;second=first+1
    tangent=corner+cut*units
    added=tuple((i,float(p[0]),float(p[1])) for i,p in zip((first,second),tangent))
    substitutions={incident[0]:first,incident[1]:second}
    edges=tuple(tuple(substitutions[edge] if i==node else i for i in edge) if edge in substitutions else edge for edge in drawing.edges)
    curves=drawing.curves
    if rounded:
        bisector=units.sum(axis=0);bisector/=np.linalg.norm(bisector)
        middle=corner+bisector*(amount/np.sin(theta/2)-amount)
        added+=((first+2,float(middle[0]),float(middle[1])),)
        curves=(*curves,Curve('Arc',(first,first+2,second)))
    else:edges=(*edges,(first,second))
    def remap(records):
        return tuple(replace(record,nodes=tuple(sorted((set(record.nodes)-{node})|{first,second}))) if node in record.nodes else record for record in records)
    result=replace(drawing,nodes=tuple(n for n in drawing.nodes if n[0]!=node)+added,
                   edges=edges,curves=curves,styles=remap(drawing.styles),
                   guides=remap(drawing.guides),attachments=remap(drawing.attachments))
    return reconcile(result).validate()


def fillet(drawing, node, radius) -> Drawing:
    return _corner(drawing,node,radius,True)


def chamfer(drawing, node, distance) -> Drawing:
    return _corner(drawing,node,distance,False)


def simplify_stroke(points, tolerance, max_points=256) -> np.ndarray:
    """Simplify with iterative RDP, increasing tolerance to meet the point budget."""
    try:
        points=np.asarray(points,dtype=float);tolerance=float(tolerance)
    except (TypeError,ValueError,OverflowError) as error:raise ValueError('Use finite stroke points and tolerance.') from error
    if points.ndim!=2 or points.shape[1]!=2 or not np.all(np.isfinite(points)):
        raise ValueError('Use finite two-dimensional stroke points.')
    if not np.isfinite(tolerance) or tolerance<0:raise ValueError('Use a non-negative finite tolerance.')
    if not isinstance(max_points,(int,np.integer)) or max_points<2:raise ValueError('Keep at least two stroke points.')
    kept=[]
    for point in points:
        if not kept or np.linalg.norm(point-kept[-1])>=1e-9:kept.append(point)
    if len(kept)<2:raise ValueError('Draw a longer stroke.')
    kept[-1]=points[-1];points=np.array(kept,dtype=float)
    while True:
        selected={0,len(points)-1};stack=[(0,len(points)-1)]
        while stack:
            start,end=stack.pop()
            if end-start<2:continue
            chord=points[end]-points[start];length=np.linalg.norm(chord)
            offset=points[start+1:end]-points[start]
            distances=np.linalg.norm(offset,axis=1) if length==0 else np.abs(offset[:,0]*(chord[1]/length)-offset[:,1]*(chord[0]/length))
            index=int(np.argmax(distances))
            if distances[index]>tolerance:
                middle=start+1+index;selected.add(middle)
                stack.extend(((start,middle),(middle,end)))
        if len(selected)<=max_points:return points[sorted(selected)].copy()
        tolerance=max(tolerance*2,1e-9)
