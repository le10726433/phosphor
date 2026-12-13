"""Native or --headless fullscreen, signal calibration and time-view integration."""
import _path  # noqa: F401  (makes the phosphor package importable)
import os,sys,time,tempfile
if '--headless' in sys.argv:os.environ['QT_QPA_PLATFORM']='offscreen'
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
from PySide6.QtWidgets import QApplication,QDialogButtonBox
from PySide6.QtCore import Qt,QPoint
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from phosphor.editor import qt_app as q
q.configure_graphics();app=QApplication([])
def settle_view_mode():
    # Cocoa fullscreen transitions animate asynchronously; a second synthetic
    # Escape during that animation can be consumed by the native transition.
    QTest.qWait(1000 if sys.platform=='darwin' and '--headless' not in sys.argv else 30)

w=q.Window(SimpleNamespace(scene=None,ready_file=None,workspace='Sandbox'));w.show();QTest.qWait(100)
w.add_object('Tilting circle');w.scene.saved=w.scene.document()  # New scenes are empty; start from one circle.
w.apply_signal_preferences(dict(corner_dwell_us=0.))
before=w.scene.document()
w.set_fullscreen(True);settle_view_mode()
assert w.isFullScreen() and w.sidebar.isVisible()
idle_clock=[0.];w.cursor_hider.clock=lambda:idle_clock[0]
w.cursor_hider.position=lambda:QPoint(5,5)  # Only the view's own events count as movement here.
w.cursor_hider.holds.clear()  # The EF3 bar's hover hold follows the real pointer; smoke_fullscreen_bar covers holds.
w.set_immersive(True);settle_view_mode();w.tick()
assert w.host.view.cursor().shape()==Qt.CursorShape.ArrowCursor and not w.cursor_hider.hidden
w.cursor_hider.check();idle_clock[0]+=3.1;w.cursor_hider.check()
assert w.cursor_hider.hidden and w.host.view.cursor().shape()==Qt.CursorShape.BlankCursor
assert w.centralWidget().cursor().shape()==Qt.CursorShape.BlankCursor
QTest.mouseMove(w.host.view,QPoint(110,120));app.processEvents()
QTest.mouseMove(w.host.view,QPoint(137,149));app.processEvents()
assert not w.cursor_hider.hidden and w.host.view.cursor().shape()==Qt.CursorShape.ArrowCursor
assert w.centralWidget().cursor().shape()==Qt.CursorShape.ArrowCursor
idle_clock[0]+=3.1;w.cursor_hider.check()
QTest.mouseMove(w.host.view,QPoint(137,149));app.processEvents()
assert w.cursor_hider.hidden, 'repeated hover at rest must not reveal the cursor'
idle_clock[0]+=1.;w.cursor_hider.retarget()
assert w.cursor_hider.timer.isActive() and not w.cursor_hider.hidden
assert w.host.view.cursor().shape()==Qt.CursorShape.ArrowCursor
assert w.centralWidget().cursor().shape()==Qt.CursorShape.ArrowCursor
w.cursor_hider.check();idle_clock[0]+=2.9;w.cursor_hider.check()
assert not w.cursor_hider.hidden, 'retarget must restart the idle clock'
idle_clock[0]+=.2;w.cursor_hider.check()
assert w.cursor_hider.hidden, 'retarget must keep auto-hide active'
assert w.isFullScreen() and w.immersive and not w.sidebar.isVisible() and not w.app_bar.isVisible()
assert not w.status.isVisible() and not w.viewer_heading.isVisible()
assert not w.host.scope.overlays and not w.handles
assert w.stage.fill_screen and w.host.geometry()==w.stage.rect()
assert w.stage.width()==w.centralWidget().width()
assert w.stage.height()==w.centralWidget().height()
# Read back the actual native GPU output: black OLED pixels and round white trace.
if '--headless' not in sys.argv:
    baseline=dict(w.preferences)
    # The line trace draws the white trace directly; a saved phosphor would tint or accumulate it.
    w.apply_preferences(dict(baseline,palette='OLED white',crt_scanlines=False,crt_glow=False,phosphor='Off (line trace)'))
    w.timer.stop();w.tick()
    phase=np.linspace(0,2*np.pi,1025)
    w.host.scope.signal=.6*np.column_stack((np.cos(phase),np.sin(phase)))
    w.host.scope.update();QTest.qWait(100)
    image=w.host.view.grabWindow().convertToFormat(QImage.Format.Format_RGBA8888)
    assert not image.isNull()
    pixels=np.frombuffer(image.bits(),dtype=np.uint8).reshape(image.height(),image.bytesPerLine())[:,:image.width()*4].reshape(image.height(),image.width(),4)
    np.testing.assert_array_equal(pixels[0,0,:3],[0,0,0])
    rows,cols=np.where(np.min(pixels[:,:,:3],axis=2)>180)
    assert len(rows)>100
    assert abs(np.ptp(rows)-np.ptp(cols))<=2, 'Immersive circle stretched'
    assert cols.min()>image.width()*.05 and rows.min()>image.height()*.05
    image.save(str(q.HERE/'.user/oled-immersive.png'))
    w.apply_preferences(baseline);w.timer.start()
QTest.keyClick(w.host.view,Qt.Key.Key_Escape);settle_view_mode()
assert not w.immersive and w.isFullScreen() and w.sidebar.isVisible() and w.app_bar.isVisible()
assert not w.cursor_hider.hidden and not w.cursor_hider.timer.isActive()
assert w.host.view.cursor().shape()==Qt.CursorShape.ArrowCursor
assert w.centralWidget().cursor().shape()==Qt.CursorShape.ArrowCursor
assert not w.stage.fill_screen and w.host.width()==w.host.height()
QTest.keyClick(w.host.view,Qt.Key.Key_Escape);settle_view_mode()
assert not w.isFullScreen()
w.bar_buttons['Trace only'].click();settle_view_mode()
assert w.immersive and w.immersive_action.isChecked() and w.bar_buttons['Trace only'].isChecked()
w.exit_view_modes();settle_view_mode()
assert not w.bar_buttons['Trace only'].isChecked()
assert not w.isFullScreen() and not w.immersive
assert w.scene.document()==before
with tempfile.TemporaryDirectory(dir=q.HERE/'.user') as folder:
    prefs=Path(folder)/'signal.json'
    with patch.object(q,'SIGNAL_PREFERENCES_PATH',prefs):
        w.show_signal_preferences();d=w.signal_dialog
        slider=d.findChild(q.SliderInput,'corner_dwell_us');slider.commit(80.)
        assert w.output_settings().corner_dwell_us==80 and not w.scene.dirty
        buttons=d.findChild(QDialogButtonBox)
        QTest.mouseClick(buttons.button(QDialogButtonBox.StandardButton.Apply),Qt.MouseButton.LeftButton)
        assert q.read_signal_preferences(prefs)['corner_dwell_us']==80
        slider.commit(140.);assert w.signal_editor.dwell.value==140.  # The side panel follows the preview.
        d.reject()
        assert w.output_settings().corner_dwell_us==80 and w.signal_editor.dwell.value==80.
        assert w.scene.document()==before
        # The Signal output panel applies and saves as you edit; Revert restores the values from when it opened.
        w.show_panel(q.PANEL_SIGNAL);off=q.ROUTE_MODES[0];w.signal_editor.route.setCurrentText(off)
        assert w.signal_preferences['route_mode']==off and w.output_settings().route_mode==off
        w.save_signal_preferences();assert q.read_signal_preferences(prefs)['route_mode']==off
        w.signal_revert();w.save_signal_preferences()
        assert q.read_signal_preferences(prefs)['route_mode']!=off and w.output_settings().corner_dwell_us==80
    seen=[]
    def export(path,settings,duration,source_only=False,**kwargs):
        seen.append(settings.corner_dwell_us);Path(path).write_bytes(b'export probe')
    target=Path(folder)/'test.wav'
    with patch.object(q,'PREFERENCES_PATH',Path(folder)/'preferences.json'),patch.object(q,'export_wav',side_effect=export),patch.object(q.QFileDialog,'getSaveFileName',return_value=(str(target),'')):
        w.export(format='WAV',depth=16,rate=48000,range='whole');deadline=time.monotonic()+2
        while w.exporting and time.monotonic()<deadline:QTest.qWait(10);time.sleep(.001)
        assert not w.exporting and seen==[80.] and target.exists()
        w.preferences_save.stop()
w.monitor.setCurrentIndex(q.MONITOR_SYSTEM);w.monitor_changed(q.MONITOR_SYSTEM)
assert not w.bar_buttons[q.PANEL_MIX].isEnabled()
raw=np.column_stack((.6*np.sin(np.arange(1920)*.04),.3*np.cos(np.arange(1920)*.07))).astype(np.float32)
w.visualization_gain=4.
with patch.object(w.capture,'samples',return_value=raw),patch.object(q,'render',side_effect=AssertionError('Capture must bypass shaping')):
    w.tick()
    factor=q.INTERPOLATION_FACTORS[w.preferences['trace_interpolation']]
    np.testing.assert_array_equal(w.host.scope.signal[::factor],raw*4)
w.timer.stop();w.shutdown_audio();w.force_close=True;w.close();app.processEvents()
print('Fullscreen/Escape, immersive restoration, signal preferences/export and raw capture passed.')
