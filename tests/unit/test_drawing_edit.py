"""Qt-free geometry and metadata contracts for drawing edits."""
import unittest
from dataclasses import replace
import numpy as np
from phosphor.engine.custom_shape import Drawing,Curve
from phosphor.engine.curve_geometry import arc_parameters
from phosphor.engine.drawing_motion import Guide,Attachment
from phosphor.engine.stroke_style import set_style
from phosphor.engine.drawing_edit import ALIGN_MODES,groups,bounds,align,distribute,chamfer,fillet,simplify_stroke


def boxes(rectangles):
    nodes=[];edges=[]
    for x,y,w,h in rectangles:
        first=len(nodes)
        nodes.extend((first+k,float(a),float(b)) for k,(a,b) in enumerate(((x,y),(x+w,y),(x+w,y+h),(x,y+h))))
        edges.extend((first+k,first+(k+1)%4) for k in range(4))
    return Drawing(nodes=tuple(nodes),edges=tuple(edges)).validate()


class DrawingEditTests(unittest.TestCase):
    def setUp(self):
        self.corner=Drawing(nodes=((0,0.,0.),(1,1.,0.),(2,0.,1.)),edges=((1,0),(0,2))).validate()

    def test_groups_and_bounds(self):
        drawing=boxes(((0,0,1,1),(3,3,1,1)))
        drawing=replace(drawing,nodes=(*drawing.nodes,(8,6.,0.),(9,8.,0.)),curves=(Curve('Circle',(8,9)),)).validate()
        self.assertEqual(groups(drawing,{8,4,0,1}),(frozenset(range(4)),frozenset(range(4,8)),frozenset((8,))))
        self.assertEqual(groups(drawing,()),())
        np.testing.assert_allclose(bounds(drawing,(8,)),(4,-2,8,2),atol=2e-3)

    def test_align_each_mode(self):
        drawing=boxes(((0,0,1,2),(3,4,2,3),(8,-2,3,1)))
        shapes=groups(drawing,range(12));before=[bounds(drawing,g) for g in shapes]
        for mode in ALIGN_MODES:
            with self.subTest(mode=mode):
                result=align(drawing,range(12),mode);after=[bounds(result,g) for g in shapes]
                axis=0 if mode in ALIGN_MODES[:3] else 1
                def coordinate(b):
                    if mode in ('left','bottom'):return b[axis]
                    if mode in ('right','top'):return b[axis+2]
                    return (b[axis]+b[axis+2])/2
                np.testing.assert_allclose([coordinate(b) for b in after],coordinate(after[0]),atol=1e-9,rtol=0)
                target=bounds(drawing,range(12))
                self.assertAlmostEqual(coordinate(after[0]),coordinate(target),places=9)
                for old,new in zip(before,after):
                    self.assertEqual((old[1-axis],old[3-axis]),(new[1-axis],new[3-axis]))
        with self.assertRaisesRegex(ValueError,'at least two'):align(drawing,(0,),'left')
        with self.assertRaises(ValueError):align(drawing,range(12),'unknown')
        self.assertEqual(drawing,boxes(((0,0,1,2),(3,4,2,3),(8,-2,3,1))))

    def test_distribute_equal_gaps(self):
        for axis in ('x','y'):
            for end in (12,3):
                rectangles=((0,1,2,1),(4,2,1,2),(7,3,3,1),(end,4,2,2))
                if axis=='y':rectangles=tuple((y,x,h,w) for x,y,w,h in rectangles)
                drawing=boxes(rectangles);shapes=groups(drawing,range(16));d=0 if axis=='x' else 1
                shapes=sorted(shapes,key=lambda g:bounds(drawing,g)[d])
                result=distribute(drawing,range(16),axis);after=[bounds(result,g) for g in shapes]
                gaps=[b[d]-a[d+2] for a,b in zip(after,after[1:])]
                np.testing.assert_allclose(gaps,gaps[0],atol=1e-9,rtol=0)
                for g in (shapes[0],shapes[-1]):self.assertEqual(bounds(result,g),bounds(drawing,g))
                for g in shapes:
                    old=bounds(drawing,g);new=bounds(result,g)
                    self.assertEqual((old[1-d],old[3-d]),(new[1-d],new[3-d]))
        with self.assertRaisesRegex(ValueError,'at least three'):distribute(drawing,(0,4),'x')

    def test_chamfer_right_angle(self):
        result=chamfer(self.corner,0,.25)
        self.assertNotIn(0,{n[0] for n in result.nodes})
        self.assertEqual(result.edges,((1,3),(4,2),(3,4)))
        np.testing.assert_allclose([n[1:] for n in result.nodes[-2:]],((.25,0),(0,.25)))
        self.assertIs(result.validate(),result)
        for distance in (1,0,-1,float('nan')):
            with self.assertRaisesRegex(ValueError,'distance'):chamfer(self.corner,0,distance)
        branch=replace(self.corner,nodes=(*self.corner.nodes,(3,-1.,0.)),edges=(*self.corner.edges,(0,3)))
        on_arc=replace(self.corner,curves=(Curve('Arc',(1,0,2)),))
        for drawing in (branch,on_arc):
            with self.assertRaisesRegex(ValueError,'two straight'):chamfer(drawing,0,.2)

    def test_fillet_right_angle(self):
        result=fillet(self.corner,0,.2);curve=result.curves[-1]
        positions={i:np.array((x,y)) for i,x,y in result.nodes}
        center,radius,_,_=arc_parameters([positions[i] for i in curve.nodes])
        self.assertAlmostEqual(radius,.2,places=9)
        for tangent,end in ((curve.nodes[0],1),(curve.nodes[-1],2)):
            self.assertAlmostEqual(float(np.dot(center-positions[tangent],positions[end]-positions[tangent])),0.,places=9)
        np.testing.assert_allclose(positions[curve.nodes[1]],(.2-.2/np.sqrt(2),)*2,atol=1e-9)
        straight=replace(self.corner,nodes=((0,0.,0.),(1,1.,0.),(2,-1.,0.)))
        with self.assertRaisesRegex(ValueError,'nothing to round'):fillet(straight,0,.2)
        with self.assertRaisesRegex(ValueError,'radius'):fillet(self.corner,0,1.)
        self.assertEqual(self.corner.nodes,((0,0.,0.),(1,1.,0.),(2,0.,1.)))

    def test_fillet_keeps_style(self):
        drawing=set_style(self.corner,(0,),bold=.05)
        drawing=replace(drawing,nodes=(*drawing.nodes,(10,2.,0.),(11,3.,0.)),edges=(*drawing.edges,(10,11)),
                        guides=(Guide('guide',(10,11),'Path'),),attachments=(Attachment('guide',(0,1,2),(0.,0.),0.),)).validate()
        result=fillet(drawing,0,.2)
        expected=tuple(sorted(result.node_ids(result.connected((0,)))))
        self.assertGreater(result.styles[0].bold,0)
        for record in (*result.styles,*result.attachments):self.assertEqual(record.nodes,expected)
        result.validate();self.assertIn(0,drawing.styles[0].nodes)
        guide=replace(self.corner,guides=(Guide('guide',(0,1,2),'Path'),)).validate()
        result=fillet(guide,0,.2)
        self.assertEqual(result.guides[0].nodes,tuple(sorted(n[0] for n in result.nodes)))

    def test_simplify_stroke(self):
        x=np.linspace(0,1,1000);line=np.column_stack((x,.001*np.sin(100*x)))
        result=simplify_stroke(line,.01)
        np.testing.assert_array_equal(result,line[[0,-1]])
        angles=np.linspace(0,2*np.pi,20000);circle=np.column_stack((np.cos(angles),np.sin(angles)))
        result=simplify_stroke(circle,1e-5,max_points=64)
        self.assertLessEqual(len(result),64);self.assertGreaterEqual(len(result),2)
        np.testing.assert_array_equal(result[[0,-1]],circle[[0,-1]])
        self.assertEqual(result.dtype,np.dtype(float))
        with self.assertRaisesRegex(ValueError,'longer stroke'):simplify_stroke([(1,1)]*10,.01)
        for tolerance in (-1,float('nan')):
            with self.assertRaises(ValueError):simplify_stroke(line,tolerance)
        with self.assertRaises(ValueError):simplify_stroke(line,.01,max_points=1)
        np.testing.assert_array_equal(simplify_stroke([(0,0),(0,0),(1,0),(1,0)],0),((0,0),(1,0)))
