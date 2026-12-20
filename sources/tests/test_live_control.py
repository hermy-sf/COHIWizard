"""
Tests of the UDP field strength control of the live stations (AMWaveSynth protocol "FREQ_HZ:GAIN"):

  * dev_drivers/live_control.py: setting live_control_port, hand-over to the library (pure Python)
  * sferics (lightning, "AMPLITUDE:DURATION_MS") in the same engine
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

    def test_port_zero_is_off(self):
        self.assertEqual(self.lib.dsp_flmod_set_control_port(self.h, 0), 0)
        base = self.amplitudes()
        self.command("600000:0.1")
        a = self.amplitudes()
        self.assertAlmostEqual(a[0] / base[0], 1.0, delta=0.01)


if __name__ == "__main__":
    unittest.main()
