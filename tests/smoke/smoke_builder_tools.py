"""Native/--headless Pen, Freehand, alignment and corner editing."""
import _path  # noqa: F401  (makes the phosphor package importable)
import os,sys
if '--headless' in sys.argv:os.environ['QT_QPA_PLATFORM']='offscreen'
from types import SimpleNamespace
import numpy as np
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt,QPoint
from PySide6.QtTest import QTest
from phosphor.editor import qt_app as q
from phosphor.engine.custom_shape import Drawing,bezier_handles
from phosphor.engine.drawing_edit import bounds,groups
q.configure_graphics();app=QApplication([]);w=q.Window(SimpleNamespace(scene=None,ready_file=None,workspace='Sandbox'));w.show();QTest.qWait(100)
w.open_builder();QTest.qWait(100);b=w.builder
def pixel(p):return QPoint(*map(round,b.canvas.pixel(p)))
def click(p,mods=Qt.KeyboardModifier.NoModifier):QTest.mouseClick(b.view,Qt.MouseButton.LeftButton,mods,pixel(p))
def drag(a,c,mods=Qt.KeyboardModifier.NoModifier):
    QTest.mousePress(b.view,Qt.MouseButton.LeftButton,mods,pixel(a))
    QTest.mouseMove(b.view,pixel(c),30)
    QTest.mouseRelease(b.view,Qt.MouseButton.LeftButton,mods,pixel(c))
def positions():return {i:np.array((x,y)) for i,x,y in b.drawing.nodes}

b.begin(Drawing('Pen'));b.set_tool('Pen');QTest.qWait(50)
click((-.6,0));click((-.6,0))
assert len(b.pen)==1 and b.notice.text()=='That point is already on this curve.'
drag((0,.4),(.3,.4));click((.6,0))
assert b.finish_button.isEnabled() and len(b.pen)==3
anchors=tuple(n[0] for n in b.pen);before=b.drawing
click((0,.4))
assert tuple(n[0] for n in b.pen)==anchors and b.drawing==before
assert b.notice.text()=='That point is already on this curve.'
QTest.keyClick(b.view,Qt.Key.Key_Return)
assert len(b.drawing.curves)==1 and not b.pen
curve=b.drawing.curves[0];coords=positions()
assert curve.kind=='Bezier' and len(curve.nodes)==7 and len(b.drawing.nodes)==7
np.testing.assert_allclose(coords[curve.nodes[2]]+coords[curve.nodes[4]],2*coords[curve.nodes[3]],atol=1e-9)
assert np.linalg.norm(coords[curve.nodes[4]]-coords[curve.nodes[3]])>.2
b.drawing.validate();pen_drawing=b.drawing
b.undo();assert not b.drawing.nodes and not b.drawing.curves
click((-.6,0));click((0,.4));click((.6,0));click((-.6,0))
curve=b.drawing.curves[0]
assert curve.kind=='Bezier' and curve.nodes[0]==curve.nodes[-1] and len(curve.nodes)==10
b.drawing.validate();b.undo();assert not b.drawing.curves

# Anchors snap to existing nodes, but handles neither attract nor join nodes.
b.begin(pen_drawing);b.set_tool('Select');QTest.qWait(50)
curve=b.drawing.curves[0];handle=curve.nodes[4];coords=positions();target=coords[curve.nodes[-1]]
assert handle in bezier_handles(b.drawing)
assert b.nearest(b.canvas.pixel(coords[handle]),Qt.KeyboardModifier.NoModifier) is None
count=len(b.drawing.nodes);start=coords[handle].copy()
drag(start,target+np.array((.01,.01)))
assert len(b.drawing.nodes)==count and handle in positions()
assert np.linalg.norm(positions()[handle]-start)>.1
assert b.selected==handle and b.snap_target is None
assert not b.delete_button.isEnabled()
before=b.drawing;b.notice.clear();past=len(b.past)
QTest.keyClick(b.view,Qt.Key.Key_Delete)
assert b.drawing==before and b.selected==handle and len(b.past)==past
assert b.notice.text()=='Delete the anchor point, not its handle.'
b.drawing.validate();b.undo();assert b.drawing==pen_drawing
b.set_tool('Pen');click((-.6,0));click((-.7,-.4));QTest.keyClick(b.view,Qt.Key.Key_Return)
assert b.drawing.curves[-1].nodes[0]==curve.nodes[0]
b.drawing.validate()

b.begin(Drawing('Freehand'));b.set_tool('Freehand');QTest.qWait(50)
gesture=[(.55*np.cos(t),.45*np.sin(t)) for t in np.linspace(0,2*np.pi,60)]
QTest.mousePress(b.view,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,pixel(gesture[0]))
for point in gesture[1:]:QTest.mouseMove(b.view,pixel(point),5)
QTest.mouseRelease(b.view,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,pixel(gesture[-1]))
assert len(b.drawing.curves)==1
curve=b.drawing.curves[0]
assert curve.kind=='Spline' and curve.nodes[0]==curve.nodes[-1] and 4<=len(curve.nodes)<=256
assert b.selected_segments==frozenset((0,)) and not b.freehand
b.drawing.validate();freehand=b.drawing
p=pixel((0,0));end=p+QPoint(1,0)
QTest.mousePress(b.view,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,p)
QTest.mouseMove(b.view,end,30)
QTest.mouseRelease(b.view,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,end)
assert b.drawing==freehand and b.notice.text()
b.undo();assert not b.drawing.nodes
drag((-.6,-.3),(.6,-.3));assert len(b.drawing.edges)==1 and not b.drawing.curves
b.drawing.validate()

nodes=[];edges=[]
for x,y,size in ((-.8,.3,.2),(-.1,-.2,.3),(.6,.1,.15)):
    first=len(nodes)
    nodes.extend((first+j,float(a),float(c)) for j,(a,c) in enumerate(((x,y),(x+size,y),(x+size,y+size),(x,y+size))))
    edges.extend((first+j,first+(j+1)%4) for j in range(4))
fixture=Drawing('Squares',tuple(nodes),tuple(edges))
b.begin(Drawing());assert b.commit(fixture);b.set_tool('Select')
selection=frozenset(range(len(edges)));b.selected_segments=selection;b.refresh();past=len(b.past)
assert b.align_selection('left') and b.selected_segments==selection and len(b.past)==past+1
boxes=[bounds(b.drawing,g) for g in groups(b.drawing,selection)]
np.testing.assert_allclose([box[0] for box in boxes],boxes[0][0],atol=1e-9)
b.undo();assert b.drawing==fixture
b.selected_segments=selection;b.refresh();past=len(b.past)
assert b.distribute_selection('x') and b.selected_segments==selection and len(b.past)==past+1
boxes=sorted(bounds(b.drawing,g) for g in groups(b.drawing,selection))
np.testing.assert_allclose(boxes[1][0]-boxes[0][2],boxes[2][0]-boxes[1][2],atol=1e-9)
b.undo();assert b.drawing==fixture

corner=1;fixture=Drawing('Corner',((0,-.6,0),(1,0,0),(2,0,.6)),((0,1),(1,2)))
b.begin(Drawing());assert b.commit(fixture);b.set_tool('Select')
b.ask_number=lambda *a:(.1,True);past=len(b.past)
assert b.round_corner(corner,True) and len(b.past)==past+1
assert len(b.drawing.curves)==1 and b.drawing.curves[0].kind=='Arc'
b.drawing.validate();b.undo();assert b.drawing==fixture
assert b.round_corner(corner,False) and len(b.drawing.edges)==3 and not b.drawing.curves
b.drawing.validate();b.undo();assert b.drawing==fixture

# Save/load has no instance dialog hooks; leave those native dialogs unpatched.
w.tick();QTest.qWait(100)
w.timer.stop();w.shutdown_audio();w.force_close=True;w.close();app.processEvents()
print('builder tools smoke OK')
sys.exit(0)
