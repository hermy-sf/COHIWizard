"""
Tests of the smiSDR / parlioSDR settings of the Configuration dialog:

  * config_model: values <-> config_wizard.yaml, validation, careful writing (pure Python)
  * smisdr_host: own address of the device, overrides the IP field of the Player tab
  * config_panel: the controls, run against the strict Qt stand-in of tests/qt_widgets_strict.py

    cd sources && python3 -m unittest discover -s tests -t . -v
"""
import os
import shutil
import sys
import tempfile
import unittest

import yaml

SOURCES = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SOURCES not in sys.path:
    sys.path.insert(0, SOURCES)

from tests import qt_widgets_strict                                                 # noqa: E402

qt_widgets_strict.install()

from dev_drivers.smisdr_common import config_model as cm                             # noqa: E402
from dev_drivers.smisdr_common import settings                                       # noqa: E402
from tests.test_smisdr_drivers import DriverTestCase, Recorder                       # noqa: E402


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="smisdr_cfg_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "config_wizard.yaml")

    def write(self, data):
        with open(self.path, "w") as fh:
            yaml.safe_dump(data, fh)

    def read(self):
        with open(self.path) as fh:
            return yaml.safe_load(fh)


# ======================================================================================
class ModelTest(TmpCase):
    def test_defaults_are_what_the_drivers_use(self):
        entries = cm.yaml_from_ui(cm.default_ui())
        cfg = settings.parse_settings(entries)
        reference = settings.parse_settings({})
        for key in ("host", "data_port", "control_port", "ref_clock", "sample_rate", "format", "offset",
                    "upconverter_path", "limiter", "mode_switch", "iq_dsp", "duc_commands"):
            self.assertEqual(cfg[key], reference[key], key)

    def test_round_trip_of_every_value(self):
        ui = cm.default_ui()
        ui.update(host="parlio.local", data_port=4321, control_port=0, ref_clock_mhz=100.0,
                  sample_rate="12.5", format=816, offset=True, upconverter_path="/opt/up",
                  limiter=False, mode_switch=False, iq_dsp="soft",
                  duc_width=16, duc_offset=True, duc_gain=0.5, duc_extra="duc cores 2; duc maxrate 10")
        entries = cm.yaml_from_ui(ui)
        self.assertEqual(entries["smisdr_duc_commands"],
                         ["duc width 16", "duc offset on", "duc gain 0.5", "duc cores 2", "duc maxrate 10"])
        self.assertEqual(entries["smisdr_sample_rate"], 12.5)
        self.assertEqual(entries["smisdr_iq_ref_clock"], 100_000_000)
        back, problems = cm.ui_from_yaml(entries)
        self.assertEqual(problems, [])
        self.assertEqual(back, ui)

    def test_sample_rates_are_written_as_numbers(self):
        for text, expected in (("auto", "auto"), ("5", 5), ("10", 10), ("12.5", 12.5)):
            ui = cm.default_ui()
            ui["sample_rate"] = text
            self.assertEqual(cm.yaml_from_ui(ui)["smisdr_sample_rate"], expected)
            self.assertEqual(cm.ui_from_yaml({"smisdr_sample_rate": expected})[0]["sample_rate"], text)

    def test_control_port_off_is_zero(self):
        self.assertEqual(cm.ui_from_yaml({"smisdr_control_port": "off"})[0]["control_port"], 0)
        self.assertEqual(cm.ui_from_yaml({"smisdr_control_port": False})[0]["control_port"], 0)
        ui = cm.default_ui()
        ui["control_port"] = 0
        self.assertEqual(cm.yaml_from_ui(ui)["smisdr_control_port"], 0)

    def test_duc_commands_that_the_controls_cannot_show_are_kept(self):
        width, offset, gain, extra = cm.split_duc_commands(
            ["duc width 8", "DUC offset OFF", "duc gain auto", "duc cores 2", "duc gain 9", "duc width 12"])
        self.assertEqual((width, offset, gain), (8, False, "auto"))
        self.assertEqual(extra, "duc cores 2; duc gain 9; duc width 12")     # out of range: kept as written
        ui = cm.default_ui()
        ui.update(duc_extra=extra)
        self.assertIn("duc gain 9", cm.build_duc_commands(ui))

    def test_invalid_entries_get_defaults_and_are_named(self):
        ui, problems = cm.ui_from_yaml({"smisdr_data_port": 0, "smisdr_format": 9, "smisdr_iq_dsp": "esp",
                                        "smisdr_limiter": "yes", "smisdr_sample_rate": 7,
                                        "smisdr_iq_ref_clock": -1, "smisdr_duc_commands": 5,
                                        "smisdr_offset": True})
        self.assertEqual(sorted(problems), sorted(["smisdr_data_port", "smisdr_format", "smisdr_iq_dsp",
                                                   "smisdr_limiter", "smisdr_sample_rate",
                                                   "smisdr_iq_ref_clock", "smisdr_duc_commands"]))
        defaults = cm.default_ui()
        for name in ("data_port", "format", "iq_dsp", "limiter", "sample_rate", "ref_clock_mhz"):
            self.assertEqual(ui[name], defaults[name], name)
        self.assertTrue(ui["offset"])                                         # the valid one is kept

    def test_validation_uses_the_rules_of_the_drivers(self):
        ui = cm.default_ui()
        self.assertTrue(cm.validate(ui).ok)
        ui["host"] = "not a host!"
        result = cm.validate(ui)
        self.assertFalse(result.ok)
        self.assertIn("smisdr_host", result.errors[0])
        ui = cm.default_ui()
        ui["duc_gain"] = 9.0
        self.assertFalse(cm.validate(ui).ok)
        ui = cm.default_ui()
        ui["duc_extra"] = "width 8"                                           # does not start with 'duc '
        self.assertFalse(cm.validate(ui).ok)
        for host in ("192.168.1.60", "parlio", "parlio.local", "a-b.c"):
            ui = cm.default_ui()
            ui["host"] = host
            self.assertTrue(cm.validate(ui).ok, host)

    def test_warnings(self):
        ui = cm.default_ui()
        ui["control_port"] = 0
        warnings = cm.validate(ui).warnings
        self.assertTrue(any("auto" in w for w in warnings), warnings)         # raw rate auto needs the control port
        ui.update(sample_rate="5", iq_dsp="soft")
        warnings = cm.validate(ui).warnings
        self.assertTrue(any("control port is off" in w for w in warnings), warnings)
        ui.update(iq_dsp="auto")
        self.assertEqual(cm.validate(ui).warnings, [])

    def test_save_keeps_everything_else_and_leaves_no_temp_file(self):
        self.write({"modulator_playlist_mode": "m3u", "STM_IP_address": "10.0.0.5", "audio_mix_level": 0.7})
        ui = cm.default_ui()
        ui.update(host="10.0.0.9", offset=True)
        cm.save(cm.validate(ui).entries, self.path)
        data = self.read()
        self.assertEqual((data["modulator_playlist_mode"], data["STM_IP_address"], data["audio_mix_level"]),
                         ("m3u", "10.0.0.5", 0.7))
        self.assertEqual((data["smisdr_host"], data["smisdr_offset"]), ("10.0.0.9", True))
        self.assertEqual(os.listdir(self.tmp), ["config_wizard.yaml"])
        # what was saved is what the drivers read
        cfg = settings.load_settings(self.path)
        self.assertEqual((cfg["host"], cfg["offset"]), ("10.0.0.9", True))

    def test_save_creates_a_missing_file(self):
        cm.save(cm.yaml_from_ui(cm.default_ui()), self.path)
        self.assertEqual(self.read()["smisdr_data_port"], 1234)

    def test_unreadable_files_are_not_overwritten(self):
        with open(self.path, "w") as fh:
            fh.write("a: [unclosed\n")
        with self.assertRaises(cm.ConfigSaveError):
            cm.save(cm.yaml_from_ui(cm.default_ui()), self.path)
        with open(self.path) as fh:
            self.assertEqual(fh.read(), "a: [unclosed\n")
        with open(self.path, "w") as fh:
            fh.write("- just\n- a list\n")
        with self.assertRaises(cm.ConfigSaveError):
            cm.save(cm.yaml_from_ui(cm.default_ui()), self.path)
        with self.assertRaises(cm.ConfigSaveError):
            cm.load(self.path)

    def test_load_of_a_missing_file_gives_the_defaults(self):
        ui, problems = cm.load(os.path.join(self.tmp, "nothing.yaml"))
        self.assertEqual((ui, problems), (cm.default_ui(), []))


# ======================================================================================
class HostOverrideTest(DriverTestCase):
    driver = "smisdr_iq"

    def control(self, params):
        Control, _ = self.modules()
        ctrl = Control()
        return ctrl, Recorder(ctrl), ctrl.config_socket(params)

    def test_smisdr_host_wins_over_the_ip_field(self):
        self.write_config(smisdr_host="127.0.0.1")
        ctrl, rec, ok = self.control({"HostAddress": "10.9.9.9"})
        self.assertTrue(ok, rec.errors)
        self.assertEqual(ctrl.host, "127.0.0.1")

    def test_without_it_the_ip_field_is_used_and_an_empty_one_is_an_error(self):
        self.write_config()
        ctrl, rec, ok = self.control({"HostAddress": " 127.0.0.1 "})
        self.assertTrue(ok)
        self.assertEqual(ctrl.host, "127.0.0.1")
        ctrl, rec, ok = self.control({"HostAddress": ""})
        self.assertFalse(ok)
        self.assertIn("IP address", rec.errors[0])

    def test_smisdr_host_makes_the_ip_field_unnecessary(self):
        self.write_config(smisdr_host="127.0.0.1")
        ctrl, rec, ok = self.control({"HostAddress": ""})
        self.assertTrue(ok, rec.errors)

    def test_invalid_host_is_reported(self):
        self.write_config(smisdr_host="http://parlio:80")
        ctrl, rec, ok = self.control({"HostAddress": "127.0.0.1"})
        self.assertFalse(ok)
        self.assertIn("smisdr_host", rec.errors[0])

    def test_a_played_chain_uses_the_host_of_the_settings(self):
        self.write_config(smisdr_host="127.0.0.1")
        path = self.wav("a.wav", 5_000)
        worker, rec, _ = self.start([path], check_config=False)
        worker.get_configparameters()["HostAddress"] = ""
        import time
        self.assertTrue(worker.sdrcontrol.config_socket({"HostAddress": ""}))
        self.run_worker(worker)
        time.sleep(0.15)
        self.assertEqual(rec.errors, [], rec.errors)
        self.assertEqual(len(self.device.connections), 1)


# ======================================================================================
class PanelTest(TmpCase):
    def make(self, data=None, **kwargs):
        from dev_drivers.smisdr_common.config_panel import SmisdrSettingsPanel
        if data is not None:
            self.write(data)
        panel = SmisdrSettingsPanel(path=self.path, **kwargs)
        return panel

    def change_and_save(self, panel):
        self.assertTrue(panel._timer.isActive(), "a change must start the save timer")
        panel._timer.fire()

    # ---- construction and loading ---------------------------------------------------
    def test_starts_collapsed_with_the_defaults_and_does_not_write_anything(self):
        panel = self.make()
        self.assertTrue(panel.isCheckable())
        self.assertFalse(panel.isChecked())
        self.assertFalse(panel._scroll.isVisible())
        self.assertEqual(panel._collect(), cm.default_ui())
        self.assertFalse(os.path.exists(self.path))                           # loading is not a change
        self.assertFalse(panel._timer.isActive())

    def test_expanding_shows_the_controls(self):
        panel = self.make()
        panel.setChecked(True)
        self.assertTrue(panel._scroll.isVisible())
        panel.setChecked(False)
        self.assertFalse(panel._scroll.isVisible())

    def test_loads_the_values_of_the_file(self):
        panel = self.make({
            "smisdr_host": "parlio.local", "smisdr_data_port": 4321, "smisdr_control_port": 0,
            "smisdr_iq_ref_clock": 100000000, "smisdr_sample_rate": 12.5, "smisdr_format": 816,
            "smisdr_offset": True, "smisdr_limiter": False, "smisdr_mode_switch": False,
            "smisdr_iq_dsp": "soft", "smisdr_upconverter_path": "/opt/up",
            "smisdr_duc_commands": ["duc width 8", "duc offset on", "duc gain 1.5", "duc cores 2"]})
        ui = panel._collect()
        self.assertEqual(ui["host"], "parlio.local")
        self.assertEqual((ui["data_port"], ui["control_port"], ui["ref_clock_mhz"]), (4321, 0, 100.0))
        self.assertEqual((ui["sample_rate"], ui["format"], ui["offset"]), ("12.5", 816, True))
        self.assertEqual((ui["limiter"], ui["mode_switch"], ui["iq_dsp"]), (False, False, "soft"))
        self.assertEqual((ui["duc_width"], ui["duc_offset"], ui["duc_gain"], ui["duc_extra"]),
                         (8, True, 1.5, "duc cores 2"))
        self.assertEqual(ui["upconverter_path"], "/opt/up")
        self.assertFalse(panel._timer.isActive())

    def test_invalid_entries_are_named_and_the_file_is_not_touched(self):
        panel = self.make({"smisdr_format": 9, "other": 1})
        self.assertIn("smisdr_format", panel._status.text())
        self.assertEqual(self.read(), {"smisdr_format": 9, "other": 1})

    def test_an_unreadable_file_is_reported(self):
        with open(self.path, "w") as fh:
            fh.write("a: [unclosed\n")
        panel = self.make()
        self.assertIn("cannot read", panel._status.text())
        self.assertEqual(panel._collect(), cm.default_ui())

    # ---- saving ---------------------------------------------------------------------------
    def test_a_change_is_saved_when_the_timer_fires(self):
        panel = self.make({"STM_IP_address": "10.0.0.5"})
        panel._offset.setChecked(True)
        self.assertEqual(self.read(), {"STM_IP_address": "10.0.0.5"})          # not yet
        self.change_and_save(panel)
        data = self.read()
        self.assertTrue(data["smisdr_offset"])
        self.assertEqual(data["STM_IP_address"], "10.0.0.5")
        self.assertIn("saved", panel._status.text())
        self.assertEqual(panel._status.styleSheet(), "color: #2a7a2a")

    def test_many_quick_changes_are_one_write(self):
        panel = self.make()
        panel._data_port.setValue(1235)
        panel._data_port.setValue(1236)
        panel._host.setText("a")
        panel._host.setText("ab")
        self.assertEqual(panel._timer.starts, 4)
        panel._timer.fire()
        self.assertEqual(self.read()["smisdr_data_port"], 1236)
        panel._timer.fire()                                                   # nothing pending: no second write
        self.assertEqual(os.listdir(self.tmp), ["config_wizard.yaml"])

    def test_every_control_reaches_the_file(self):
        panel = self.make()
        panel._host.setText("10.1.2.3")
        panel._data_port.setValue(4000)
        panel._control_port.setValue(6000)
        panel._mode_switch.setChecked(False)
        panel._iq_dsp.setCurrentIndex(panel._iq_dsp.findData("fpga"))
        panel._ref_clock.setValue(100.0)
        panel._sample_rate.setCurrentIndex(panel._sample_rate.findData("10"))
        panel._format.setCurrentIndex(panel._format.findData("12"))
        panel._offset.setChecked(True)
        panel._limiter.setChecked(False)
        panel._tool_path.setText("/x/up")
        panel.save_now()
        data = self.read()
        self.assertEqual(data["smisdr_host"], "10.1.2.3")
        self.assertEqual((data["smisdr_data_port"], data["smisdr_control_port"]), (4000, 6000))
        self.assertEqual((data["smisdr_mode_switch"], data["smisdr_iq_dsp"]), (False, "fpga"))
        self.assertEqual(data["smisdr_iq_ref_clock"], 100000000)
        self.assertEqual((data["smisdr_sample_rate"], data["smisdr_format"]), (10, 12))
        self.assertEqual((data["smisdr_offset"], data["smisdr_limiter"]), (True, False))
        self.assertEqual(data["smisdr_upconverter_path"], "/x/up")
        # and the drivers accept exactly this
        cfg = settings.load_settings(self.path)
        self.assertEqual((cfg["host"], cfg["format"], cfg["offset"], cfg["iq_dsp"]), ("10.1.2.3", 12, True, "fpga"))

    def test_soft_duc_controls_make_the_commands(self):
        panel = self.make()
        panel._duc_width.setCurrentIndex(panel._duc_width.findData("8"))
        panel._duc_offset.setCurrentIndex(panel._duc_offset.findData("on"))
        panel._duc_gain.setCurrentIndex(panel._duc_gain.findData("manual"))
        panel._duc_gain_value.setValue(1.5)
        panel._duc_extra.setText("duc cores 2")
        panel.save_now()
        self.assertEqual(self.read()["smisdr_duc_commands"],
                         ["duc width 8", "duc offset on", "duc gain 1.5", "duc cores 2"])
        panel._duc_gain.setCurrentIndex(panel._duc_gain.findData("auto"))
        panel._duc_width.setCurrentIndex(panel._duc_width.findData("keep"))
        panel.save_now()
        self.assertEqual(self.read()["smisdr_duc_commands"], ["duc offset on", "duc gain auto", "duc cores 2"])

    def test_an_invalid_value_is_not_saved_and_says_why(self):
        panel = self.make({"STM_IP_address": "10.0.0.5"})
        panel._host.setText("not a host!")
        self.change_and_save(panel)
        self.assertEqual(self.read(), {"STM_IP_address": "10.0.0.5"})
        self.assertIn("not saved", panel._status.text())
        self.assertIn("smisdr_host", panel._status.text())
        self.assertEqual(panel._status.styleSheet(), "color: #b00020")
        panel._host.setText("10.0.0.7")                                       # corrected: saved
        self.change_and_save(panel)
        self.assertEqual(self.read()["smisdr_host"], "10.0.0.7")

    def test_a_warning_is_shown_but_the_value_is_saved(self):
        panel = self.make()
        panel._control_port.setValue(0)
        self.change_and_save(panel)
        self.assertEqual(self.read()["smisdr_control_port"], 0)
        self.assertIn("saved", panel._status.text())
        self.assertIn("Note", panel._status.text())
        self.assertEqual(panel._status.styleSheet(), "color: #b36b00")

    def test_a_write_error_is_reported(self):
        panel = self.make()
        original = cm.save
        cm.save = lambda *a, **k: (_ for _ in ()).throw(cm.ConfigSaveError("cannot write config_wizard.yaml"))
        try:
            panel._offset.setChecked(True)
            self.change_and_save(panel)
        finally:
            cm.save = original
        self.assertIn("not saved", panel._status.text())
        self.assertIn("cannot write", panel._status.text())

    def test_restore_defaults(self):
        panel = self.make({"smisdr_offset": True, "smisdr_format": 14, "smisdr_host": "x.y"})
        panel._defaults.click()
        self.assertEqual(panel._collect(), cm.default_ui())
        data = self.read()
        self.assertEqual((data["smisdr_offset"], data["smisdr_format"], data["smisdr_host"]), (False, 8, ""))

    def test_reload_shows_changes_made_to_the_file_meanwhile(self):
        panel = self.make({"smisdr_format": 10})
        self.assertEqual(panel._collect()["format"], 10)
        self.write({"smisdr_format": 14})
        panel.reload()
        self.assertEqual(panel._collect()["format"], 14)
        self.assertFalse(panel._timer.isActive())

    # ---- enabling and hints ------------------------------------------------------------------
    def test_controls_follow_what_can_work(self):
        panel = self.make()
        self.assertTrue(panel._iq_dsp.isEnabled() and panel._duc_width.isEnabled())
        self.assertFalse(panel._duc_gain_value.isEnabled())                    # only for 'fixed value'
        panel._duc_gain.setCurrentIndex(panel._duc_gain.findData("manual"))
        self.assertTrue(panel._duc_gain_value.isEnabled())
        panel._iq_dsp.setCurrentIndex(panel._iq_dsp.findData("fpga"))          # FPGA: no soft DUC settings
        for widget in (panel._duc_width, panel._duc_offset, panel._duc_gain, panel._duc_extra,
                       panel._duc_gain_value):
            self.assertFalse(widget.isEnabled())
        panel._iq_dsp.setCurrentIndex(panel._iq_dsp.findData("auto"))
        panel._control_port.setValue(0)                                        # no control port: nothing is sent
        for widget in (panel._mode_switch, panel._iq_dsp, panel._duc_width, panel._duc_extra):
            self.assertFalse(widget.isEnabled())
        panel._control_port.setValue(5000)
        panel._mode_switch.setChecked(False)
        self.assertFalse(panel._iq_dsp.isEnabled())
        self.assertTrue(panel._mode_switch.isEnabled())

    def test_the_address_hint_follows_the_ip_field(self):
        from tests.qt_widgets_strict import QLineEdit
        panel = self.make()
        ip = QLineEdit()
        panel.set_ip_source(ip)
        self.assertEqual(panel._ip_hint.text(), "The IP address of the network device is used.")
        ip.setText("192.168.1.50")
        self.assertIn("192.168.1.50", panel._ip_hint.text())
        panel._host.setText("parlio.local")
        self.assertIn("parlio.local is used instead of the IP address", panel._ip_hint.text())
        panel.set_ip_source(None)                                              # a skin without the field
        self.assertTrue(panel._ip_hint.text())

    def test_the_upconverter_hint(self):
        panel = self.make()
        exe = os.path.join(self.tmp, "cohi_native_upconverter")
        panel._tool_path.setText(os.path.join(self.tmp, "missing"))
        self.assertIn("not found", panel._tool_hint.text())
        with open(exe, "w") as fh:
            fh.write("x")
        panel._tool_path.setText(exe)
        self.assertIn("found (" + exe, panel._tool_hint.text())

    def test_browse_sets_the_path(self):
        from tests.qt_widgets_strict import QFileDialog
        panel = self.make()
        QFileDialog.result = ("/chosen/up", "")
        panel._browse.click()
        self.assertEqual(panel._tool_path.text(), "/chosen/up")
        self.assertTrue(panel._timer.isActive())
        QFileDialog.result = ("", "")                                          # cancelled: unchanged
        panel._timer.stop()
        panel._browse.click()
        self.assertEqual(panel._tool_path.text(), "/chosen/up")
        self.assertFalse(panel._timer.isActive())

    def test_every_control_has_a_tool_tip_naming_its_key(self):
        panel = self.make()
        for widget in (panel._host, panel._data_port, panel._control_port, panel._mode_switch,
                       panel._iq_dsp, panel._ref_clock, panel._sample_rate, panel._format, panel._offset,
                       panel._limiter, panel._tool_path):
            self.assertTrue(widget.toolTip(), widget)
        keys = " ".join(w.toolTip() for w in (panel._host, panel._data_port, panel._control_port,
                                              panel._mode_switch, panel._iq_dsp, panel._ref_clock,
                                              panel._sample_rate, panel._format, panel._offset,
                                              panel._limiter, panel._tool_path, panel._duc_extra))
        for key in cm.ALL_YAML_KEYS:
            self.assertIn(key, keys, key)


# ======================================================================================
class DialogGlueTest(TmpCase):
    """core/configdialog.py with a substitute for the generated UI (which needs the whole of Qt)"""

    def setUp(self):
        super().setUp()
        import types
        from tests import qt_widgets_strict as q

        class FakeDialog(q.QWidget):
            def __init__(self, parent=None):
                super().__init__(parent)
                self.shown = []

            def show(self): self.shown.append("show")
            def raise_(self): self.shown.append("raise")
            def activateWindow(self): self.shown.append("activate")
            def close(self): self.shown.append("close")

        class Parented(q.QWidget):
            def __init__(self, parent=None):
                super().__init__(parent)
                self._p = parent

            def parent(self): return self._p

        class ParentedLineEdit(q.QLineEdit):
            def __init__(self, parent=None):
                super().__init__()
                self._p = parent

            def parent(self): return self._p

        class Layout(q.QVBoxLayout):
            def insertWidget(self, index, widget): self.items.insert(index, widget)

        class Ui:
            def setupUi(self, dialog):
                self.verticalLayout_cfg = Layout()
                groups = {}
                for name in ("groupBox_cfg_stemlab", "groupBox_cfg_general", "groupBox_cfg_test"):
                    groups[name] = q.QGroupBox("", None)
                    setattr(self, name, groups[name])
                    self.verticalLayout_cfg.addWidget(groups[name])

        # the names of the dialog widgets are those of CONFIG_WIDGETS
        widget_names = ("pushButton_IP", "lineEdit_IPAddress", "playrec_label_startuptab",
                        "playrec_comboBox_startuptab", "playrec_pushButton_recordingpath",
                        "playrec_lineEdit_recordingpath", "playrec_radioButtonpushButton_write_logfile",
                        "checkBox_UTC", "core_checkBox_show_spectrum", "checkBox_TESTMODE")

        class Ui2(Ui):
            def setupUi(self, dialog):
                self.verticalLayout_cfg = Layout()
                for name in ("groupBox_cfg_stemlab", "groupBox_cfg_general", "groupBox_cfg_test"):
                    group = q.QGroupBox("", None)
                    setattr(self, name, group)
                    self.verticalLayout_cfg.addWidget(group)
                for n, name in enumerate(widget_names):
                    group = (self.groupBox_cfg_stemlab if n < 2 else
                             self.groupBox_cfg_general if n < 9 else self.groupBox_cfg_test)
                    setattr(self, name, ParentedLineEdit(group) if name == "lineEdit_IPAddress"
                            else Parented(group))
                self.buttonBox_cfg = types.SimpleNamespace(
                    rejected=types.SimpleNamespace(connect=lambda slot: None))

        fake_ui = types.ModuleType("core.config_dialog")
        fake_ui.Ui_ConfigDialog = Ui2
        self._saved = {k: sys.modules.get(k) for k in ("core.config_dialog", "core.configdialog")}
        sys.modules["core.config_dialog"] = fake_ui
        sys.modules.pop("core.configdialog", None)
        import PyQt5.QtWidgets
        self._old_dialog = getattr(PyQt5.QtWidgets, "QDialog", None)
        PyQt5.QtWidgets.QDialog = FakeDialog
        self.addCleanup(self._restore)
        import core.configdialog as configdialog
        self.configdialog = configdialog
        self.q, self.widget_names = q, widget_names
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp)                                   # the panel reads ./config_wizard.yaml
        self.addCleanup(os.chdir, self.old_cwd)

    def _restore(self):
        import PyQt5.QtWidgets
        if self._old_dialog is None:
            del PyQt5.QtWidgets.QDialog
        else:
            PyQt5.QtWidgets.QDialog = self._old_dialog
        for key, module in self._saved.items():
            if module is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = module

    def test_the_panel_sits_between_the_network_group_and_the_general_group(self):
        dialog = self.configdialog.ConfigDialog()
        self.assertIsNotNone(dialog.smisdr_panel)
        items = dialog.ui.verticalLayout_cfg.items
        self.assertIs(items[0], dialog.ui.groupBox_cfg_stemlab)
        self.assertIs(items[1], dialog.smisdr_panel)
        self.assertIs(items[2], dialog.ui.groupBox_cfg_general)

    def test_without_the_smisdr_drivers_the_dialog_is_as_before(self):
        import builtins
        real_import = builtins.__import__

        def refuse(name, *args, **kwargs):
            if name.startswith("dev_drivers.smisdr_common.config_panel"):
                raise ImportError(name)
            return real_import(name, *args, **kwargs)
        builtins.__import__ = refuse
        try:
            dialog = self.configdialog.ConfigDialog()
        finally:
            builtins.__import__ = real_import
        self.assertIsNone(dialog.smisdr_panel)
        self.assertEqual(len(dialog.ui.verticalLayout_cfg.items), 3)
        gui = type("Gui", (), {})()
        dialog.attach_to(gui)                               # still works
        dialog.show_dialog()

    def test_a_fault_in_the_panel_does_not_stop_the_dialog(self):
        import dev_drivers.smisdr_common.config_panel as panel_module
        original = panel_module.SmisdrSettingsPanel.__init__

        def broken(self, *a, **k):
            raise RuntimeError("boom")
        panel_module.SmisdrSettingsPanel.__init__ = broken
        try:
            with self.assertLogs("core.configdialog", level="ERROR"):
                dialog = self.configdialog.ConfigDialog()
        finally:
            panel_module.SmisdrSettingsPanel.__init__ = original
        self.assertIsNone(dialog.smisdr_panel)

    def test_attach_gives_the_panel_the_ip_field(self):
        dialog = self.configdialog.ConfigDialog()
        gui = type("Gui", (), {})()                         # a skin without the config widgets
        dialog.attach_to(gui)
        self.assertIs(dialog.smisdr_panel._ip_source, dialog.ui.lineEdit_IPAddress)
        # a skin with its own IP field: the panel follows that one
        own = self.q.QLineEdit()
        gui2 = type("Gui", (), {})()
        gui2.lineEdit_IPAddress = own
        dialog2 = self.configdialog.ConfigDialog()
        dialog2.attach_to(gui2)
        self.assertIs(dialog2.smisdr_panel._ip_source, own)
        own.setText("10.0.0.8")
        self.assertIn("10.0.0.8", dialog2.smisdr_panel._ip_hint.text())

    def test_opening_the_dialog_reloads_the_file(self):
        dialog = self.configdialog.ConfigDialog()
        dialog.attach_to(type("Gui", (), {})())
        self.assertEqual(dialog.smisdr_panel._collect()["format"], 8)
        self.write({"smisdr_format": 12})
        dialog.show_dialog()
        self.assertEqual(dialog.smisdr_panel._collect()["format"], 12)
        self.assertEqual(dialog.shown, ["show", "raise", "activate"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
