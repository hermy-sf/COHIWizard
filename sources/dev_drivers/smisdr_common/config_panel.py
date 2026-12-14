"""
smisdr_common/config_panel.py
=============================
The smiSDR / parlioSDR settings in the Configuration dialog of the COHIWizard: a collapsible group
whose controls stand for the options of the driver README. Every change is checked with the rules of
the drivers (config_model.validate) and saved into config_wizard.yaml shortly afterwards, without a
button; the drivers read the file at the start of a play, so it takes effect with the next Play.

The logic (values <-> yaml, validation, writing) is in config_model.py; this file only builds the
controls and connects them. The panel is added to the dialog by core/configdialog.py if the smisdr
drivers are installed.
"""
from PyQt5 import QtCore, QtWidgets

from dev_drivers.smisdr_common import config_model as cm
from dev_drivers.smisdr_common import rawlink

SAVE_DELAY_MS = 600

_OK_STYLE = "color: #2a7a2a"
_WARN_STYLE = "color: #b36b00"
_ERROR_STYLE = "color: #b00020"


class SmisdrSettingsPanel(QtWidgets.QGroupBox):

    def __init__(self, parent=None, path=cm.CONFIG_FILE, save_delay_ms=SAVE_DELAY_MS):
        super().__init__("smiSDR / parlioSDR settings", parent)
        self._path = path
        self._ip_source = None
        self._loading = False
        self.setCheckable(True)                     # the check mark expands and collapses the group
        self.setChecked(False)
        self.setToolTip("Options of the smiSDR / parlioSDR drivers (smisdr_iq, smisdr_raw and the "
                        "universal variants). Changes are saved into config_wizard.yaml and take "
                        "effect with the next Play.")
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(save_delay_ms)
        self._timer.timeout.connect(self.save_now)
        self._build()
        self.toggled.connect(self._on_toggled)
        self._on_toggled(False)
        self.reload()

    # ------------------------------------------------------------------ construction
    def _build(self):
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        self._content = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(self._content)
        form.setContentsMargins(4, 4, 4, 4)

        # -- connection ----------------------------------------------------------------
        self._host = QtWidgets.QLineEdit()
        self._host.setPlaceholderText("empty = the IP address of the network device")
        self._host.setToolTip("smisdr_host: address of the smiSDR / parlioSDR. Empty: the IP address of "
                              "the network device is used (one field for all network devices, STEMLAB "
                              "included).")
        form.addRow("Address:", self._host)
        self._ip_hint = QtWidgets.QLabel("")
        self._ip_hint.setWordWrap(True)
        form.addRow("", self._ip_hint)

        self._data_port = QtWidgets.QSpinBox()
        self._data_port.setRange(1, 65535)
        self._data_port.setToolTip("smisdr_data_port: TCP data port (default 1234)")
        form.addRow("Data port:", self._data_port)

        self._control_port = QtWidgets.QSpinBox()
        self._control_port.setRange(0, 65535)
        self._control_port.setSpecialValueText("off")
        self._control_port.setToolTip("smisdr_control_port: TCP control port (default 5000). Off: "
                                      "nothing is sent to it - no width / rate, no mode switching.")
        form.addRow("Control port:", self._control_port)

        # -- parlioSDR operating mode ------------------------------------------------------
        self._mode_switch = QtWidgets.QCheckBox("switch the parlioSDR mode (mode duc / mode raw) automatically")
        self._mode_switch.setToolTip("smisdr_mode_switch: the driver asks 'mode' and switches before it "
                                     "opens the data connection. A device without modes (smiSDR on a "
                                     "Raspberry Pi) is not touched.")
        form.addRow("", self._mode_switch)

        self._iq_dsp = QtWidgets.QComboBox()
        self._iq_dsp.addItem("auto - soft DUC of the ESP32 if available, else FPGA", "auto")
        self._iq_dsp.addItem("soft DUC of the ESP32 (mode duc), error if not available", "soft")
        self._iq_dsp.addItem("FPGA behind the device (mode raw, in-band signalling passed on)", "fpga")
        self._iq_dsp.setToolTip("smisdr_iq_dsp: which DUC mixes the I/Q stream up (smisdr_iq drivers)")
        form.addRow("I/Q mode DUC:", self._iq_dsp)

        # -- soft DUC settings ------------------------------------------------------------
        self._duc_width = QtWidgets.QComboBox()
        self._duc_width.addItem("keep the device setting", "keep")
        self._duc_width.addItem("8 bit (R2R ladder)", "8")
        self._duc_width.addItem("16 bit", "16")
        self._duc_width.setToolTip("duc width: DAC width at the pins of the ESP32")
        form.addRow("Soft DUC width:", self._duc_width)

        self._duc_offset = QtWidgets.QComboBox()
        self._duc_offset.addItem("keep the device setting", "keep")
        self._duc_offset.addItem("on - offset binary (unsigned DAC)", "on")
        self._duc_offset.addItem("off - two's complement", "off")
        self._duc_offset.setToolTip("duc offset: offset binary for unsigned DACs / R2R ladders")
        form.addRow("Soft DUC offset:", self._duc_offset)

        gain_row = QtWidgets.QHBoxLayout()
        self._duc_gain = QtWidgets.QComboBox()
        self._duc_gain.addItem("keep the device setting", "keep")
        self._duc_gain.addItem("auto (AGC, target 50 %)", "auto")
        self._duc_gain.addItem("fixed value", "manual")
        self._duc_gain.setToolTip("duc gain: AGC of the soft DUC or a fixed gain")
        self._duc_gain_value = QtWidgets.QDoubleSpinBox()
        self._duc_gain_value.setRange(cm.GAIN_MIN, cm.GAIN_MAX)
        self._duc_gain_value.setDecimals(2)
        self._duc_gain_value.setSingleStep(0.1)
        self._duc_gain_value.setValue(1.0)
        gain_row.addWidget(self._duc_gain)
        gain_row.addWidget(self._duc_gain_value)
        form.addRow("Soft DUC gain:", gain_row)

        self._duc_extra = QtWidgets.QLineEdit()
        self._duc_extra.setPlaceholderText("more 'duc ...' commands, separated by ;")
        self._duc_extra.setToolTip("smisdr_duc_commands: further settings for the soft DUC that the "
                                   "controls above do not cover (duc cores, duc maxrate ...)")
        form.addRow("More commands:", self._duc_extra)

        self._ref_clock = QtWidgets.QDoubleSpinBox()
        self._ref_clock.setRange(1.0, 1000.0)
        self._ref_clock.setDecimals(3)
        self._ref_clock.setSuffix(" MHz")
        self._ref_clock.setToolTip("smisdr_iq_ref_clock: reference clock of the DUC (FPGA); it limits the "
                                   "usable frequency to 95 % of half the clock")
        form.addRow("DUC clock:", self._ref_clock)

        # -- raw RF samples -----------------------------------------------------------------
        self._sample_rate = QtWidgets.QComboBox()
        self._sample_rate.addItem("auto (lowest fitting rate, needs the control port)", "auto")
        self._sample_rate.addItem("5 MSps", "5")
        self._sample_rate.addItem("10 MSps", "10")
        self._sample_rate.addItem("12.5 MSps", "12.5")
        self._sample_rate.setToolTip("smisdr_sample_rate: output rate of the RAW drivers")
        form.addRow("RAW sample rate:", self._sample_rate)

        self._format = QtWidgets.QComboBox()
        for text, value in (("8 bit", 8), ("8 bit in a 16 bit word", 816), ("10 bit", 10),
                            ("12 bit", 12), ("14 bit", 14)):
            self._format.addItem(text, str(value))
        self._format.setToolTip("smisdr_format: DAC width of the RAW drivers")
        form.addRow("RAW DAC width:", self._format)

        self._offset = QtWidgets.QCheckBox("offset binary (unsigned DAC): + 2^(bits-1)")
        self._offset.setToolTip("smisdr_offset: for DACs with unsigned input (R2R ladders). Applies to all "
                                "DAC widths of the RAW drivers; the I/Q drivers are not affected.")
        form.addRow("", self._offset)

        self._limiter = QtWidgets.QCheckBox("peak limiter in front of the DAC stage")
        self._limiter.setToolTip("smisdr_limiter: the AVC regulates to a level above digital full scale; "
                                 "the limiter scales such blocks down instead of clipping them.")
        form.addRow("", self._limiter)

        tool_row = QtWidgets.QHBoxLayout()
        self._tool_path = QtWidgets.QLineEdit()
        self._tool_path.setPlaceholderText("empty = dev_drivers/smisdr_common/upconverter or PATH")
        self._tool_path.setToolTip("smisdr_upconverter_path: cohi_native_upconverter of the RAW drivers")
        self._browse = QtWidgets.QPushButton("Browse...")
        tool_row.addWidget(self._tool_path)
        tool_row.addWidget(self._browse)
        form.addRow("Upconverter:", tool_row)
        self._tool_hint = QtWidgets.QLabel("")
        self._tool_hint.setWordWrap(True)
        form.addRow("", self._tool_hint)

        # -- status ---------------------------------------------------------------------------
        self._status = QtWidgets.QLabel("")
        self._status.setWordWrap(True)
        form.addRow("", self._status)
        self._defaults = QtWidgets.QPushButton("Restore defaults")
        form.addRow("", self._defaults)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setMaximumHeight(330)
        scroll.setWidget(self._content)
        self._scroll = scroll
        outer.addWidget(scroll)

        # every change restarts the timer; the file is written when the user pauses
        for widget in (self._host, self._duc_extra, self._tool_path):
            widget.textChanged.connect(self._changed)
        for widget in (self._data_port, self._control_port, self._ref_clock, self._duc_gain_value):
            widget.valueChanged.connect(self._changed)
        for widget in (self._iq_dsp, self._duc_width, self._duc_offset, self._duc_gain,
                       self._sample_rate, self._format):
            widget.currentIndexChanged.connect(self._changed)
        for widget in (self._mode_switch, self._offset, self._limiter):
            widget.toggled.connect(self._changed)
        self._browse.clicked.connect(self._browse_tool)
        self._defaults.clicked.connect(self._restore_defaults)

        self._blockable = (self._host, self._duc_extra, self._tool_path, self._data_port,
                           self._control_port, self._ref_clock, self._duc_gain_value, self._iq_dsp,
                           self._duc_width, self._duc_offset, self._duc_gain, self._sample_rate,
                           self._format, self._mode_switch, self._offset, self._limiter)

    # ------------------------------------------------------------------ values <-> controls
    @staticmethod
    def _select(combo, data):
        index = combo.findData(data)
        combo.setCurrentIndex(index if index >= 0 else 0)

    def _apply(self, ui):
        """show ``ui`` in the controls without triggering a save"""
        self._loading = True
        for widget in self._blockable:
            widget.blockSignals(True)
        try:
            self._host.setText(ui["host"])
            self._data_port.setValue(int(ui["data_port"]))
            self._control_port.setValue(int(ui["control_port"]))
            self._mode_switch.setChecked(bool(ui["mode_switch"]))
            self._select(self._iq_dsp, ui["iq_dsp"])
            self._select(self._duc_width, "keep" if ui["duc_width"] is None else str(ui["duc_width"]))
            self._select(self._duc_offset, "keep" if ui["duc_offset"] is None
                         else ("on" if ui["duc_offset"] else "off"))
            gain = ui["duc_gain"]
            self._select(self._duc_gain, "keep" if gain is None else ("auto" if gain == "auto" else "manual"))
            if isinstance(gain, (int, float)) and not isinstance(gain, bool):
                self._duc_gain_value.setValue(float(gain))
            self._duc_extra.setText(ui["duc_extra"])
            self._ref_clock.setValue(float(ui["ref_clock_mhz"]))
            self._select(self._sample_rate, ui["sample_rate"])
            self._select(self._format, str(ui["format"]))
            self._offset.setChecked(bool(ui["offset"]))
            self._limiter.setChecked(bool(ui["limiter"]))
            self._tool_path.setText(ui["upconverter_path"])
        finally:
            for widget in self._blockable:
                widget.blockSignals(False)
            self._loading = False
        self._refresh_hints()

    def _collect(self):
        """the controls -> ui dict of config_model"""
        width = self._duc_width.currentData()
        offset = self._duc_offset.currentData()
        gain = self._duc_gain.currentData()
        return {
            "host": self._host.text().strip(),
            "data_port": self._data_port.value(),
            "control_port": self._control_port.value(),
            "ref_clock_mhz": self._ref_clock.value(),
            "sample_rate": self._sample_rate.currentData(),
            "format": int(self._format.currentData()),
            "offset": self._offset.isChecked(),
            "upconverter_path": self._tool_path.text().strip(),
            "limiter": self._limiter.isChecked(),
            "mode_switch": self._mode_switch.isChecked(),
            "iq_dsp": self._iq_dsp.currentData(),
            "duc_width": None if width == "keep" else int(width),
            "duc_offset": None if offset == "keep" else offset == "on",
            "duc_gain": None if gain == "keep" else ("auto" if gain == "auto" else self._duc_gain_value.value()),
            "duc_extra": self._duc_extra.text().strip(),
        }

    # ------------------------------------------------------------------ behaviour
    def _on_toggled(self, expanded):
        self._scroll.setVisible(bool(expanded))

    def _update_enabled(self):
        control = self._control_port.value() > 0
        switching = control and self._mode_switch.isChecked()
        soft_possible = switching and self._iq_dsp.currentData() != "fpga"
        self._mode_switch.setEnabled(control)
        self._iq_dsp.setEnabled(switching)
        for widget in (self._duc_width, self._duc_offset, self._duc_gain, self._duc_extra):
            widget.setEnabled(soft_possible)
        self._duc_gain_value.setEnabled(soft_possible and self._duc_gain.currentData() == "manual")

    def _refresh_hints(self):
        self._update_enabled()
        host = self._host.text().strip()
        if host:
            self._ip_hint.setText("{} is used instead of the IP address of the network device.".format(host))
        else:
            main = ""
            if self._ip_source is not None:
                main = self._ip_source.text().strip()
            self._ip_hint.setText("The IP address of the network device is used"
                                  + (": {}".format(main) if main else "."))
        path = self._tool_path.text().strip()
        found = rawlink.resolve_tool_path(path)
        if found:
            self._tool_hint.setText("{}: found ({})".format(rawlink.TOOL_NAME, found))
            self._tool_hint.setStyleSheet(_OK_STYLE)
        else:
            self._tool_hint.setText("{} not found - only needed for the RAW drivers; build it with 'make' in "
                                    "dev_drivers/smisdr_common/upconverter or enter its path".format(rawlink.TOOL_NAME))
            self._tool_hint.setStyleSheet(_WARN_STYLE)

    def _changed(self, *_args):
        if self._loading:
            return
        self._refresh_hints()
        self._status.setText("...")
        self._status.setStyleSheet("")
        self._timer.start()

    def _browse_tool(self, *_args):
        start = self._tool_path.text().strip()
        name, _flt = QtWidgets.QFileDialog.getOpenFileName(self, "cohi_native_upconverter", start, "")
        if name:
            self._tool_path.setText(name)

    def _restore_defaults(self, *_args):
        self._apply(cm.default_ui())
        self.save_now()

    # ------------------------------------------------------------------ public
    def set_ip_source(self, line_edit):
        """the IP address field of the network device, shown in the hint (may be None)"""
        self._ip_source = line_edit
        if line_edit is not None:
            line_edit.textChanged.connect(lambda *_a: self._refresh_hints())
        self._refresh_hints()

    def reload(self):
        """read the values from config_wizard.yaml (also when the dialog is opened)"""
        try:
            ui, problems = cm.load(self._path)
        except cm.ConfigSaveError as exc:
            self._apply(cm.default_ui())
            self._show(str(exc), _ERROR_STYLE)
            return
        self._apply(ui)
        if problems:
            self._show("invalid entries in the file are shown with their defaults: " + ", ".join(problems)
                       + " (the file changes when you change a value)", _WARN_STYLE)
        else:
            self._status.setText("")

    def save_now(self):
        """check and save the controls (called by the timer; also directly)"""
        self._timer.stop()
        checked = cm.validate(self._collect())
        if not checked.ok:
            self._show("not saved: " + "; ".join(checked.errors), _ERROR_STYLE)
            return False
        try:
            cm.save(checked.entries, self._path)
        except cm.ConfigSaveError as exc:
            self._show("not saved: {}".format(exc), _ERROR_STYLE)
            return False
        if checked.warnings:
            self._show("saved - applies with the next Play. Note: " + "; ".join(checked.warnings), _WARN_STYLE)
        else:
            self._show("saved - applies with the next Play", _OK_STYLE)
        return True

    def _show(self, text, style):
        self._status.setText(text)
        self._status.setStyleSheet(style)
