"""Configuration dialog of the COHIWizard

Rarely used settings (IP address of the network device, startup tab, recording path, logfile,
UTC, spectrum monitor, test mode) live in a window of their own which looks the same
for all skins. If the smiSDR / parlioSDR drivers are installed the dialog also contains their
settings (collapsed group, see dev_drivers/smisdr_common/config_panel.py).
The layout is core/ressources/config_dialog.ui, generated with
    pyuic5 -x core/ressources/config_dialog.ui -o core/config_dialog.py
(call from sources/).

A skin which does not contain these widgets gets the ones of the dialog under
the same names (attach_to), so that the player and core modules access them via
gui.<name> as before. A skin which still contains them keeps its own widgets;
the corresponding dialog widgets are then hidden.
"""
import logging

from PyQt5 import QtCore, QtWidgets
from core.config_dialog import Ui_ConfigDialog

# widgets that may be moved from the skins into the dialog
CONFIG_WIDGETS = (
    "pushButton_IP",
    "lineEdit_IPAddress",
    "playrec_label_startuptab",
    "playrec_comboBox_startuptab",
    "playrec_pushButton_recordingpath",
    "playrec_lineEdit_recordingpath",
    "playrec_radioButtonpushButton_write_logfile",
    "checkBox_UTC",
    "core_checkBox_show_spectrum",
    "checkBox_TESTMODE",
)


class ConfigDialog(QtWidgets.QDialog):
    """non-modal dialog, opened by the button pushButton_configuration of the skin"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.ui = Ui_ConfigDialog()
        self.ui.setupUi(self)
        self.ui.buttonBox_cfg.rejected.connect(self.close)
        self.attached = []
        self._collapsed_size = None
        self.smisdr_panel = self._add_smisdr_panel()

    def _add_smisdr_panel(self):
        """settings of the smiSDR / parlioSDR drivers below the network device group; nothing
        happens if these drivers are not installed. A fault in the panel must never keep the
        COHIWizard from starting."""
        try:
            from dev_drivers.smisdr_common.config_panel import SmisdrSettingsPanel
            panel = SmisdrSettingsPanel(self)
        except ImportError:
            return None
        except Exception:
            logging.getLogger(__name__).exception("smiSDR / parlioSDR settings are not available")
            return None
        self.ui.verticalLayout_cfg.insertWidget(1, panel)
        panel.toggled.connect(self._on_smisdr_toggled)
        return panel

    EXPANDED_MIN_WIDTH = 840

    def _on_smisdr_toggled(self, expanded):
        """enlarge the dialog while the smiSDR / parlioSDR settings are shown and restore the
        original size when they are hidden again"""
        if expanded:
            self.layout().activate()
            width = max(self.width(), self.EXPANDED_MIN_WIDTH)
            height = max(self.height(), self.sizeHint().height())
            self.resize(width, height)
            self._center_over_parent()
        else:
            size = self._collapsed_size
            # the layout shrinks only after the panel content is hidden; resize afterwards
            self._restore_size(size)
            QtCore.QTimer.singleShot(0, lambda: self._restore_size(size))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # remember the size of the collapsed dialog (user may have changed it)
        if self.smisdr_panel is not None and not self.smisdr_panel.isChecked():
            self._collapsed_size = self.size()

    def _restore_size(self, size):
        if size is not None and self.size() == size:
            return
        self.layout().invalidate()
        self.layout().activate()
        self.resize(size if size is not None else self.minimumSizeHint())
        self._center_over_parent()

    def _center_over_parent(self):
        """center the dialog over the main window (or the screen if there is no parent)"""
        parent = self.parentWidget()
        window = parent.window() if parent is not None else None
        if window is not None and window.isVisible():
            center = window.frameGeometry().center()
        else:
            screen = self.screen() if hasattr(self, "screen") else None
            if screen is None:
                return
            center = screen.availableGeometry().center()
        frame = self.frameGeometry()
        frame.moveCenter(center)
        self.move(frame.topLeft())

    def attach_to(self, gui):
        """give gui the dialog widgets which the skin does not have itself
        :param gui: Ui_MainWindow instance of the skin (after setupUi)
        :return: list of the attached widget names"""
        for name in CONFIG_WIDGETS:
            widget = getattr(self.ui, name)
            if hasattr(gui, name):
                widget.setVisible(False)      # the skin has its own one
            else:
                setattr(gui, name, widget)
                self.attached.append(name)
        for group in (self.ui.groupBox_cfg_stemlab, self.ui.groupBox_cfg_general, self.ui.groupBox_cfg_test):
            group.setVisible(any(getattr(self.ui, n).parent() is group and n in self.attached
                                 for n in CONFIG_WIDGETS))
        if self.smisdr_panel is not None:
            self.smisdr_panel.set_ip_source(getattr(gui, "lineEdit_IPAddress", None))
        if hasattr(gui, "pushButton_configuration"):
            gui.pushButton_configuration.clicked.connect(self.show_dialog)
        return self.attached

    def show_dialog(self):
        if self.smisdr_panel is not None:
            self.smisdr_panel.reload()        # the file may have been changed meanwhile
        self.show()
        self.raise_()
        self.activateWindow()
