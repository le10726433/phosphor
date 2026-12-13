"""Check the Composer gutter captions in every affected palette."""
import _path
from smoke_hc_a1 import application, editor
from _handcheck import check, finish, wait
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QStyle, QStyleOptionToolButton


app = application()
with check('bc-03'), editor(app, size=(1000, 700)) as w:
    view = w.composer_panel.timeline
    for palette in ('Green monochrome', 'Amber', 'Cyan', 'OLED white'):
        w.apply_preferences(dict(w.preferences, palette=palette, style='Classic',
                                 roll_velocity_lane=True, roll_velocity_collapsed=False))
        view.set_roll('notes')
        wait(20)
        buttons = [*view.roll_buttons.values(), view.roll_chords, view.roll_velocity]
        for button, caption in zip(buttons, ('♪', '◆', 'Chords', 'Vel'), strict=True):
            option = QStyleOptionToolButton()
            button.initStyleOption(option)
            text_rect = button.style().subControlRect(QStyle.ComplexControl.CC_ToolButton, option,
                                                       QStyle.SubControl.SC_ToolButton, button)
            assert button.isVisible() and view.rect().contains(button.geometry()), (palette, caption)
            assert option.text == caption
            assert button.fontMetrics().elidedText(caption, Qt.TextElideMode.ElideRight,
                                                   text_rect.width() - 4) == caption, (palette, caption)
            assert button.fontMetrics().height() <= text_rect.height(), (palette, caption)
finish()
