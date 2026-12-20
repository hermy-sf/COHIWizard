"""
Tests of the UDP field strength control of the live stations (AMWaveSynth protocol "FREQ_HZ:GAIN"):

  * dev_drivers/live_control.py: setting live_control_port, hand-over to the library (pure Python)
  * sferics (lightning, "AMPLITUDE:DURATION_MS") and band noise floor ("SNR_DB[:BW_KHZ[:TILT]]")
    in the same engine; the noise floor also in the real-signal path (libdspadlm, audio-only mode)
  * the real engine libdspflmod (built from the real source WITH -ffast-math like the shipped
    library, see flmod_stub.py), complex pull API - the real FL2K output and the complex output
    use the same mixer:  gain of one station, other stations unchanged, NaN / garbage ignored

    cd sources && python3 -m unittest tests.test_live_control -v
"""
import ctypes
import os
import shutil
import socket
import sys
import tempfile
import time
import unittest

import numpy as np
import yaml

SOURCES = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SOURCES not in sys.path:
    sys.path.insert(0, SOURCES)

from dev_drivers import live_control                                     # noqa: E402
from tests import flmod_stub                                             # noqa: E402


class PortSetting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="live_control_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "config_wizard.yaml")

    def write(self, data):
        with open(self.path, "w") as fh:
            yaml.safe_dump(data, fh)

    def test_parse(self):
        p = live_control.parse_port
        self.assertEqual(p(8888), 8888)
        self.assertEqual(p("9000"), 9000)
        self.assertEqual(p(0), 0)
        self.assertEqual(p("off"), 0)
        for bad in (-1, 65536, "abc", True, 1.5e9, [1]):
            self.assertIsNone(p(bad), bad)

    def test_default_when_missing(self):
        self.assertEqual(live_control.read_port(os.path.join(self.tmp, "nothing.yaml")), 8888)
        self.write({"other": 1})
        self.assertEqual(live_control.read_port(self.path), 8888)

    def test_values(self):
        self.write({"live_control_port": 0})
        self.assertEqual(live_control.read_port(self.path), 0)
        self.write({"live_control_port": 9100})
        self.assertEqual(live_control.read_port(self.path), 9100)
        self.write({"live_control_port": "nonsense"})
        self.assertEqual(live_control.read_port(self.path), 8888)

    def test_apply_with_fake_library(self):
        calls = []

        class Func:                                   # like a ctypes function: attributes can be set
            def __call__(self, handle, port):
                calls.append((handle, port))
                return 1

        class Lib:
            dsp_x_set_control_port = Func()

        self.assertTrue(live_control.apply(Lib(), "dsp_x_set_control_port", 7, "test", port=8888))
        self.assertEqual(calls, [(7, 8888)])

    def test_sferics_port_setting(self):
        self.assertEqual(live_control.read_sferics_port(os.path.join(self.tmp, "nothing.yaml")), 8889)
        self.write({"live_control_port": 9000})
        self.assertEqual(live_control.read_sferics_port(self.path), 8889)      # independent keys
        self.assertEqual(live_control.read_port(self.path), 9000)
        self.write({"live_sferics_port": 0})
        self.assertEqual(live_control.read_sferics_port(self.path), 0)
        self.assertEqual(live_control.read_port(self.path), 8888)

    def test_apply_picks_the_sferics_port(self):
        calls = []

        class Func:
            def __call__(self, handle, port):
                calls.append(port)
                return 1

        class Lib:
            dsp_x_set_sferics_port = Func()
            dsp_x_set_control_port = Func()

        self.write({"live_control_port": 9000, "live_sferics_port": 9001})
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            live_control.apply(Lib(), "dsp_x_set_control_port", 1, "test")
            live_control.apply(Lib(), "dsp_x_set_sferics_port", 1, "test")
        finally:
            os.chdir(cwd)
        self.assertEqual(calls, [9000, 9001])

    def test_noise_port_setting(self):
        self.assertEqual(live_control.read_noise_port(os.path.join(self.tmp, "nothing.yaml")), 8890)
        self.write({"live_noise_port": 0, "live_sferics_port": 9001})
        self.assertEqual(live_control.read_noise_port(self.path), 0)
        self.assertEqual(live_control.read_sferics_port(self.path), 9001)

    def test_apply_picks_the_noise_port(self):
        calls = []

        class Func:
            def __call__(self, handle, port):
                calls.append(port)
                return 1

        class Lib:
            dsp_x_set_noise_port = Func()

        self.write({"live_control_port": 9000, "live_sferics_port": 9001, "live_noise_port": 9002})
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            live_control.apply(Lib(), "dsp_x_set_noise_port", 1, "test")
        finally:
            os.chdir(cwd)
        self.assertEqual(calls, [9002])

    def test_old_library_without_function(self):
        self.assertFalse(live_control.apply(object(), "dsp_flmod_set_control_port", 1, "test", port=8888))


class Station(ctypes.Structure):
    _fields_ = [("freq_hz", ctypes.c_float), ("bandwidth_hz", ctypes.c_float), ("name", ctypes.c_char * 64),
                ("udp_port", ctypes.c_int), ("mod_index", ctypes.c_float), ("schroeder_phase", ctypes.c_float)]


def free_udp_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class EngineControl(unittest.TestCase):
    RATE = 1_250_000
    CENTER = 750_000
    FREQS = (600_000, 900_000)

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="live_control_lib_")
        cls.path = flmod_stub.build(cls.dir, SOURCES, extra_flags=("-ffast-math",))
        if cls.path is None:
            raise unittest.SkipTest("no C++ compiler: libdspflmod cannot be built")
        cls.lib = ctypes.CDLL(cls.path)
        cls.lib.dsp_flmod_create.restype = ctypes.c_void_p

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, True)

    def setUp(self):
        lib = self.lib
        self.h = ctypes.c_void_p(lib.dsp_flmod_create())
        lib.dsp_flmod_configure(self.h, ctypes.c_float(10e6), ctypes.c_float(self.CENTER),
                                ctypes.c_float(self.RATE), ctypes.c_float(1.0), 0)
        self.audio_ports = (free_udp_port(), free_udp_port())
        chans = (Station * 2)(*[Station(f, 4500, n, p, 0.0001, 0.0)
                                for f, n, p in zip(self.FREQS, (b"A", b"B"), self.audio_ports)])
        self.assertEqual(lib.dsp_flmod_configure_channels(self.h, chans, 2, ctypes.c_float(25000),
                                                         ctypes.c_float(1.0)), 0)
        self.port = free_udp_port()
        lib.dsp_flmod_set_control_port.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.assertEqual(lib.dsp_flmod_set_control_port(self.h, self.port), 1)
        self.assertEqual(lib.dsp_flmod_pull_init(self.h), 0)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.n = 65536
        self.t = np.arange(self.n) / self.RATE

    def tearDown(self):
        self.lib.dsp_flmod_pull_stop(self.h)
        self.lib.dsp_flmod_destroy(self.h)
        self.sock.close()

    def command(self, text):
        self.sock.sendto(text.encode(), ("127.0.0.1", self.port))
        time.sleep(0.3)

    def amplitudes(self):
        """carrier amplitudes of both stations (after a few blocks: ramp and limiter settled)"""
        buf = (ctypes.c_float * (2 * self.n))()
        for _ in range(4):
            for p in self.audio_ports:
                self.sock.sendto(bytes([128]) * 2000, ("127.0.0.1", p))
            self.assertEqual(self.lib.dsp_flmod_pull_iq(self.h, buf, self.n), self.n)
        a = np.frombuffer(buf, dtype=np.float32)
        z = a[0::2] + 1j * a[1::2]
        return [abs(np.sum(z * np.exp(-2j * np.pi * (f - self.CENTER) * self.t))) / self.n
                for f in self.FREQS]

    def test_station_gain_and_others_unchanged(self):
        base = self.amplitudes()
        self.assertGreater(base[0], 0.1)
        self.command("600000:0.3")
        a = self.amplitudes()
        self.assertAlmostEqual(a[0] / base[0], 0.3, delta=0.01)
        self.assertAlmostEqual(a[1] / base[1], 1.0, delta=0.01)       # the other station keeps its level
        self.command("900000:0")
        a = self.amplitudes()
        self.assertLess(a[1] / base[1], 1e-3)                          # off
        self.assertAlmostEqual(a[0] / base[0], 0.3, delta=0.01)
        self.command("600000:1")
        self.command("900000:1.0\n")                                   # trailing newline is fine
        a = self.amplitudes()
        self.assertAlmostEqual(a[0] / base[0], 1.0, delta=0.01)
        self.assertAlmostEqual(a[1] / base[1], 1.0, delta=0.01)

    def test_invalid_commands_are_ignored(self):
        base = self.amplitudes()
        self.command("600000:0.5")
        half = self.amplitudes()[0] / base[0]
        for bad in ("600000:nan", "600000:inf", "600000:", "600000", ":0.1", "abc", "12345:0.1",
                    "600000:0.1x", ""):
            self.command(bad)
        a = self.amplitudes()
        self.assertAlmostEqual(a[0] / base[0], half, delta=0.01)       # unchanged by all of them

    def test_negative_is_zero_and_huge_is_limited(self):
        base = self.amplitudes()
        self.command("600000:-3")
        self.assertLess(self.amplitudes()[0] / base[0], 1e-3)
        self.command("600000:1e30")                                    # limited, no overflow / inf
        a = self.amplitudes()
        self.assertTrue(np.isfinite(a).all())
        self.assertGreater(a[0], 0.0)

    # ---- sferics -------------------------------------------------------------------------------
    def start_sferics(self):
        self.sferics_port = free_udp_port()
        self.lib.dsp_flmod_set_sferics_port.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.assertEqual(self.lib.dsp_flmod_set_sferics_port(self.h, self.sferics_port), 1)

    def pull_block(self):
        buf = (ctypes.c_float * (2 * self.n))()
        for p in self.audio_ports:
            self.sock.sendto(bytes([128]) * 2000, ("127.0.0.1", p))
        self.assertEqual(self.lib.dsp_flmod_pull_iq(self.h, buf, self.n), self.n)
        a = np.frombuffer(buf, dtype=np.float32)
        return a[0::2] + 1j * a[1::2]

    def flash(self, text):
        """send a datagram to the sferics port, pull the next block -> (|carrier|, residual power at the
        start of the block, residual power at its end, max |z|).  The residual is what is left after the
        two station carriers have been fitted away, i.e. the noise burst."""
        self.sock.sendto(text.encode(), ("127.0.0.1", self.sferics_port))
        time.sleep(0.3)
        z = self.pull_block()
        a = np.exp(2j * np.pi * np.outer(self.t, np.array(self.FREQS) - self.CENTER))
        c, *_ = np.linalg.lstsq(a, z, rcond=None)
        res = np.abs(z - a @ c) ** 2
        return abs(c[0]), res[:1000].mean(), res[-10000:].mean(), np.abs(z).max()

    def test_sferics_amplitude_and_decay(self):
        self.start_sferics()
        for _ in range(3):
            self.pull_block()                                          # settle limiter
        # AMPLITUDE 64: peak 0.5 of a carrier per component (uniform noise): mean power of the
        # first 1000 samples of a 20 ms (25000 samples) flash = 2 * 0.5^2 / 3 * ~0.7 = ~0.12 carrier^2
        carrier, start, end, _ = self.flash("64:20")
        self.assertGreater(start / carrier ** 2, 0.07)
        self.assertLess(start / carrier ** 2, 0.2)
        self.assertLess(end / start, 0.01)                             # decayed to ~1 % amplitude
        _, start2, _, _ = self.flash("64:20")                          # the next flash works again
        self.assertGreater(start2 / carrier ** 2, 0.07)
        _, quiet, _, _ = self.flash("0:20")                            # no flash: carriers only
        self.assertLess(quiet / carrier ** 2, 1e-3)

    def test_sferics_are_limited_to_full_scale(self):
        self.start_sferics()
        for _ in range(3):
            self.pull_block()
        _, start, _, zmax = self.flash("1000000:50")                   # absurdly large flash
        self.assertLessEqual(zmax, 1.0 + 1e-4)                         # never above full scale
        self.assertGreater(start, 0.1)                                 # but clearly there

    def test_sferics_invalid_datagrams_are_ignored(self):
        self.start_sferics()
        for _ in range(3):
            self.pull_block()
        for bad in ("0:10", "-5:10", "nan:10", "inf:10", "800:nan", "800:-1", "800", ":10", "x", "800:10y"):
            carrier, start, _, _ = self.flash(bad)
            self.assertLess(start / carrier ** 2, 1e-3, bad)

    def test_sferics_do_not_change_the_station_levels(self):
        self.start_sferics()
        base = self.amplitudes()
        self.flash("800:20")
        self.flash("1000000:20")
        a = self.amplitudes()                                          # flashes are over
        self.assertAlmostEqual(a[0] / base[0], 1.0, delta=0.02)
        self.assertAlmostEqual(a[1] / base[1], 1.0, delta=0.02)

    def test_sferics_off_with_port_zero(self):
        self.start_sferics()
        self.assertEqual(self.lib.dsp_flmod_set_sferics_port(self.h, 0), 0)
        for _ in range(3):
            self.pull_block()
        carrier, start, _, _ = self.flash("800:20")
        self.assertLess(start / carrier ** 2, 1e-3)

    # ---- band noise floor ------------------------------------------------------------------------
    def start_noise(self):
        self.noise_port = free_udp_port()
        self.lib.dsp_flmod_set_noise_port.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.assertEqual(self.lib.dsp_flmod_set_noise_port(self.h, self.noise_port), 1)

    def noise_command(self, text):
        self.sock.sendto(text.encode(), ("127.0.0.1", self.noise_port))
        time.sleep(0.3)

    def residual(self):
        """(|carrier|, residual samples) of one block after the two station carriers have been fitted away"""
        for _ in range(2):
            self.pull_block()
        z = self.pull_block()
        a = np.exp(2j * np.pi * np.outer(self.t, np.array(self.FREQS) - self.CENTER))
        c, *_ = np.linalg.lstsq(a, z, rcond=None)
        return abs(c[0]), z - a @ c, z

    def sigma(self):
        """noise sigma per component relative to a station carrier (carrier amplitude = 1)"""
        carrier, res, _ = self.residual()
        return np.sqrt(np.mean(np.abs(res) ** 2) / 2) / carrier

    def psd(self, res, f_bb, half=15e3):
        """mean power density of the residual around the baseband frequency f_bb (Hann window)"""
        w = np.hanning(len(res))
        sp = np.abs(np.fft.fft(res * w)) ** 2 / np.sum(w ** 2)
        fr = np.fft.fftfreq(len(res), 1 / self.RATE)
        return sp[np.abs(fr - f_bb) < half].mean()

    def test_noise_level_formula(self):
        self.start_noise()
        self.assertLess(self.sigma(), 1e-3)                            # nothing commanded: no noise
        for command, expected in (("40:9", 0.0833), ("40:18", 0.0589), ("30", 0.2635), ("40:9:0", 0.0833)):
            # white, complex baseband: sigma = sqrt(fs / (2 bw)) * 10^(-SNR/20) of a carrier of 1.0
            self.noise_command(command)
            self.assertAlmostEqual(self.sigma() / expected, 1.0, delta=0.05, msg=command)

    def test_noise_off_and_invalid_datagrams(self):
        self.start_noise()
        self.noise_command("40:9")
        ref = self.sigma()
        self.assertGreater(ref, 0.05)
        for bad in ("nan", "inf:9", "40:nan", "40:9:nan", "40:9:1:5", "abc", "", "40;9", ":9", "40:9x",
                    "offx"):
            self.noise_command(bad)
        self.assertAlmostEqual(self.sigma() / ref, 1.0, delta=0.05)    # all ignored
        for off in ("off", "OFF\n", "100", "250:9"):
            self.noise_command("40:9")
            self.assertGreater(self.sigma(), 0.05)
            self.noise_command(off)
            self.assertLess(self.sigma(), 1e-3, off)

    def test_noise_limits(self):
        self.start_noise()
        self.noise_command("-100")                                     # limited to -20 dB, never above full scale
        _, _, z = self.residual()
        self.assertLessEqual(np.abs(z).max(), 1.0 + 1e-4)
        carrier, res, _ = self.residual()
        self.assertGreater(np.std(res) / carrier, 5.0)                 # clearly much more noise than carrier

    def test_noise_does_not_change_the_station_levels(self):
        self.start_noise()
        base = self.amplitudes()
        # realistic noise (60 dB); with very strong noise the full-scale limiter clips the sum, which is intended
        self.noise_command("60:9:1")
        a = self.amplitudes()
        self.assertAlmostEqual(a[0] / base[0], 1.0, delta=0.02)
        self.assertAlmostEqual(a[1] / base[1], 1.0, delta=0.02)
        self.command("600000:0.5")                                     # works together with field strength
        a = self.amplitudes()
        self.assertAlmostEqual(a[0] / base[0], 0.5, delta=0.02)
        self.assertAlmostEqual(a[1] / base[1], 1.0, delta=0.02)

    def test_noise_tilt_p372(self):
        self.start_noise()
        # LO 750 kHz, baseband +-625 kHz: absolute RF 125 .. 1375 kHz.  Model (SNR at 1 MHz):
        # g(f) = |H(f)|^2 / |H(1 MHz)|^2, H = 1 / ((1 + jf/150k)(1 + jf/400k))
        self.noise_command("40:9:0")
        _, res, _ = self.residual()
        white_1mhz = self.psd(res, 250e3)                              # f_abs = 1000 kHz
        white_300k = self.psd(res, -450e3)                             # f_abs =  300 kHz
        self.assertAlmostEqual(white_300k / white_1mhz, 1.0, delta=0.15)
        self.noise_command("40:9:1")
        _, res, _ = self.residual()
        tilt_1mhz = self.psd(res, 250e3)
        tilt_300k = self.psd(res, -450e3)
        self.assertAlmostEqual(tilt_1mhz / white_1mhz, 1.0, delta=0.3)       # SNR is valid at 1 MHz
        # model: g(300 kHz) = 42.1 (16.2 dB); the 17 tap FIR is accurate to about 1 dB
        self.assertGreater(tilt_300k / tilt_1mhz, 42.1 / 1.4)
        self.assertLess(tilt_300k / tilt_1mhz, 42.1 * 1.4)
        self.noise_command("40:9:1.0")                                 # any value > 0.5 means tilt
        _, res, _ = self.residual()
        self.assertGreater(self.psd(res, -450e3) / self.psd(res, 250e3), 20.0)
        self.noise_command("40:9")                                     # no third field: white again
        _, res, _ = self.residual()
        self.assertAlmostEqual(self.psd(res, -450e3) / self.psd(res, 250e3), 1.0, delta=0.15)

    def test_noise_port_zero_is_off(self):
        self.start_noise()
        self.assertEqual(self.lib.dsp_flmod_set_noise_port(self.h, 0), 0)
        self.noise_command("40:9")
        self.assertLess(self.sigma(), 1e-3)

    def test_port_zero_is_off(self):
        self.assertEqual(self.lib.dsp_flmod_set_control_port(self.h, 0), 0)
        base = self.amplitudes()
        self.command("600000:0.1")
        a = self.amplitudes()
        self.assertAlmostEqual(a[0] / base[0], 1.0, delta=0.01)


class AdalmRealNoise(unittest.TestCase):
    """The noise floor in the REAL signal path: libdspadlm in audio-only mode (the engine outputs the
    real part of the composite directly on the RF frequency)."""
    RATE = 1_500_000
    FREQS = (100_000, 300_000)

    @classmethod
    def setUpClass(cls):
        import subprocess
        compiler = shutil.which("g++") or shutil.which("c++")
        if compiler is None:
            raise unittest.SkipTest("no C++ compiler")
        cls.dir = tempfile.mkdtemp(prefix="live_control_adlm_")
        src = os.path.join(SOURCES, "dev_drivers", "ADALM2000_universal")
        out = os.path.join(cls.dir, "libdspadlm.so")
        r = subprocess.run([compiler, "-std=c++17", "-O2", "-fPIC", "-shared", "-ffast-math", "-I", src,
                            "-o", out, os.path.join(src, "DspWorkerADALM.cpp"), "-lpthread", "-lm"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise unittest.SkipTest("libdspadlm cannot be built here: " + r.stderr[-300:])
        cls.lib = ctypes.CDLL(out)
        cls.lib.dsp_adlm_create.restype = ctypes.c_void_p

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, True)

    def setUp(self):
        lib = self.lib
        P = ctypes.c_void_p
        self.h = P(lib.dsp_adlm_create())
        lib.dsp_adlm_configure.argtypes = [P, ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_int,
                                           ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        self.assertEqual(lib.dsp_adlm_configure(self.h, self.RATE, 0.0, 1.0, 0, 1, None, 0), 0)
        self.audio_ports = (free_udp_port(), free_udp_port())
        chans = (Station * 2)(*[Station(f, 4500, n, p, 0.0001, 0.0)
                                for f, n, p in zip(self.FREQS, (b"A", b"B"), self.audio_ports)])
        lib.dsp_adlm_configure_audio.argtypes = [P, ctypes.c_void_p, ctypes.c_int, ctypes.c_float, ctypes.c_float]
        self.assertEqual(lib.dsp_adlm_configure_audio(self.h, chans, 2, 25000.0, 1.0), 0)
        self.noise_port = free_udp_port()
        lib.dsp_adlm_set_noise_port.argtypes = [P, ctypes.c_int]
        self.assertEqual(lib.dsp_adlm_set_noise_port(self.h, self.noise_port), 1)
        self.assertEqual(lib.dsp_adlm_start(self.h), 0)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.n = 65536
        self.t = np.arange(self.n) / self.RATE

    def tearDown(self):
        self.lib.dsp_adlm_stop(self.h)
        self.lib.dsp_adlm_destroy(self.h)
        self.sock.close()

    def pull(self):
        buf = (ctypes.c_int16 * self.n)()
        for _ in range(50):
            for p in self.audio_ports:
                self.sock.sendto(bytes([128]) * 8000, ("127.0.0.1", p))
            if self.lib.dsp_adlm_pull(self.h, buf, self.n) == self.n:
                return np.frombuffer(buf, dtype=np.int16).astype(float)
        raise RuntimeError("no data")

    def command(self, text):
        self.sock.sendto(text.encode(), ("127.0.0.1", self.noise_port))
        time.sleep(0.3)
        for _ in range(130):                                           # drain the pre-filled ring
            self.pull()

    def residual(self):
        x = self.pull()
        cols = []
        for f in self.FREQS:
            cols += [np.cos(2 * np.pi * f * self.t), np.sin(2 * np.pi * f * self.t)]
        a = np.array(cols).T
        c, *_ = np.linalg.lstsq(a, x, rcond=None)
        return np.hypot(c[0], c[1]), x - a @ c

    def psd(self, res, f, half=15e3):
        w = np.hanning(len(res))
        sp = np.abs(np.fft.rfft(res * w)) ** 2 / np.sum(w ** 2)
        fr = np.fft.rfftfreq(len(res), 1 / self.RATE)
        return sp[np.abs(fr - f) < half].mean()

    def test_real_noise_level(self):
        carrier, res = self.residual()
        self.assertLess(np.std(res) / carrier, 0.01)                   # int16 quantisation only
        # real signal on the RF frequency: sigma = A * sqrt(fs / (4 bw)) * 10^(-SNR/20)
        self.command("40:9")
        carrier, res = self.residual()
        expected = np.sqrt(self.RATE / (4 * 9000)) * 0.01
        self.assertAlmostEqual(np.std(res) / carrier / expected, 1.0, delta=0.06)
        self.command("off")
        carrier, res = self.residual()
        self.assertLess(np.std(res) / carrier, 0.01)

    def test_real_noise_tilt(self):
        self.command("40:9:0")
        _, res = self.residual()
        white_lo, white_hi = self.psd(res, 450e3), self.psd(res, 675e3)
        self.command("40:9:1")
        _, res = self.residual()
        lo, hi = self.psd(res, 450e3), self.psd(res, 675e3)
        # the SNR is valid at 1 MHz, which lies above Nyquist here: reference 0.45 * fs = 675 kHz
        self.assertAlmostEqual(hi / white_hi, 1.0, delta=0.3)
        # tilted: falls with frequency.  The real path uses two digital one-pole filters (as the Player),
        # which at fs = 1.5 MHz fall off more slowly than the analog model near Nyquist (450 kHz: ~1.5x
        # relative to 675 kHz instead of 3.6x), but clearly more at low frequencies.
        self.assertGreater(lo / hi, 1.3 * white_lo / white_hi)
        self.assertGreater(self.psd(res, 100e3) / hi, 8.0)


if __name__ == "__main__":
    unittest.main()
