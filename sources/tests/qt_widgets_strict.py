"""Strict stand-in for the parts of PyQt5.QtWidgets / QtCore.QTimer that the smisdr settings panel
uses. PyQt5 is not available in the test environment, so this lets the panel code run:

  * only methods that exist in Qt are provided - a typo or a call to a method that Qt does not
    have raises AttributeError (a permissive mock would hide it)
  * the signal behaviour that the panel relies on is the one of Qt: blockSignals() suppresses
    signals; valueChanged / currentIndexChanged / toggled / textChanged are emitted only when the
    value really changes; the first addItem() of a combo box makes index 0 current and emits
  * QTimer does not run by itself: the test calls fire() to let it time out

It is not a replacement for a test with real Qt: wrong arguments or layout behaviour are not covered.
"""
import sys
import types

from tests import qt_stub


class _Object:
    def __init__(self):
        self._blocked = False

    def blockSignals(self, block):
        previous, self._blocked = self._blocked, bool(block)
        return previous

    def _emit(self, signal, *args):
        if not self._blocked:
            signal.emit(*args)


class QWidget(_Object):
    def __init__(self, parent=None):
        super().__init__()
        self._enabled, self._visible, self._tooltip, self._parent = True, True, "", parent

    def setEnabled(self, value): self._enabled = bool(value)
    def isEnabled(self): return self._enabled
    def setVisible(self, value): self._visible = bool(value)
    def isVisible(self): return self._visible
    def setToolTip(self, text): self._tooltip = text
    def toolTip(self): return self._tooltip


class QFrame(QWidget):
    NoFrame = 0


class QGroupBox(QWidget):
    toggled = qt_stub.pyqtSignal(bool)

    def __init__(self, *args):
        title = args[0] if args and isinstance(args[0], str) else ""
        parent = args[-1] if args and not isinstance(args[-1], str) else None
        super().__init__(parent)
        self._title, self._checkable, self._checked = title, False, True

    def title(self): return self._title
    def setCheckable(self, value): self._checkable = bool(value)
    def isCheckable(self): return self._checkable
    def isChecked(self): return self._checked

    def setChecked(self, value):
        value = bool(value)
        if self._checkable and value != self._checked:
            self._checked = value
            self._emit(self.toggled, value)
        elif not self._checkable:
            self._checked = value


class _Layout(_Object):
    def __init__(self, parent=None):
        super().__init__()
        self.items, self.margins = [], None

    def setContentsMargins(self, left, top, right, bottom): self.margins = (left, top, right, bottom)
    def addWidget(self, widget): self.items.append(widget)


class QVBoxLayout(_Layout):
    pass


class QHBoxLayout(_Layout):
    pass


class QFormLayout(_Layout):
    def addRow(self, label, field):
        assert isinstance(label, (str, QWidget)), "label of addRow"
        assert isinstance(field, (QWidget, _Layout)), "field of addRow"
        self.items.append((label, field))


class QLabel(QWidget):
    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text, self._wrap, self._style = text, False, ""

    def setText(self, text): self._text = text
    def text(self): return self._text
    def setWordWrap(self, value): self._wrap = bool(value)
    def setStyleSheet(self, style): self._style = style
    def styleSheet(self): return self._style


class QLineEdit(QWidget):
    textChanged = qt_stub.pyqtSignal(str)

    def __init__(self, *args):
        super().__init__(args[-1] if args and not isinstance(args[-1], str) else None)
        self._text, self._placeholder = "", ""

    def setText(self, text):
        if text != self._text:
            self._text = text
            self._emit(self.textChanged, text)

    def text(self): return self._text
    def setPlaceholderText(self, text): self._placeholder = text
    def placeholderText(self): return self._placeholder


class _SpinBase(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._min, self._max, self._value, self._special = 0, 99, 0, ""

    def setRange(self, low, high):
        self._min, self._max = low, high
        self._value = min(max(self._value, low), high)

    def value(self): return self._value
    def setSpecialValueText(self, text): self._special = text
    def specialValueText(self): return self._special

    def setValue(self, value):
        value = min(max(self._cast(value), self._min), self._max)
        if value != self._value:
            self._value = value
            self._emit(self.valueChanged, value)


class QSpinBox(_SpinBase):
    valueChanged = qt_stub.pyqtSignal(int)
    _cast = staticmethod(int)


class QDoubleSpinBox(_SpinBase):
    valueChanged = qt_stub.pyqtSignal(float)
    _cast = staticmethod(float)

    def setDecimals(self, decimals): self._decimals = decimals
    def setSingleStep(self, step): self._step = step
    def setSuffix(self, text): self._suffix = text


class QComboBox(QWidget):
    currentIndexChanged = qt_stub.pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items, self._index = [], -1

    def addItem(self, text, data=None):
        self._items.append((text, data))
        if self._index < 0:
            self._index = 0
            self._emit(self.currentIndexChanged, 0)

    def count(self): return len(self._items)
    def itemText(self, index): return self._items[index][0]
    def currentIndex(self): return self._index
    def currentData(self): return self._items[self._index][1] if self._index >= 0 else None

    def findData(self, data):
        for index, (_text, item) in enumerate(self._items):
            if item == data:
                return index
        return -1

    def setCurrentIndex(self, index):
        assert -1 <= index < len(self._items), "index out of range"
        if index != self._index:
            self._index = index
            self._emit(self.currentIndexChanged, index)


class QCheckBox(QWidget):
    toggled = qt_stub.pyqtSignal(bool)

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text, self._checked = text, False

    def text(self): return self._text
    def isChecked(self): return self._checked

    def setChecked(self, value):
        value = bool(value)
        if value != self._checked:
            self._checked = value
            self._emit(self.toggled, value)


class QPushButton(QWidget):
    clicked = qt_stub.pyqtSignal(bool)

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = text

    def text(self): return self._text
    def click(self): self._emit(self.clicked, False)


class QScrollArea(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.widget_, self.resizable, self.frame, self.max_height = None, False, None, None

    def setWidgetResizable(self, value): self.resizable = bool(value)
    def setFrameShape(self, shape): self.frame = shape
    def setMaximumHeight(self, height): self.max_height = height
    def setWidget(self, widget): self.widget_ = widget


class QFileDialog:
    result = ("", "")
    calls = []

    @staticmethod
    def getOpenFileName(parent=None, caption="", directory="", filter=""):
        QFileDialog.calls.append((caption, directory, filter))
        return QFileDialog.result


class QTimer(_Object):
    timeout = qt_stub.pyqtSignal()

    def __init__(self, parent=None):
        super().__init__()
        self._single, self._interval, self._active, self.starts = False, 0, False, 0

    def setSingleShot(self, value): self._single = bool(value)
    def setInterval(self, ms): self._interval = ms
    def interval(self): return self._interval
    def isActive(self): return self._active
    def stop(self): self._active = False

    def start(self):
        self._active = True
        self.starts += 1

    def fire(self):
        """let the timer time out (the tests do not wait)"""
        if self._active:
            if self._single:
                self._active = False
            self.timeout.emit()


def install():
    qt_stub.install()
    import PyQt5
    core = sys.modules["PyQt5.QtCore"]
    core.QTimer = QTimer
    widgets = types.ModuleType("PyQt5.QtWidgets")
    for name, value in list(globals().items()):
        if name.startswith("Q"):
            setattr(widgets, name, value)
    sys.modules["PyQt5.QtWidgets"] = widgets
    PyQt5.QtWidgets = widgets
