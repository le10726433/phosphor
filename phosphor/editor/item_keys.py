"""Consistent Return/Enter activation for item views on every platform."""
from PySide6.QtCore import Qt


def is_activate_key(event):
    return (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier == Qt.KeyboardModifier.NoModifier)


def activate_current(view):
    item = view.currentItem()
    if item is None:
        return False
    view.itemActivated.emit(item)
    return True
