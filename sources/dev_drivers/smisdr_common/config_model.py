"""
smisdr_common/config_model.py
=============================
The settings of the smiSDR / parlioSDR drivers as the Configuration dialog shows them (no Qt, so
everything in here is tested without a GUI): conversion between the dialog values and the
``smisdr_*`` entries of config_wizard.yaml, validation with the same rules the drivers apply, and
a careful write of the file.

The dialog works with a flat dict of friendly values (``ui``), the file with the typed entries
(``yaml``). The drivers read the file when a play starts (settings.load_settings), so a saved change
takes effect with the next Play, without a restart.
"""
import os
import tempfile

from dev_drivers.smisdr_common import protocol, settings

CONFIG_FILE = "config_wizard.yaml"

SAMPLE_RATES_MSPS = ("auto", "5", "10", "12.5")
FORMATS = protocol.FORMATS                              # (8, 816, 10, 12, 14)
IQ_DSP_VALUES = ("auto", "soft", "fpga")
GAIN_MIN, GAIN_MAX = 0.01, 4.0                          # "duc gain" range of the parlioSDR firmware

# key of the yaml file for every dialog value
YAML_KEYS = {
    "host": "smisdr_host",
    "data_port": "smisdr_data_port",
    "control_port": "smisdr_control_port",
    "ref_clock_mhz": "smisdr_iq_ref_clock",
    "sample_rate": "smisdr_sample_rate",
    "format": "smisdr_format",
    "offset": "smisdr_offset",
    "upconverter_path": "smisdr_upconverter_path",
    "limiter": "smisdr_limiter",
    "mode_switch": "smisdr_mode_switch",
    "iq_dsp": "smisdr_iq_dsp",
}
ALL_YAML_KEYS = tuple(YAML_KEYS.values()) + ("smisdr_duc_commands",)


class ConfigSaveError(Exception):
    """config_wizard.yaml cannot be read or written (message for the user)"""


def default_ui():
    return {
        "host": "", "data_port": 1234, "control_port": 5000, "ref_clock_mhz": 50.0,
        "sample_rate": "auto", "format": 8, "offset": False, "upconverter_path": "",
        "limiter": True, "mode_switch": True, "iq_dsp": "auto",
        # settings of the soft DUC: None = do not send (the ESP32 keeps its own setting)
        "duc_width": None,            # 8 | 16
        "duc_offset": None,           # True | False
        "duc_gain": None,             # "auto" | float 0.01 .. 4.0
        "duc_extra": "",              # further "duc ..." commands, separated by ;
    }


# ---- duc commands <-> controls ----------------------------------------------------------
def build_duc_commands(ui):
    """the 'duc ...' commands for the soft DUC that the controls stand for"""
    commands = []
    if ui.get("duc_width") in (8, 16):
        commands.append("duc width {}".format(ui["duc_width"]))
    if ui.get("duc_offset") is not None:
        commands.append("duc offset {}".format("on" if ui["duc_offset"] else "off"))
    gain = ui.get("duc_gain")
    if gain == "auto":
        commands.append("duc gain auto")
    elif isinstance(gain, (int, float)) and not isinstance(gain, bool):
        commands.append("duc gain {:g}".format(float(gain)))
    for part in str(ui.get("duc_extra") or "").split(";"):
        part = part.strip()
        if part:
            commands.append(part)
    return commands


def split_duc_commands(commands):
    """list of commands -> (width, offset, gain, extra): what the controls can show; everything
    else is kept as 'extra', so a hand-written entry of the file is never lost"""
    width = offset = gain = None
    extra = []
    for command in commands or []:
        parts = str(command).strip().split()
        low = [p.lower() for p in parts]
        if len(parts) == 3 and low[:2] == ["duc", "width"] and low[2] in ("8", "16") and width is None:
            width = int(low[2])
        elif len(parts) == 3 and low[:2] == ["duc", "offset"] and low[2] in ("on", "off") and offset is None:
            offset = low[2] == "on"
        elif len(parts) == 3 and low[:2] == ["duc", "gain"] and gain is None and _gain_value(low[2]) is not None:
            gain = _gain_value(low[2])
        else:
            extra.append(" ".join(parts))
    return width, offset, gain, "; ".join(extra)


def _gain_value(text):
    if text == "auto":
        return "auto"
    try:
        value = float(text)
    except ValueError:
        return None
    return value if GAIN_MIN <= value <= GAIN_MAX else None


# ---- file <-> dialog ----------------------------------------------------------------------
def ui_from_yaml(raw):
    """entries of config_wizard.yaml -> (ui, problems). Missing entries get the defaults; an entry
    with an invalid value gets the default as well and is named in ``problems``."""
    ui = default_ui()
    problems = []
    raw = raw if isinstance(raw, dict) else {}

    def take(key, convert):
        if key in raw and raw[key] is not None:
            try:
                return convert(raw[key])
            except (TypeError, ValueError):
                problems.append(key)
        return None

    def as_bool(value):
        if isinstance(value, bool):
            return value
        raise ValueError

    def as_port(value):
        port = protocol.parse_control_port(value)
        return 0 if port is None else port

    def as_rate(value):
        rate = protocol.parse_rate_setting(value)
        if rate is None:
            raise ValueError
        return "auto" if rate == protocol.RATE_AUTO else "{:g}".format(rate / 1e6)

    def as_format(value):
        fmt = int(value)
        if fmt not in FORMATS:
            raise ValueError
        return fmt

    def as_dsp(value):
        text = str(value).strip().lower()
        if text not in IQ_DSP_VALUES:
            raise ValueError
        return text

    def as_data_port(value):
        port = int(value)
        if not 1 <= port <= 65535:
            raise ValueError
        return port

    def as_mhz(value):
        hz = float(value)
        if hz <= 0:
            raise ValueError
        return hz / 1e6

    for name, key, convert in (
            ("host", "smisdr_host", lambda v: str(v).strip()),
            ("data_port", "smisdr_data_port", as_data_port),
            ("control_port", "smisdr_control_port", as_port),
            ("ref_clock_mhz", "smisdr_iq_ref_clock", as_mhz),
            ("sample_rate", "smisdr_sample_rate", as_rate),
            ("format", "smisdr_format", as_format),
            ("offset", "smisdr_offset", as_bool),
            ("upconverter_path", "smisdr_upconverter_path", lambda v: str(v).strip()),
            ("limiter", "smisdr_limiter", as_bool),
            ("mode_switch", "smisdr_mode_switch", as_bool),
            ("iq_dsp", "smisdr_iq_dsp", as_dsp)):
        value = take(key, convert)
        if value is not None:
            ui[name] = value

    commands = raw.get("smisdr_duc_commands")
    if isinstance(commands, str):
        commands = [commands]
    if commands is not None and not isinstance(commands, list):
        problems.append("smisdr_duc_commands")
        commands = None
    if commands is not None:
        ui["duc_width"], ui["duc_offset"], ui["duc_gain"], ui["duc_extra"] = split_duc_commands(commands)
    return ui, problems


def yaml_from_ui(ui):
    """dialog values -> the typed entries of config_wizard.yaml"""
    rate = ui["sample_rate"]
    return {
        "smisdr_host": str(ui["host"]).strip(),
        "smisdr_data_port": int(ui["data_port"]),
        "smisdr_control_port": int(ui["control_port"]),               # 0 = no control port
        "smisdr_iq_ref_clock": int(round(float(ui["ref_clock_mhz"]) * 1e6)),
        "smisdr_sample_rate": "auto" if rate == "auto" else (int(float(rate)) if float(rate).is_integer()
                                                              else float(rate)),
        "smisdr_format": int(ui["format"]),
        "smisdr_offset": bool(ui["offset"]),
        "smisdr_upconverter_path": str(ui["upconverter_path"]).strip(),
        "smisdr_limiter": bool(ui["limiter"]),
        "smisdr_mode_switch": bool(ui["mode_switch"]),
        "smisdr_iq_dsp": ui["iq_dsp"],
        "smisdr_duc_commands": build_duc_commands(ui),
    }


class Checked:
    """result of validate()"""

    def __init__(self, entries, errors, warnings):
        self.entries = entries              # typed yaml entries (also if there are errors)
        self.errors = errors                # not saved while there are errors
        self.warnings = warnings            # saved, but the user should know

    @property
    def ok(self):
        return not self.errors


def validate(ui):
    """checks the values with the rules of the drivers (settings.parse_settings)"""
    errors, warnings = [], []
    try:
        entries = yaml_from_ui(ui)
    except (KeyError, TypeError, ValueError) as exc:
        return Checked({}, ["invalid value: {}".format(exc)], [])
    gain = ui.get("duc_gain")
    if isinstance(gain, (int, float)) and not isinstance(gain, bool) and not GAIN_MIN <= gain <= GAIN_MAX:
        errors.append("duc gain must be between {:g} and {:g}".format(GAIN_MIN, GAIN_MAX))
    try:
        cfg = settings.parse_settings(entries)
    except settings.SettingsError as exc:
        errors.append(str(exc))
        return Checked(entries, errors, warnings)
    problem = settings.raw_problem(cfg)
    if problem:
        warnings.append(problem)
    if cfg["control_port"] is None and (entries["smisdr_duc_commands"] or ui["iq_dsp"] != "auto"):
        # without a control port nothing is asked or switched: these settings have no effect
        warnings.append("the control port is off: the operating mode is not switched and the DUC "
                        "settings are not sent")
    return Checked(entries, errors, warnings)


def load(path=CONFIG_FILE):
    """-> (ui, problems); a missing file gives the defaults"""
    import yaml
    try:
        with open(path, "r", encoding="utf-8") as stream:
            raw = yaml.safe_load(stream)
    except FileNotFoundError:
        raw = {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigSaveError("cannot read {}: {}".format(path, exc)) from exc
    if raw is not None and not isinstance(raw, dict):
        raise ConfigSaveError("{} does not contain a mapping".format(path))
    return ui_from_yaml(raw)


def save(entries, path=CONFIG_FILE):
    """Writes the smisdr_* entries into config_wizard.yaml and leaves all other entries as they are.
    The file is read right before it is written and replaced in one step (os.replace), so a crash
    cannot leave a half-written configuration."""
    import yaml
    try:
        with open(path, "r", encoding="utf-8") as stream:
            data = yaml.safe_load(stream)
    except FileNotFoundError:
        data = {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigSaveError("cannot read {}: {}".format(path, exc)) from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigSaveError("{} does not contain a mapping".format(path))
    for key in ALL_YAML_KEYS:
        if key in entries:
            data[key] = entries[key]
    directory = os.path.dirname(os.path.abspath(path))
    handle, temp = tempfile.mkstemp(prefix=".config_wizard.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            yaml.safe_dump(data, stream, sort_keys=False, allow_unicode=True)
        try:
            os.replace(temp, path)
        except PermissionError:                   # Windows: another program keeps the file open
            raise ConfigSaveError("cannot write {}".format(path))
    except OSError as exc:
        raise ConfigSaveError("cannot write {}: {}".format(path, exc)) from exc
    finally:
        if os.path.exists(temp):
            os.remove(temp)
