"""Configuration dialog of the COHIWizard

Rarely used settings (STEMLAB IP address, startup tab, recording path, logfile,
UTC, spectrum monitor, test mode) live in a window of their own which looks the same
for all skins. The layout is core/ressources/config_dialog.ui, generated with
    pyuic5 -x core/ressources/config_dialog.ui -o core/config_dialog.py
(call from sources/).

A skin which does not contain these widgets gets the ones of the dialog under
the same names (attach_to), so that the player and core modules access them via
gui.<name> as before. A skin which still contains them keeps its own widgets;
the corresponding dialog widgets are then hidden.

The group 'smiSDR / parlioSDR' (SmisdrGroup, built in code) edits the smisdr_* keys of
config_wizard.yaml (see dev_drivers/smisdr_common/settings.py). It is only shown while a
smisdr_* driver is selected in the SDR combobox; only the fields of that driver variant
(raw / iq) are shown. Every change is written to config_wizard.yaml at once; the drivers
read it again at the next start.
"""
import yaml
from PyQt5 import QtCore, QtWidgets
from core.config_dialog import Ui_ConfigDialog

CONFIG_FILE = "config_wizard.yaml"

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
        self.gui = None
        self.smisdr = SmisdrGroup(self)
        self.ui.verticalLayout_cfg.insertWidget(1, self.smisdr)
        self.smisdr.setVisible(False)

    def attach_to(self, gui):
        """give gui the dialog widgets which the skin does not have itself
        :param gui: Ui_MainWindow instance of the skin (after setupUi)
        :return: list of the attached widget names"""
        self.gui = gui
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
        if hasattr(gui, "pushButton_configuration"):
            gui.pushButton_configuration.clicked.connect(self.show_dialog)
        if hasattr(gui, "comboBox_stemlab"):
            gui.comboBox_stemlab.currentIndexChanged.connect(self.update_smisdr_group)
        return self.attached

    def current_driver(self):
        if self.gui is None or not hasattr(self.gui, "comboBox_stemlab"):
            return ""
        return self.gui.comboBox_stemlab.currentText()

    def update_smisdr_group(self, *_args):
        """show the smiSDR group only for smisdr_* drivers, with the fields of that variant"""
        self.smisdr.set_driver(self.current_driver())
        self.ui.verticalLayout_cfg.activate()
        self.resize(self.width(), self.sizeHint().height())

    def show_dialog(self):
        self.update_smisdr_group()
        self.show()
        self.raise_()
        self.activateWindow()


def _read_config():
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as stream:
            data = yaml.safe_load(stream)
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_config_keys(values):
    """read config_wizard.yaml, set the keys of values, write it back"""
    data = _read_config()
    data.update(values)
    with open(CONFIG_FILE, "w", encoding="utf-8") as stream:
        yaml.dump(data, stream)


class SmisdrGroup(QtWidgets.QGroupBox):
    """smisdr_* keys of config_wizard.yaml for the drivers smisdr_raw*, smisdr_iq*"""

    FORMATS = ((8, "8 bit"), (816, "8 bit in 16 bit word"), (10, "10 bit"), (12, "12 bit"), (14, "14 bit"))
    RATES = (("auto", "auto"), (5, "5 MSps"), (10, "10 MSps"), (12.5, "12.5 MSps"))
    KEEP = "unchanged"           # soft DUC: send nothing, the ESP32 keeps its setting

    def __init__(self, parent=None):
        super().__init__("smiSDR / parlioSDR", parent)
        self.driver = ""
        self.loading = False
        self.extra_duc = []      # smisdr_duc_commands other than width / offset / gain
        grid = QtWidgets.QGridLayout(self)

        self.spin_data_port = QtWidgets.QSpinBox()
        self.spin_data_port.setRange(1, 65535)
        self.spin_data_port.setToolTip("smisdr_data_port: TCP port of the sample stream")
        self.spin_control_port = QtWidgets.QSpinBox()
        self.spin_control_port.setRange(0, 65535)
        self.spin_control_port.setSpecialValueText("off")
        self.spin_control_port.setToolTip("smisdr_control_port: TCP port of the control commands; "
                                          "0 = off, nothing is sent")
        self.check_limiter = QtWidgets.QCheckBox("Peak limiter")
        self.check_limiter.setToolTip("smisdr_limiter: scale down blocks that would clip the DAC; "
                                      "switch off only for measurements")
        self.check_mode_switch = QtWidgets.QCheckBox("Switch parlioSDR mode")
        self.check_mode_switch.setToolTip("smisdr_mode_switch: switch parlioSDR between 'mode raw' "
                                          "and 'mode duc' as needed by the driver")
        grid.addWidget(QtWidgets.QLabel("Data port:"), 0, 0)
        grid.addWidget(self.spin_data_port, 0, 1)
        grid.addWidget(QtWidgets.QLabel("Control port:"), 0, 2)
        grid.addWidget(self.spin_control_port, 0, 3)
        grid.addWidget(self.check_limiter, 1, 0, 1, 2)
        grid.addWidget(self.check_mode_switch, 1, 2, 1, 2)

        # smisdr_raw*: RF samples are computed in the PC
        self.box_raw = QtWidgets.QGroupBox("RF output (raw drivers: DAC of the device)")
        g = QtWidgets.QGridLayout(self.box_raw)
        self.combo_format = QtWidgets.QComboBox()
        for value, text in self.FORMATS:
            self.combo_format.addItem(text, value)
        self.combo_format.setToolTip("smisdr_format: sample format of the DAC")
        self.check_offset = QtWidgets.QCheckBox("Unsigned 8 bit (offset +128)")
        self.check_offset.setToolTip("smisdr_offset: offset binary instead of two's complement "
                                     "(only with 8 bit)")
        self.combo_rate = QtWidgets.QComboBox()
        for value, text in self.RATES:
            self.combo_rate.addItem(text, value)
        self.combo_rate.setToolTip("smisdr_sample_rate: output rate of the DAC; auto needs the control port")
        g.addWidget(QtWidgets.QLabel("DAC format:"), 0, 0)
        g.addWidget(self.combo_format, 0, 1)
        g.addWidget(QtWidgets.QLabel("Sample rate:"), 0, 2)
        g.addWidget(self.combo_rate, 0, 3)
        g.addWidget(self.check_offset, 1, 0, 1, 4)
        grid.addWidget(self.box_raw, 2, 0, 1, 4)

        # smisdr_iq*: I/Q stream, up-converted by FPGA or the soft DUC of parlioSDR
        self.box_iq = QtWidgets.QGroupBox("I/Q drivers (up-conversion in the device)")
        g = QtWidgets.QGridLayout(self.box_iq)
        self.combo_iq_dsp = QtWidgets.QComboBox()
        self.combo_iq_dsp.addItems(["auto", "soft", "fpga"])
        self.combo_iq_dsp.setToolTip("smisdr_iq_dsp: auto = soft DUC of parlioSDR if available, "
                                     "otherwise FPGA; soft = parlioSDR soft DUC; fpga = FPGA")
        self.spin_ref_clock = QtWidgets.QDoubleSpinBox()
        self.spin_ref_clock.setRange(1.0, 1000.0)
        self.spin_ref_clock.setDecimals(3)
        self.spin_ref_clock.setSuffix(" MHz")
        self.spin_ref_clock.setToolTip("smisdr_iq_ref_clock: reference clock of the DUC "
                                       "(limits the usable frequency)")
        g.addWidget(QtWidgets.QLabel("Up-conversion:"), 0, 0)
        g.addWidget(self.combo_iq_dsp, 0, 1)
        g.addWidget(QtWidgets.QLabel("Ref. clock:"), 0, 2)
        g.addWidget(self.spin_ref_clock, 0, 3)
        self.box_duc = QtWidgets.QGroupBox("parlioSDR soft DUC (sent at every start)")
        self.box_duc.setToolTip("smisdr_duc_commands: 'unchanged' sends nothing, "
                                "the parlioSDR keeps its own setting")
        d = QtWidgets.QGridLayout(self.box_duc)
        self.combo_duc_width = QtWidgets.QComboBox()
        self.combo_duc_width.addItems([self.KEEP, "8", "16"])
        self.combo_duc_width.setToolTip("duc width: data width to the DAC")
        self.combo_duc_offset = QtWidgets.QComboBox()
        self.combo_duc_offset.addItems([self.KEEP, "on", "off"])
        self.combo_duc_offset.setToolTip("duc offset: on = unsigned 8 bit (offset +128)")
        self.combo_duc_gain = QtWidgets.QComboBox()
        self.combo_duc_gain.addItems([self.KEEP, "auto", "fixed"])
        self.combo_duc_gain.setToolTip("duc gain: auto = AGC of the parlioSDR, fixed = factor")
        self.spin_duc_gain = QtWidgets.QDoubleSpinBox()
        self.spin_duc_gain.setRange(0.01, 100.0)
        self.spin_duc_gain.setDecimals(2)
        self.spin_duc_gain.setValue(1.0)
        self.spin_duc_gain.setToolTip("fixed gain factor of the soft DUC")
        d.addWidget(QtWidgets.QLabel("DAC width:"), 0, 0)
        d.addWidget(self.combo_duc_width, 0, 1)
        d.addWidget(QtWidgets.QLabel("Offset:"), 0, 2)
        d.addWidget(self.combo_duc_offset, 0, 3)
        d.addWidget(QtWidgets.QLabel("Gain:"), 1, 0)
        d.addWidget(self.combo_duc_gain, 1, 1)
        d.addWidget(self.spin_duc_gain, 1, 2, 1, 2)
        self.label_extra_duc = QtWidgets.QLabel()
        self.label_extra_duc.setWordWrap(True)
        d.addWidget(self.label_extra_duc, 2, 0, 1, 4)
        g.addWidget(self.box_duc, 1, 0, 1, 4)
        grid.addWidget(self.box_iq, 3, 0, 1, 4)

        self.label_status = QtWidgets.QLabel()
        self.label_status.setWordWrap(True)
        grid.addWidget(self.label_status, 4, 0, 1, 4)
        note = QtWidgets.QLabel("Further keys (smisdr_upconverter_path, other soft DUC commands) "
                                "only in config_wizard.yaml. Changes apply at the next Play.")
        note.setWordWrap(True)
        note.setEnabled(False)
        grid.addWidget(note, 5, 0, 1, 4)

        for w in (self.spin_data_port, self.spin_control_port, self.spin_ref_clock, self.spin_duc_gain):
            w.editingFinished.connect(self.save)
        for w in (self.check_limiter, self.check_mode_switch, self.check_offset):
            w.toggled.connect(self.save)
        for w in (self.combo_format, self.combo_rate, self.combo_iq_dsp,
                  self.combo_duc_width, self.combo_duc_offset, self.combo_duc_gain):
            w.currentIndexChanged.connect(self.save)

    @staticmethod
    def _settings_module():
        """dev_drivers.smisdr_common.settings, None if the smisdr drivers are not installed"""
        try:
            from dev_drivers.smisdr_common import settings
            return settings
        except ImportError:
            return None

    def set_driver(self, driver):
        self.driver = driver or ""
        show = self.driver.startswith("smisdr") and self._settings_module() is not None
        self.setVisible(show)
        if show:
            self.box_raw.setVisible("_raw" in self.driver)
            self.box_iq.setVisible("_iq" in self.driver)
            self.load()

    def load(self):
        """fill the fields from config_wizard.yaml"""
        settings = self._settings_module()
        raw = _read_config()
        try:
            cfg = settings.parse_settings(raw)
            problem = None
        except settings.SettingsError as exc:
            cfg = settings.parse_settings({})        # defaults, the yaml value is shown as error
            problem = str(exc)
        self.loading = True
        try:
            self.spin_data_port.setValue(cfg["data_port"])
            self.spin_control_port.setValue(cfg["control_port"] or 0)
            self.check_limiter.setChecked(cfg["limiter"])
            self.check_mode_switch.setChecked(cfg["mode_switch"])
            self._select(self.combo_format, cfg["format"])
            self.check_offset.setChecked(cfg["offset"])
            rate = cfg["sample_rate"]
            self._select(self.combo_rate, rate if rate == "auto" else rate / 1e6)
            self.combo_iq_dsp.setCurrentText(cfg["iq_dsp"])
            self.spin_ref_clock.setValue(cfg["ref_clock"] / 1e6)
            self._load_duc(cfg["duc_commands"])
        finally:
            self.loading = False
        self.update_enabled()
        self.show_status(problem)

    @staticmethod
    def _select(combo, value):
        for i in range(combo.count()):
            if combo.itemData(i) == value:
                combo.setCurrentIndex(i)
                return

    def _load_duc(self, commands):
        self.combo_duc_width.setCurrentText(self.KEEP)
        self.combo_duc_offset.setCurrentText(self.KEEP)
        self.combo_duc_gain.setCurrentText(self.KEEP)
        self.extra_duc = []
        for command in commands:
            words = command.split()
            name = words[1].lower() if len(words) == 3 else ""
            value = words[2].lower() if len(words) == 3 else ""
            if name == "width" and value in ("8", "16"):
                self.combo_duc_width.setCurrentText(value)
            elif name == "offset" and value in ("on", "off"):
                self.combo_duc_offset.setCurrentText(value)
            elif name == "gain" and value == "auto":
                self.combo_duc_gain.setCurrentText("auto")
            elif name == "gain" and self._float(value) is not None:
                self.combo_duc_gain.setCurrentText("fixed")
                self.spin_duc_gain.setValue(self._float(value))
            else:
                self.extra_duc.append(command)
        self.label_extra_duc.setText("further commands from config_wizard.yaml: " + ", ".join(self.extra_duc)
                                     if self.extra_duc else "")
        self.label_extra_duc.setVisible(bool(self.extra_duc))

    @staticmethod
    def _float(text):
        try:
            return float(text)
        except ValueError:
            return None

    def update_enabled(self):
        self.check_offset.setEnabled(self.combo_format.currentData() == 8)
        self.box_duc.setEnabled(self.combo_iq_dsp.currentText() in ("auto", "soft"))
        self.spin_duc_gain.setEnabled(self.combo_duc_gain.currentText() == "fixed")

    def duc_commands(self):
        commands = list(self.extra_duc)
        if self.combo_duc_width.currentText() != self.KEEP:
            commands.append("duc width " + self.combo_duc_width.currentText())
        if self.combo_duc_offset.currentText() != self.KEEP:
            commands.append("duc offset " + self.combo_duc_offset.currentText())
        if self.combo_duc_gain.currentText() == "auto":
            commands.append("duc gain auto")
        elif self.combo_duc_gain.currentText() == "fixed":
            commands.append("duc gain {:g}".format(self.spin_duc_gain.value()))
        return commands

    def values(self):
        """smisdr_* keys as they are written to config_wizard.yaml"""
        rate = self.combo_rate.currentData()
        return {
            "smisdr_data_port": self.spin_data_port.value(),
            "smisdr_control_port": self.spin_control_port.value(),
            "smisdr_limiter": self.check_limiter.isChecked(),
            "smisdr_mode_switch": self.check_mode_switch.isChecked(),
            "smisdr_format": self.combo_format.currentData(),
            "smisdr_offset": self.check_offset.isChecked() and self.combo_format.currentData() == 8,
            "smisdr_sample_rate": rate,
            "smisdr_iq_dsp": self.combo_iq_dsp.currentText(),
            "smisdr_iq_ref_clock": int(round(self.spin_ref_clock.value() * 1e6)),
            "smisdr_duc_commands": self.duc_commands(),
        }

    def save(self, *_args):
        if self.loading or not self.isVisible():
            return
        self.update_enabled()
        settings = self._settings_module()
        values = self.values()
        raw = _read_config()
        raw.update(values)
        try:
            cfg = settings.parse_settings(raw)
            problem = settings.raw_problem(cfg) if "_raw" in self.driver else None
        except settings.SettingsError as exc:
            self.show_status(str(exc))
            return
        try:
            _write_config_keys(values)
        except OSError as exc:
            self.show_status("cannot write {}: {}".format(CONFIG_FILE, exc))
            return
        self.show_status(problem)

    def show_status(self, problem):
        if problem:
            self.label_status.setStyleSheet("color: red")
            self.label_status.setText(problem)
        else:
            self.label_status.setStyleSheet("")
            self.label_status.setText("")
        self.label_status.setVisible(bool(problem))
