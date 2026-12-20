"""
dev_drivers/live_control.py
===========================
UDP field strength control of the live stations (AMWaveSynth protocol).

The DSP libraries (libdspflmod, libdspfl2k, libdspadlm) open the UDP port themselves; this module
only reads the setting and hands it to the library.  One text datagram per command:

    FREQ_HZ:GAIN        e.g.  603000:0.35

FREQ_HZ is the carrier frequency of the station in Hz as in the station list (tolerance < 1 Hz),
GAIN scales carrier and modulation together: 1.0 = unchanged (start value), 0 = station off,
negative values count as 0, values above 16 are limited.  Frequencies without a station are
ignored.  Test:   echo -n "603000:0.3" | nc -u -w0 127.0.0.1 8888

Sferics (lightning), second port, AMWaveSynth protocol:

    AMPLITUDE:DURATION_MS     e.g.  800:12.5

A flash is a noise burst with an exponentially decaying envelope (fall to 1 % after DURATION_MS);
AMPLITUDE/128 is its peak value relative to a station carrier at gain 1.0.  AMPLITUDE <= 0, a
negative duration and malformed datagrams are ignored, AMPLITUDE is limited to 1e6.
Test:   echo -n "800:12.5" | nc -u -w0 127.0.0.1 8889

Band noise floor, third port, AMWaveSynth protocol:

    SNR_DB[:BW_KHZ[:TILT]]    or    off        e.g.  35:9   or   35:9:1   or   off

SNR_DB is the carrier to noise ratio of an unmodulated station carrier at gain 1.0 in the reference
bandwidth BW_KHZ (default 9 kHz); 100 or more = off, limited to -20.  The noise is white over the
generated band; TILT 1 gives ITU-R P.372 man-made noise (power density ~ f^-2.77, two one-pole low
passes at 150 / 400 kHz on the absolute RF frequency, SNR valid at 1 MHz), TILT 0 / no third field =
white.  Test:   echo -n "35:9:1" | nc -u -w0 127.0.0.1 8890

Settings in config_wizard.yaml (optional):

    live_control_port: 8888      # UDP port, all network interfaces; 0 / off = no control port
    live_sferics_port: 8889      # UDP port of the sferics;          0 / off = no sferics
    live_noise_port:   8890      # UDP port of the noise floor;      0 / off = no noise floor

It applies to all drivers with live stations: fl2k_universal (real RF output), stemlab_universal
and smisdr_iq_universal / smisdr_raw_universal (complex I/Q resp. real output of the same engine)
and ADALM2000_universal.  The gains are held in the running engine only: a new Play starts again
with 1.0, so a simulator should repeat its values periodically.
"""
import ctypes

import yaml

DEFAULT_LIVE_CONTROL_PORT = 8888
DEFAULT_LIVE_SFERICS_PORT = 8889
DEFAULT_LIVE_NOISE_PORT = 8890
CONFIG_FILE = "config_wizard.yaml"
KEY = "live_control_port"
SFERICS_KEY = "live_sferics_port"
NOISE_KEY = "live_noise_port"


def parse_port(value):
    """config value -> UDP port 0..65535 (0 = off); None if the value is invalid."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("off", "no", "none", "false"):
            return 0
        value = text
    try:
        port = int(value)
    except (TypeError, ValueError):
        return None
    return port if 0 <= port <= 65535 else None


def read_port(path=CONFIG_FILE, key=KEY, default=DEFAULT_LIVE_CONTROL_PORT):
    """UDP port ``key`` from config_wizard.yaml (current working directory); ``default`` if missing."""
    try:
        with open(path, "r") as stream:
            cfg = yaml.safe_load(stream) or {}
    except (OSError, yaml.YAMLError):
        return default
    if not isinstance(cfg, dict) or cfg.get(key) is None:
        return default
    port = parse_port(cfg[key])
    if port is None:
        print("[live_control] {}: invalid value {!r} in {}, using {}".format(
            key, cfg[key], path, default))
        return default
    return port


def read_sferics_port(path=CONFIG_FILE):
    """live_sferics_port from config_wizard.yaml, default 8889 (0 = off)."""
    return read_port(path, SFERICS_KEY, DEFAULT_LIVE_SFERICS_PORT)


def read_noise_port(path=CONFIG_FILE):
    """live_noise_port from config_wizard.yaml, default 8890 (0 = off)."""
    return read_port(path, NOISE_KEY, DEFAULT_LIVE_NOISE_PORT)


def apply(lib, func_name, handle, tag, port=None):
    """Start the field strength control in an engine.

    Call right AFTER the stations were configured in the library (the library takes the carrier
    frequencies from there).  ``func_name`` is dsp_flmod_set_control_port, dsp_fl2k_set_control_port,
    dsp_adlm_set_control_port or the matching ..._set_sferics_port / ..._set_noise_port (ports from
    live_sferics_port / live_noise_port).  Never raises: an old library without the function, a busy port
    etc. only mean that the field strength control is not available.  Returns True if the UDP
    receiver of the library is running.
    """
    if port is None:
        if "sferics" in func_name:
            port = read_sferics_port()
        elif "noise" in func_name:
            port = read_noise_port()
        else:
            port = read_port()
    func = getattr(lib, func_name, None)
    if func is None:
        if port > 0:
            print("[{}] library without {}: UDP remote control not available "
                  "(rebuild the DSP libraries)".format(tag, func_name))
        return False
    try:
        func.restype = ctypes.c_int
        func.argtypes = [ctypes.c_void_p, ctypes.c_int]
        return bool(func(handle, int(port)))
    except Exception as exc:                       # must never break the start of a play
        print("[{}] {} failed: {}".format(tag, func_name, exc))
        return False
