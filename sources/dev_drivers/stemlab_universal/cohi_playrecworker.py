"""
stemlab_universal/cohi_playrecworker.py
COHIWizard device-driver worker for STEMlab 125-14.

Identical to stemlab_universal for IQ-only and IQ+Audio modes.
Audio-only mode replaces the NumPy AM synthesis with the C++ NCO engine
from libdspflmod.so (dev_drivers/libs) via a pull API, eliminating the
5–15 ms per-block DSP penalty that caused buzzing with 15+ carriers.

Signal chain (audio-only):
  ffmpeg → s16le PCM → UDP → libdspflmod C++ engine (ZOH + LUT NCO)
  → dsp_flmod_pull_iq() → _OverlayMixer → float32 IQ → TCP → STEMLAB
  out = g * audio_mix_level/sqrt(N) * carriers

Signal chain (IQ+Audio):
  WAV file IQ + dsp_flmod_pull_iq() AM overlay → _OverlayMixer → TCP → STEMLAB
  Scaling as in fl2k_universal, plus a trim:
  out = g * (iq + OVERLAY_TRIM * audio_mix_level/sqrt(N) * carriers)
"""

import ctypes
from core import wavchunks    # exact position of the IQ data in wav files
import csv
import math
import os
import pathlib
import platform
import socket as _socket
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlparse, urlunparse

import numpy as np
import yaml
from PyQt5.QtCore import QObject, QMutex, QThread, pyqtSignal

from dev_drivers import live_control
from dev_drivers.libcheck import lib_problem
from dev_drivers.playlist_paths import (resolve_csv_source, is_playlist, is_url,
                                        is_station_m3u, load_station_m3u,
                                        read_m3u, check_local_file, skipped_message)

# AVC level calibration relative to fl2k_stream (reference driver).
# showRFdata (playrec) computes the AVC volume from the monitor data times the
# slider gain and regulates towards AGC_targetvolume (0.9 for all drivers).
# Scaling the monitor data by +X dB makes the AVC settle X dB lower at the
# RF output; manual gain operation is not affected.
AVC_MONITOR_CAL_DB = 3.5

_AVC_MONITOR_CAL   = 10.0 ** (AVC_MONITOR_CAL_DB / 20.0)

# Audio-only: the multi-carrier sum has a higher crest factor than an IQ band.
# With AVC_MONITOR_CAL_DB alone the AVC settles 5-6 dB above the limiter ceiling,
# so that the limiter would be permanently active on all carriers.  The additional
# 8 dB correspond to the -8 dB of GAIN_SCALE in DspWorkerFLMod.cpp.
AVC_AUDIO_ONLY_CAL_DB = AVC_MONITOR_CAL_DB + 8.0
_AVC_AUDIO_ONLY_CAL   = 10.0 ** (AVC_AUDIO_ONLY_CAL_DB / 20.0)

# Audio overlay level relative to the IQ file in IQ+Audio mode, on top of
# audio_mix_level from config_wizard.yaml.  Not used in audio-only mode.
OVERLAY_TRIM_DB = -15.0
_OVERLAY_TRIM   = 10.0 ** (OVERLAY_TRIM_DB / 20.0)


class _OverlayMixer:
    """Output scaling with the level semantics of DspWorkerFL2K (fl2k_universal).

    Slider gain 1.0 means full scale for a pre-gain signal of magnitude 1.0, in
    all modes.  IQ and audio are summed before the gain, so audio_mix_level alone
    sets the IQ/audio ratio and the slider gain acts on the sum (iq=None for
    audio-only).  dsp_flmod_pull_iq
    applies its own per-block guard, which would make the ratio level dependent;
    the pull gain is therefore fixed low enough that the guard can never engage
    (raw_gain), and is divided out again here.
    """
    PEAK_MARGIN          = 1.05   # same margin as block_safe in DspWorkerFL2K
    LIM_RELEASE_DB_PER_S = 6.0
    AGC_TARGET           = 0.65

    def __init__(self, sampling_rate: float, mix_level: float, n_channels: int,
                 use_agc: bool = False):
        # Worst case: all carriers in phase at full modulation (1 + m <= 2)
        # (mix_level <= 0 is replaced by 1.0 in dsp_flmod_configure_channels)
        worst_peak     = (mix_level if mix_level > 0 else 1.0) * math.sqrt(n_channels) * 2.0
        self.raw_gain  = 1.0 / (worst_peak * self.PEAK_MARGIN * 1.01 + 1e-3)
        self.sr        = float(sampling_rate)
        self.use_agc   = use_agc
        self.ceiling   = 1e9
        self.peak_hold = 0.1
        self.agc_gain  = self.AGC_TARGET
        self.prev_gain = None
        self.ov_scale  = None
        self.mix       = None   # pre-gain sum of the last block (AVC monitor)

    def process(self, iq: np.ndarray, overlay: np.ndarray, gain: float,
                ov_scale: float = 1.0) -> np.ndarray:
        """iq (or None), overlay: interleaved float32 of equal length. Returns output block.

        ov_scale: runtime overlay level (Mixer slider), ramped over the block when
        it changes.  Needs no C++ support, since raw_gain is independent of it.
        """
        if self.ov_scale is None or ov_scale == self.ov_scale:
            mix = overlay * (ov_scale / self.raw_gain)
        else:
            ramp = np.linspace(self.ov_scale, ov_scale, len(overlay) // 2,
                               endpoint=False, dtype=np.float32)
            mix = overlay / self.raw_gain
            mix[0::2] *= ramp
            mix[1::2] *= ramp
        self.ov_scale = ov_scale
        if iq is not None:
            mix += iq
        self.mix = mix
        return self.apply_gain(mix, gain)

    def apply_gain(self, mix: np.ndarray, gain: float) -> np.ndarray:
        i = mix[0::2]
        q = mix[1::2]
        n_complex = len(i)
        peak = float(np.sqrt(np.max(i * i + q * q))) + 1e-4

        # Instant attack, slow release, so a peak does not cause a gain step
        # per block (mirrors lim_ceiling in DspWorkerFL2K).
        block_safe = 1.0 / (peak * self.PEAK_MARGIN)
        release = 10.0 ** (self.LIM_RELEASE_DB_PER_S / 20.0 * n_complex / self.sr)
        self.ceiling = min(block_safe, self.ceiling * release, 1e9)

        if self.use_agc:
            self.peak_hold = 0.95 * self.peak_hold + 0.05 * peak
            self.agc_gain  = 0.95 * self.agc_gain + 0.05 * self.AGC_TARGET / self.peak_hold
            gain = self.agc_gain
        g = min(gain, self.ceiling)

        # Linear ramp over the block instead of a step at the block boundary
        start = g if self.prev_gain is None else min(self.prev_gain, block_safe)
        self.prev_gain = g
        if start == g:
            return (g * mix).astype(np.float32)
        ramp = np.linspace(start, g, n_complex, endpoint=False, dtype=np.float32)
        out = np.empty_like(mix)
        out[0::2] = ramp * i
        out[1::2] = ramp * q
        return out


# ---------------------------------------------------------------------------
# Helpers (identical to stemlab_universal)
# ---------------------------------------------------------------------------

def _ffmpeg_url(url: str) -> str:
    try:
        p = urlparse(url)
        if p.params:
            base = urlunparse(p._replace(params=""))
            return base + "%3B" + p.params.replace(";", "%3B")
    except Exception:
        pass
    return url


def _resolve_ffmpeg_bin(raw: str) -> str:
    exe_name = "ffmpeg.exe" if platform.system() == "Windows" else "ffmpeg"
    raw = (raw or "").strip()
    if not raw:
        return "ffmpeg"
    if os.path.isdir(raw):
        candidate = os.path.join(raw, exe_name)
        if os.path.isfile(candidate):
            return candidate
        print(f"[stemlab_universal] ffmpeg_path '{raw}' has no {exe_name} – falling back to PATH.")
        return "ffmpeg"
    return raw


def _parse_freq(s: str) -> float:
    s  = s.strip()
    sl = s.lower()
    if sl.endswith("mhz"):
        return float(s[:-3].strip()) * 1e6
    if sl.endswith("khz"):
        return float(s[:-3].strip()) * 1e3
    if sl.endswith("hz"):
        return float(s[:-2].strip())
    return float(s)


def parse_audio_playlist(csv_path: str) -> list:
    _QUOTE_MAP = str.maketrans({0x201C: 0x22, 0x201D: 0x22})

    def _norm(lines):
        for line in lines:
            yield line.translate(_QUOTE_MAP)

    stations = []
    try:
        with open(csv_path, encoding="utf-8", errors="replace") as fh:
            reader = csv.reader(_norm(fh), delimiter=";", quotechar='"',
                                skipinitialspace=True)
            for lineno, parts in enumerate(reader, 1):
                if not parts or parts[0].strip().startswith("#"):
                    continue
                if len(parts) < 4:
                    print(f"[stemlab_universal] CSV line {lineno}: expected 4 columns – skipped")
                    continue
                freq_s, bw_s, name_s, url_s = (p.strip() for p in parts[:4])
                if freq_s.lower() in ("frequenz", "frequency", "freq"):
                    continue
                try:
                    freq_hz = _parse_freq(freq_s)
                    bw_hz   = _parse_freq(bw_s) if bw_s else 9000.0
                except ValueError:
                    print(f"[stemlab_universal] CSV line {lineno}: cannot parse '{freq_s}'/'{bw_s}' – skipped")
                    continue
                stations.append({"freq_hz": freq_hz, "bw_hz": bw_hz,
                                 "name": name_s, "url": resolve_csv_source(url_s, csv_path)})
    except OSError as exc:
        print(f"[stemlab_universal] Cannot read playlist '{csv_path}': {exc}")
    return stations


# ---------------------------------------------------------------------------
# Thread-safe UDP audio ring buffer (for IQ+Audio mode only)
# ---------------------------------------------------------------------------

class _AudioBuffer:
    def __init__(self, udp_port: int, capacity: int = 500_000):
        self._sock = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
        self._sock.bind(("127.0.0.1", udp_port))
        self._sock.settimeout(0.1)
        self._buf       = np.zeros(capacity, dtype=np.float32)
        self._cap       = capacity
        self._wp        = 0
        self._rp        = 0
        self._lock      = threading.Lock()
        self._stop      = False
        self._underruns = 0
        self._thread    = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    def _reader(self):
        while not self._stop:
            try:
                raw     = self._sock.recv(8192)
                samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                n       = len(samples)
                with self._lock:
                    space1 = min(n, self._cap - self._wp)
                    self._buf[self._wp : self._wp + space1] = samples[:space1]
                    if space1 < n:
                        self._buf[: n - space1] = samples[space1:]
                    self._wp = (self._wp + n) % self._cap
            except _socket.timeout:
                pass
            except Exception as exc:
                if not self._stop:
                    print(f"[stemlab_universal] AudioBuffer UDP reader error: {exc}")

    def read(self, n: int) -> np.ndarray:
        out = np.zeros(n, dtype=np.float32)
        with self._lock:
            available = (self._wp - self._rp) % self._cap
            to_read   = min(n, available)
            if to_read < n:
                self._underruns += 1
            part1 = min(to_read, self._cap - self._rp)
            out[:part1] = self._buf[self._rp : self._rp + part1]
            if part1 < to_read:
                out[part1:to_read] = self._buf[: to_read - part1]
            self._rp = (self._rp + to_read) % self._cap
        return out

    def level(self) -> int:
        with self._lock:
            return (self._wp - self._rp) % self._cap

    def close(self):
        self._stop = True
        self._thread.join(timeout=1.5)
        try:
            self._sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# libdspflmod.so loader with pull-API additions
# ---------------------------------------------------------------------------

def _setup_lib_mod(lib, libpath):
    """Wire argtypes/restype for libdspflmod.so including pull API."""
    VoidP  = ctypes.c_void_p
    Int    = ctypes.c_int
    Float  = ctypes.c_float
    CharP  = ctypes.c_char_p
    FloatP = ctypes.POINTER(ctypes.c_float)

    lib.dsp_flmod_create.restype  = VoidP
    lib.dsp_flmod_create.argtypes = []
    lib.dsp_flmod_destroy.restype  = None
    lib.dsp_flmod_destroy.argtypes = [VoidP]
    lib.dsp_flmod_configure.restype  = Int
    lib.dsp_flmod_configure.argtypes = [VoidP, Float, Float, Float, Float, Int]

    class DspFLModChannel(ctypes.Structure):
        _fields_ = [
            ("freq_hz",         ctypes.c_float),
            ("bandwidth_hz",    ctypes.c_float),
            ("name",            ctypes.c_char * 64),
            ("udp_port",        ctypes.c_int),
            ("mod_index",       ctypes.c_float),
            ("schroeder_phase", ctypes.c_float),
        ]
    lib._DspFLModChannel = DspFLModChannel

    lib.dsp_flmod_configure_channels.restype  = Int
    lib.dsp_flmod_configure_channels.argtypes = [
        VoidP, ctypes.POINTER(DspFLModChannel), Int, Float, Float,
    ]
    lib.dsp_flmod_prefill.restype  = None
    lib.dsp_flmod_prefill.argtypes = [VoidP, Int]

    lib.dsp_flmod_set_gain.restype   = None
    lib.dsp_flmod_set_gain.argtypes  = [VoidP, Float]

    # Pull-mode API
    lib.dsp_flmod_pull_init.restype  = Int
    lib.dsp_flmod_pull_init.argtypes = [VoidP]
    lib.dsp_flmod_pull_iq.restype    = Int
    lib.dsp_flmod_pull_iq.argtypes   = [VoidP, FloatP, Int]
    lib.dsp_flmod_pull_stop.restype  = None
    lib.dsp_flmod_pull_stop.argtypes = [VoidP]


def _load_lib_mod():
    """Load libdspflmod.so; own dir first, then dev_drivers/libs."""
    here     = os.path.dirname(os.path.abspath(__file__))
    libs_dir = os.path.normpath(os.path.join(here, "..", "libs"))
    _libname = "libdspflmod.dll" if platform.system() == "Windows" else "libdspflmod.so"
    candidates = [
        os.path.join(here, _libname),
        os.path.join(libs_dir, _libname),
    ]
    if platform.system() == "Windows":
        for _dlldir in (here, libs_dir):
            try:
                os.add_dll_directory(_dlldir)
            except (AttributeError, OSError, FileNotFoundError):
                pass
    for libpath in candidates:
        if os.path.isfile(libpath):
            try:
                lib = ctypes.CDLL(libpath)
                _setup_lib_mod(lib, libpath)
                print(f"[stemlab_universal] Loaded libdspflmod from {libpath}")
                return lib
            except OSError as exc:
                print(f"[stemlab_universal] Cannot load {libpath}: {exc}")
    print(f"[stemlab_universal] libdspflmod.so not found – searched: {candidates}")
    return None


# ---------------------------------------------------------------------------
# playrec_worker
# ---------------------------------------------------------------------------

class playrec_worker(QObject):
    """Worker for STEMlab 125-14 (stemlab_universal).

    IQ-only and IQ+Audio modes: identical to stemlab_universal.
    Audio-only mode: C++ NCO synthesis via libdspflmod pull API.
    """

    __slots__ = [
        "filename", "timescaler", "TEST", "pause",
        "fileHandle", "data", "gain", "formattag",
        "datablocksize", "fileclose", "configparameters",
    ]

    SigFinished         = pyqtSignal()
    SigIncrementCurTime = pyqtSignal()
    SigBufferOverflow   = pyqtSignal()
    SigError            = pyqtSignal(str)
    SigNextfile         = pyqtSignal(str)
    SigInfomessage      = pyqtSignal(str)

    def __init__(self, stemlabcontrolinst, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stopix         = False
        self._audio_mix_db  = 0.0
        self.DATABLOCKSIZE  = 1024 * 4
        self.DATASHOWSIZE   = 1024
        self.mutex          = QMutex()
        self.stemlabcontrol = stemlabcontrolinst
        self._ffmpeg_procs  = []
        self._concat_files  = []
        self._block_count   = 0

    # ---------------------------------------------------------------- accessors
    def set_filename(self, v):         self.__slots__[0]  = v
    def get_filename(self):            return self.__slots__[0]
    def set_timescaler(self, v):       self.__slots__[1]  = v
    def get_timescaler(self):          return self.__slots__[1]
    def set_TEST(self, v):             self.__slots__[2]  = v
    def get_TEST(self):                return self.__slots__[2]
    def set_pause(self, v):            self.__slots__[3]  = v
    def get_pause(self):               return self.__slots__[3]
    def set_fileHandle(self, v):       self.__slots__[4]  = v
    def get_fileHandle(self):          return self.__slots__[4]
    def set_data(self, v):             self.__slots__[5]  = v
    def get_data(self):                return self.__slots__[5]
    def set_gain(self, v):             self.__slots__[6]  = v
    def get_gain(self):                return self.__slots__[6]
    def set_audio_mix_db(self, v):     self._audio_mix_db = v
    def get_audio_mix_db(self):        return self._audio_mix_db
    def set_formattag(self, v):        self.__slots__[7]  = v
    def get_formattag(self):           return self.__slots__[7]
    def set_datablocksize(self, v):    self.__slots__[8]  = v
    def get_datablocksize(self):       return self.__slots__[8]
    def set_fileclose(self, v):        self.__slots__[9]  = v
    def get_fileclose(self):           return self.__slots__[9]
    def set_configparameters(self, v): self.__slots__[10] = v
    def get_configparameters(self):    return self.__slots__[10]

    def stop_loop(self):
        self.stopix = True

    # --------------------------------------------------------- audio streaming
    def _kill_orphaned_ffmpeg(self, base_port: int, n_channels: int) -> None:
        for i in range(n_channels):
            port    = base_port + i
            pattern = f"udp://127.0.0.1:{port}"
            try:
                subprocess.run(
                    ["pkill", "-f", pattern],
                    check=False, timeout=3
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
        if n_channels > 0:
            time.sleep(0.3)

    def _build_ffmpeg_cmd(self, sta: dict, port: int, audio_rate: int,
                          ffmpeg_bin: str, pcm_format: str = "s16le") -> tuple:
        """Return (ffmpeg_cmd, curl_cmd_or_None) for one station, or
        (None, reason) if the station cannot be played (reason for the GUI).

        pcm_format: "s16le" for Python _AudioBuffer path (2 bytes/sample),
                    "u8"    for C++ libdspflmod path (1 byte/sample, 0–255).
        """
        url       = sta["url"]
        bw_hz     = sta.get("bw_hz", 9000.0)
        lowpass_f = max(100, int(bw_hz / 2))
        pkt_size  = 256 if pcm_format == "u8" else 512

        _url_lower    = url.lower()
        _is_http      = _url_lower.startswith(("http://", "https://", "rtsp://"))
        _is_local_m3u = is_playlist(url)

        _curl_cmd = None

        _problem = check_local_file(url)
        if _problem:
            print(f"[stemlab_universal] '{sta['name']}': {_problem} – channel skipped.")
            return None, _problem

        if _is_local_m3u:
            _entries, _problem = read_m3u(url)
            if _problem:
                print(f"[stemlab_universal] '{sta['name']}': {_problem} – channel skipped.")
                return None, _problem
            _web_urls = [e for e in _entries if is_url(e)]
            _cf = tempfile.NamedTemporaryFile(
                mode="w", suffix=".txt", prefix="stemeff_concat_",
                delete=False, encoding="utf-8"
            )
            _cf.write("ffconcat version 1.0\n")
            for _ in range(200):
                for _e in _entries:
                    _cf.write(f"file {_e!r}\n")
            _cf.close()
            self._concat_files.append(_cf.name)
            # HTTP/HTTPS entries in ffconcat require an explicit protocol whitelist
            _proto_opts = (
                ["-protocol_whitelist", "file,http,https,tcp,tls,crypto"]
                if _web_urls else []
            )
            cmd = [
                ffmpeg_bin, "-re",
                "-f", "concat", "-safe", "0",
                *_proto_opts,
                "-i", _cf.name,
                "-af", f"lowpass=f={lowpass_f},volume=0.8",
                "-f", pcm_format, "-ar", str(audio_rate), "-ac", "1",
                f"udp://127.0.0.1:{port}?pkt_size={pkt_size}",
            ]
        elif _is_http and urlparse(url).params:
            _curl_cmd = ["curl", "-s", "--max-time", "0", "--", url]
            cmd = [
                ffmpeg_bin, "-i", "pipe:0",
                "-af", f"lowpass=f={lowpass_f},volume=0.8",
                "-f", pcm_format, "-ar", str(audio_rate), "-ac", "1",
                f"udp://127.0.0.1:{port}?pkt_size={pkt_size}",
            ]
        else:
            cmd = [
                ffmpeg_bin,
                # reconnect options only for web sources (ffmpeg 7 refuses them for files);
                # local files in real time (-re), otherwise ffmpeg sends them as fast as it can
                *(["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
                  if _is_http else ["-re"]),
                "-i", _ffmpeg_url(url),
                "-af", f"lowpass=f={lowpass_f},volume=0.8",
                "-f", pcm_format, "-ar", str(audio_rate), "-ac", "1",
                f"udp://127.0.0.1:{port}?pkt_size={pkt_size}",
            ]
        return cmd, _curl_cmd

    def _start_audio_streams(self, stations: list, base_port: int,
                              audio_rate: int, mod_index: float,
                              ffmpeg_bin: str) -> list:
        """Start ffmpeg + _AudioBuffer per station (IQ+Audio mode)."""
        self._kill_orphaned_ffmpeg(base_port, len(stations))
        channels = []
        skipped  = []
        N_total  = len(stations)
        for idx, sta in enumerate(stations):
            port = base_port + idx
            cmd, curl_cmd = self._build_ffmpeg_cmd(sta, port, audio_rate, ffmpeg_bin)
            if cmd is None:
                skipped.append((sta["name"], curl_cmd))
                continue
            _logfile = pathlib.Path(tempfile.gettempdir()) / f"stemeff_ffmpeg_ch{idx}.log"
            try:
                if curl_cmd is not None:
                    curl_proc = subprocess.Popen(
                        curl_cmd, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, close_fds=True,
                    )
                    proc = subprocess.Popen(
                        cmd, stdin=curl_proc.stdout,
                        stdout=subprocess.DEVNULL,
                        stderr=open(_logfile, "w"), close_fds=True,
                    )
                    curl_proc.stdout.close()
                    self._ffmpeg_procs.append(curl_proc)
                else:
                    proc = subprocess.Popen(
                        cmd, stdout=subprocess.DEVNULL,
                        stderr=open(_logfile, "w"), close_fds=True,
                    )
                print(f"[stemlab_universal] ffmpeg ch[{idx}] '{sta['name']}' "
                      f"@ {sta['freq_hz'] / 1e3:.1f} kHz -> UDP {port} (PID {proc.pid})")
                self._ffmpeg_procs.append(proc)
                schroeder_phase = math.pi * idx * (idx + 1) / max(1, N_total)
                channels.append({
                    "freq_hz":         sta["freq_hz"],
                    "bw_hz":           sta.get("bw_hz", 9000.0),
                    "name":            sta["name"],
                    "udp_port":        port,
                    "mod_index":       mod_index,
                    "schroeder_phase": schroeder_phase,
                })
            except OSError as exc:
                print(f"[stemlab_universal] Failed to start ffmpeg for '{sta['name']}': {exc}")
                skipped.append((sta["name"], f"ffmpeg could not be started ({exc})"))
        if skipped:
            self.SigInfomessage.emit(skipped_message(skipped))
        return channels

    def _start_ffmpeg_procs(self, stations: list, base_port: int,
                             audio_rate: int, ffmpeg_bin: str) -> None:
        """Start ffmpeg processes only (no _AudioBuffer); C++ owns the UDP sockets.

        Uses u8 PCM format: the C++ mix_audio_block_fast reads bytes as unsigned 8-bit
        (value 0–255, centre 128), matching how fl2k_universal feeds its C++ engine.
        """
        skipped = []
        for idx, sta in enumerate(stations):
            port = base_port + idx
            cmd, curl_cmd = self._build_ffmpeg_cmd(
                sta, port, audio_rate, ffmpeg_bin, pcm_format="u8"
            )
            if cmd is None:
                skipped.append((sta["name"], curl_cmd))
                continue
            _logfile = pathlib.Path(tempfile.gettempdir()) / f"stemeff_ffmpeg_ch{idx}.log"
            try:
                if curl_cmd is not None:
                    curl_proc = subprocess.Popen(
                        curl_cmd, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, close_fds=True,
                    )
                    proc = subprocess.Popen(
                        cmd, stdin=curl_proc.stdout,
                        stdout=subprocess.DEVNULL,
                        stderr=open(_logfile, "w"), close_fds=True,
                    )
                    curl_proc.stdout.close()
                    self._ffmpeg_procs.append(curl_proc)
                else:
                    proc = subprocess.Popen(
                        cmd, stdout=subprocess.DEVNULL,
                        stderr=open(_logfile, "w"), close_fds=True,
                    )
                print(f"[stemlab_universal] ffmpeg ch[{idx}] '{sta['name']}' "
                      f"@ {sta['freq_hz'] / 1e3:.1f} kHz -> UDP {port} (PID {proc.pid})")
                self._ffmpeg_procs.append(proc)
            except OSError as exc:
                print(f"[stemlab_universal] Failed to start ffmpeg for '{sta['name']}': {exc}")
                skipped.append((sta["name"], f"ffmpeg could not be started ({exc})"))
        if skipped:
            self.SigInfomessage.emit(skipped_message(skipped))

    def _stop_audio_streams(self):
        for proc in self._ffmpeg_procs:
            try:
                proc.terminate()
            except OSError:
                pass
        deadline = time.time() + 2.0
        for proc in self._ffmpeg_procs:
            remaining = max(0.0, deadline - time.time())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
        self._ffmpeg_procs.clear()
        for _cf in self._concat_files:
            try:
                os.unlink(_cf)
            except OSError:
                pass
        self._concat_files.clear()
        print("[stemlab_universal] Audio streams stopped.")

    # ----------------------------------------------------------- AM DSP (IQ+Audio mode only)
    def _modulate_audio_channels(self, audio_buffers, channels,
                                  n_samples: int, sample_rate: float,
                                  audio_rate: float, sample_offset: int,
                                  center_freq: float = 0.0):
        if all(buf.level() == 0 for buf in audio_buffers):
            return None, None
        audio_n   = max(1, int(round(n_samples * audio_rate / sample_rate)))
        t         = (np.arange(n_samples, dtype=np.float64) + sample_offset) / sample_rate
        overlay_i = np.zeros(n_samples, dtype=np.float32)
        overlay_q = np.zeros(n_samples, dtype=np.float32)
        xp        = np.arange(audio_n, dtype=np.float64) * (n_samples / audio_n)
        xi        = np.arange(n_samples, dtype=np.float64)
        for buf, ch in zip(audio_buffers, channels):
            audio_raw = buf.read(audio_n)
            if audio_n >= n_samples:
                audio_up = audio_raw[:n_samples].astype(np.float64)
            else:
                audio_up = np.interp(xi, xp, audio_raw)
            amp             = 1.0 + ch["mod_index"] * audio_up
            freq_offset     = ch["freq_hz"] - center_freq
            schroeder_phase = ch.get("schroeder_phase", 0.0)
            _TWO_PI         = 2.0 * np.pi
            phase_f32 = (_TWO_PI * freq_offset * t + schroeder_phase
                         ).astype(np.float64) % _TWO_PI
            phase_f32 = phase_f32.astype(np.float32)
            amp_f32   = amp.astype(np.float32)
            overlay_i += amp_f32 * np.cos(phase_f32)
            overlay_q += amp_f32 * np.sin(phase_f32)
        n_ch = max(1, len(channels))
        overlay_i /= n_ch
        overlay_q /= n_ch
        return overlay_i, overlay_q

    # --------------------------------------------------------- C++ pull synthesis
    def _init_cpp_overlay(self, config: dict, stations: list,
                           sampling_rate: float, mix_level: float,
                           base_port: int, audio_rate: int,
                           mod_index: float, ffmpeg_bin: str,
                           raw_gain: float):
        """Create and configure a C++ pull-mode synthesis engine for audio overlay.

        C++ binds UDP sockets, then ffmpeg is launched.
        Returns (lib, handle) ready for dsp_flmod_pull_iq calls,
        or (None, None) on any failure (error already emitted).
        """
        lib = _load_lib_mod()
        if lib is None:
            self.SigError.emit("stemlab_universal: " + lib_problem("libdspflmod", [os.path.dirname(os.path.abspath(__file__)), os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "libs")],
                                                                   "dev_drivers/libs"))
            return None, None

        handle = lib.dsp_flmod_create()
        if not handle:
            self.SigError.emit("[stemlab_universal] dsp_flmod_create() returned NULL")
            return None, None

        center_freq = float(config.get("ifreq", 0.0))

        r = lib.dsp_flmod_configure(
            handle,
            ctypes.c_float(sampling_rate),        # target_rate (unused in pull mode)
            ctypes.c_float(center_freq),
            ctypes.c_float(sampling_rate),        # baseband_rate = IQ output rate
            ctypes.c_float(raw_gain),             # fixed, see _OverlayMixer
            ctypes.c_int(0),                      # AGC acts on the sum in _OverlayMixer
        )
        if r < 0:
            self.SigError.emit("[stemlab_universal] dsp_flmod_configure() failed")
            lib.dsp_flmod_destroy(handle)
            return None, None

        n_ch    = len(stations)
        N_total = n_ch
        DspFLModChannel = lib._DspFLModChannel
        ch_arr = (DspFLModChannel * n_ch)()
        for i, sta in enumerate(stations):
            ch_arr[i].freq_hz         = float(sta["freq_hz"])
            ch_arr[i].bandwidth_hz    = float(sta.get("bw_hz", 9000.0))
            ch_arr[i].name            = sta["name"][:63].encode()
            ch_arr[i].udp_port        = base_port + i
            ch_arr[i].mod_index       = float(mod_index)
            ch_arr[i].schroeder_phase = float(
                math.pi * i * (i + 1) / max(1, N_total)
            )

        r = lib.dsp_flmod_configure_channels(
            handle, ch_arr, ctypes.c_int(n_ch),
            ctypes.c_float(float(audio_rate)),
            ctypes.c_float(float(mix_level)),
        )
        if r < 0:
            self.SigError.emit("[stemlab_universal] dsp_flmod_configure_channels() failed")
            lib.dsp_flmod_destroy(handle)
            return None, None

        # UDP field strength control of the stations (config: live_control_port)
        live_control.apply(lib, "dsp_flmod_set_control_port", handle, "stemlab_universal")
        # UDP sferics / lightning (config: live_sferics_port)
        live_control.apply(lib, "dsp_flmod_set_sferics_port", handle, "stemlab_universal")
        # UDP band noise floor (config: live_noise_port)
        live_control.apply(lib, "dsp_flmod_set_noise_port", handle, "stemlab_universal")

        print(f"[stemlab_universal] C++ overlay: center={center_freq/1e3:.1f} kHz, "
              f"SR={sampling_rate:.0f} Hz, ch={n_ch}")

        # C++ has bound UDP sockets — launch ffmpeg now
        self._kill_orphaned_ffmpeg(base_port, n_ch)
        self._start_ffmpeg_procs(stations, base_port, audio_rate, ffmpeg_bin)
        print("[stemlab_universal] Waiting 1 s for ffmpeg to start streaming...")
        time.sleep(1.0)

        lib.dsp_flmod_prefill(handle, ctypes.c_int(500))

        r = lib.dsp_flmod_pull_init(handle)
        if r < 0:
            self.SigError.emit("[stemlab_universal] dsp_flmod_pull_init() failed")
            lib.dsp_flmod_destroy(handle)
            self._stop_audio_streams()
            return None, None

        return lib, handle

    def _teardown_cpp_overlay(self, lib, handle) -> None:
        """Tear down C++ pull engine and stop ffmpeg."""
        if handle and lib:
            lib.dsp_flmod_pull_stop(handle)
            lib.dsp_flmod_destroy(handle)
        self._stop_audio_streams()

    def _run_eff_audio_only(self, config: dict, stations: list,
                             sampling_rate: float, mix_level: float,
                             base_port: int, audio_rate: int,
                             mod_index: float, ffmpeg_bin: str,
                             use_agc: bool) -> None:
        """Audio-only synthesis using libdspflmod pull API (C++ NCO engine).

        Replaces NumPy synthesis — handles 15+ carriers within the 1.6 ms
        block budget at 1.25 MS/s.  TCP sendall() backpressure paces the loop.
        """
        mixer = _OverlayMixer(sampling_rate, mix_level, len(stations), use_agc)
        lib, handle = self._init_cpp_overlay(
            config, stations, sampling_rate, mix_level,
            base_port, audio_rate, mod_index, ffmpeg_bin,
            mixer.raw_gain,
        )
        if lib is None:
            return

        try:
            N      = self.DATABLOCKSIZE // 2
            iq_buf = np.zeros(2 * N, dtype=np.float32)
            iq_ptr = iq_buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
            blocks_per_sec = max(1, int(sampling_rate / N))
            self._block_count = 0

            print(f"[stemlab_universal] audio-only pull loop: N={N}, "
                  f"blocks_per_sec={blocks_per_sec}")

            while not self.stopix:
                if not self.get_pause():
                    n_got = lib.dsp_flmod_pull_iq(handle, iq_ptr, ctypes.c_int(N))
                    if n_got <= 0:
                        self.SigError.emit("[stemlab_universal] dsp_flmod_pull_iq() returned error")
                        break

                    send_buf = mixer.process(None, iq_buf, self.get_gain())

                    try:
                        self.stemlabcontrol.data_sock.sendall(send_buf)
                    except Exception as exc:
                        if not self.stopix:
                            self.SigError.emit(f"[stemlab_universal] TCP send error: {exc}")
                        break

                    self._block_count += 1
                    if self._block_count >= blocks_per_sec:
                        self.SigIncrementCurTime.emit()
                        # Pre-gain signal as in the IQ modes: showRFdata applies the gain.
                        self.set_data(mixer.mix[:self.DATASHOWSIZE] * 32767.0 * _AVC_AUDIO_ONLY_CAL)
                        self._block_count = 0
                else:
                    time.sleep(0.1)
                    if self.stopix:
                        break
        finally:
            self._teardown_cpp_overlay(lib, handle)

    # ---------------------------------------------------------------- main loop
    def play_loop_filelist(self):
        self._play_loop_filelist_impl()

    def _play_loop_filelist_impl(self):
        filenames = self.get_filename()
        config    = self.get_configparameters()
        gain      = self.get_gain()
        TEST      = self.get_TEST()
        self.stopix = False
        self.set_fileclose(False)

        # ---- Read config_wizard.yaml ----------------------------------------
        _audioplaylist = ""
        _audio_rate    = 25000
        _mix_level     = 1.0
        _base_port     = 1234
        _mod_index     = 0.9
        _ffmpeg_bin    = "ffmpeg"
        _op_mode       = ""
        _use_agc       = False
        try:
            with open("config_wizard.yaml", "r") as _f:
                _cfg = yaml.safe_load(_f) or {}
            _audioplaylist = str(_cfg.get("audioplaylist",  "")).strip()
            _audio_rate    = int(_cfg.get("audio_rate_hz",  25000))
            _mix_level     = float(_cfg.get("audio_mix_level", 1.0))
            _base_port     = int(_cfg.get("audio_base_port", 1234))
            _mod_index     = float(_cfg.get("audio_mod_index", 0.9))
            _ffmpeg_bin    = _resolve_ffmpeg_bin(str(_cfg.get("ffmpeg_path", "")))
            _op_mode       = str(_cfg.get("last_modulator_type", "")).strip()
            _use_agc       = bool(_cfg.get("autoAGC_DspWorker",       False))
            if _op_mode == "band_only":
                _audioplaylist = ""
                print("[stemlab_universal] operating mode = band_only: audio overlay suppressed")
        except Exception as _e:
            print(f"[stemlab_universal] config_wizard.yaml read error: {_e}; using defaults")

        has_iq    = bool(filenames)
        if _op_mode == "audio_only" or config.get("synth_only", False):
            has_iq = False
        if is_station_m3u(_audioplaylist):
            # station list in the extended m3u format (modulator_playlist_mode: m3u);
            # #EXTPARAM_MODDEPTH replaces audio_mod_index of config_wizard.yaml
            _stations, _m3u_moddepth = load_station_m3u(_audioplaylist, _ffmpeg_bin, self._concat_files)
            if _m3u_moddepth is not None:
                _mod_index = _m3u_moddepth
        else:
            _stations = parse_audio_playlist(_audioplaylist) if _audioplaylist else []
        has_audio = bool(_stations)

        sampling_rate = config["irate"]

        print(f"[stemlab_universal] mode: has_iq={has_iq}, has_audio={has_audio}, "
              f"SR={sampling_rate} S/s, stations={len(_stations)}")

        # ---- TEST mode ------------------------------------------------------
        if TEST:
            if has_iq:
                JUNKSIZE       = self.DATABLOCKSIZE // 2
                junkspersecond = sampling_rate / JUNKSIZE
                for filename in filenames:
                    self.SigNextfile.emit(filename)
                    try:
                        with open(filename, "rb") as fh:
                            wavchunks.seek_to_data(fh, filename)
                            data  = np.empty(self.DATABLOCKSIZE, dtype=np.int16)
                            size  = fh.readinto(data)
                            count = 0
                            while size > 0 and not self.stopix:
                                time.sleep(JUNKSIZE / sampling_rate)
                                size = fh.readinto(data)
                                count += 1
                                if count >= junkspersecond:
                                    self.set_data(data[:self.DATASHOWSIZE].astype(np.float32) * _AVC_MONITOR_CAL)
                                    self.SigIncrementCurTime.emit()
                                    count = 0
                    except (OSError, wavchunks.WavChunkError) as exc:
                        self.SigError.emit(f"TEST mode file error: {exc}")
            else:
                time.sleep(5)
            self.set_fileclose(True)
            self.SigFinished.emit()
            return

        # ---- Check TCP socket -----------------------------------------------
        if not hasattr(self.stemlabcontrol, "data_sock") or \
                self.stemlabcontrol.data_sock is None:
            self.SigError.emit(
                "[stemlab_universal] No TCP data socket – call config_socket() first."
            )
            self.SigFinished.emit()
            return

        # ---- Audio-only: C++ pull engine ------------------------------------
        if not has_iq and has_audio:
            self._run_eff_audio_only(
                config, _stations, sampling_rate,
                _mix_level, _base_port, _audio_rate, _mod_index, _ffmpeg_bin,
                _use_agc,
            )
            self.set_fileclose(True)
            self.SigFinished.emit()
            return

        # ---- Start C++ overlay engine for IQ+Audio mode --------------------
        _cpp_lib    = None
        _cpp_handle = None
        _mixer      = None
        if has_audio:
            _ov_level = _mix_level * _OVERLAY_TRIM
            _mixer    = _OverlayMixer(sampling_rate, _ov_level, len(_stations), _use_agc)
            _cpp_lib, _cpp_handle = self._init_cpp_overlay(
                config, _stations, sampling_rate, _ov_level,
                _base_port, _audio_rate, _mod_index, _ffmpeg_bin,
                _mixer.raw_gain,
            )
            if _cpp_lib is None:
                self.SigFinished.emit()
                return

        _dsp_times = []

        # Pre-allocate overlay buffer for IQ+Audio C++ pull
        N        = self.DATABLOCKSIZE // 2
        _ov_buf  = np.zeros(2 * N, dtype=np.float32)
        _ov_ptr  = _ov_buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float))

        # ---- IQ-file mode (IQ-only or IQ+Audio) -----------------------------
        if has_iq:
            for ix, filename in enumerate(filenames):
                if self.stopix:
                    break
                self.SigNextfile.emit(filename)
                try:
                    fileHandle = open(filename, "rb")
                    self.set_fileHandle(fileHandle)
                    fmt = self.get_formattag()
                    self.set_datablocksize(self.DATABLOCKSIZE)
                    _data_start = wavchunks.seek_to_data(fileHandle, filename)   # exact, see wavchunks.py

                    if fmt[2] == 16:
                        data = np.empty(self.DATABLOCKSIZE, dtype=np.int16)
                    else:
                        data = np.empty(self.DATABLOCKSIZE, dtype=np.float32)

                    normfactor     = (int(2 ** int(fmt[2] - 1)) - 1) if fmt[0] == 1 else 1
                    size           = fileHandle.readinto(data)
                    self.set_data(data * _AVC_MONITOR_CAL)
                    timescaler     = self.get_timescaler()
                    junkspersecond = timescaler / (self.DATABLOCKSIZE * data.itemsize)
                    count          = 0
                    _block_file_pos = _data_start

                    _diag_done           = False
                    _block_budget_ms     = 1000.0 * (self.DATABLOCKSIZE // 2) / sampling_rate
                    _last_periodic_diag  = time.perf_counter()
                    _PERIODIC_DIAG_INTERVAL = 5.0
                    _iq_only_blocks      = 0

                    while size > 0 and not self.stopix:
                        if not self.get_pause():
                            _t_block_start = time.perf_counter()
                            n_elems   = size // data.itemsize
                            iq_float  = data[:n_elems].astype(np.float32) / normfactor
                            n_complex = n_elems // 2

                            if has_audio and _cpp_handle:
                                n_got = _cpp_lib.dsp_flmod_pull_iq(
                                    _cpp_handle, _ov_ptr, ctypes.c_int(n_complex)
                                )
                                if n_got > 0:
                                    send_data = _mixer.process(
                                        iq_float[:2 * n_complex],
                                        _ov_buf[:2 * n_complex], gain,
                                        10.0 ** (self.get_audio_mix_db() / 20.0)
                                    )
                                else:
                                    _mixer.mix = iq_float[:2 * n_complex]
                                    send_data  = _mixer.apply_gain(_mixer.mix, gain)
                                    _iq_only_blocks += 1
                            else:
                                send_data = (gain * iq_float).astype(np.float32)

                            _last_dsp_ms = (time.perf_counter() - _t_block_start) * 1000.0
                            if has_audio:
                                _dsp_times.append(_last_dsp_ms)

                            if not _diag_done:
                                _diag_done = True
                                _nbytes = len(send_data) * send_data.itemsize
                                print(f"[stemlab_universal DIAG] fmt={fmt}, normfactor={normfactor}, "
                                      f"n_elems={n_elems}, gain={gain}, has_audio={has_audio}")
                                print(f"[stemlab_universal DIAG] send_data: len={len(send_data)}, "
                                      f"dtype={send_data.dtype}, bytes={_nbytes}")
                                print(f"[stemlab_universal DIAG] SR={sampling_rate}, "
                                      f"ifreq={config.get('ifreq','?')}, "
                                      f"DSP time={_last_dsp_ms:.2f} ms, "
                                      f"budget={_block_budget_ms:.2f} ms")

                            try:
                                self.stemlabcontrol.data_sock.sendall(send_data)
                            except BlockingIOError:
                                time.sleep(0.1)
                                self.SigError.emit("Blocking TCP socket error in stemlab_universal worker")
                                self._cleanup(_cpp_lib, _cpp_handle)
                                return
                            except ConnectionResetError:
                                time.sleep(0.1)
                                self.SigError.emit("TCP connection reset in stemlab_universal worker")
                                self._cleanup(_cpp_lib, _cpp_handle)
                                return
                            except Exception as exc:
                                time.sleep(0.1)
                                self.SigError.emit(f"TCP send error: {exc}")
                                self._cleanup(_cpp_lib, _cpp_handle)
                                return

                            _block_file_pos = fileHandle.tell()
                            size = fileHandle.readinto(data)
                            count += 1
                            if count > junkspersecond:
                                self.SigIncrementCurTime.emit()
                                count = 0
                                gain  = self.get_gain()
                                if _mixer is not None and _mixer.mix is not None:
                                    # Monitor the sum like fl2k_universal, so that
                                    # the AVC also sees the overlay.
                                    self.set_data(_mixer.mix * normfactor * _AVC_MONITOR_CAL)
                                else:
                                    self.set_data(data * _AVC_MONITOR_CAL)

                            _now = time.perf_counter()
                            if _now - _last_periodic_diag >= _PERIODIC_DIAG_INTERVAL:
                                _last_periodic_diag = _now
                                if _dsp_times:
                                    _dsp_avg = sum(_dsp_times) / len(_dsp_times)
                                    _dsp_max = max(_dsp_times)
                                    print(f"[stemlab_universal PERIODIC] "
                                          f"dsp_avg={_dsp_avg:.2f}ms dsp_max={_dsp_max:.2f}ms "
                                          f"({len(_dsp_times)} blk) "
                                          f"budget={_block_budget_ms:.2f}ms")
                                    _dsp_times.clear()
                                if has_audio and _cpp_handle:
                                    print(f"[stemlab_universal PERIODIC] "
                                          f"iq_only_blk={_iq_only_blocks}")
                                    _iq_only_blocks = 0
                        else:
                            time.sleep(0.1)
                            if self.stopix:
                                break

                    self.set_fileclose(True)
                    fileHandle.close()

                except (OSError, wavchunks.WavChunkError) as exc:
                    self.SigError.emit(f"[stemlab_universal] File error: {exc}")

        else:
            self.SigError.emit(
                "[stemlab_universal] Neither IQ file nor audio playlist configured.\n"
                "Open a WAV file and/or set 'audioplaylist' in config_wizard.yaml."
            )

        self._cleanup(_cpp_lib, _cpp_handle)

    def _cleanup(self, cpp_lib=None, cpp_handle=None):
        if cpp_lib is not None:
            self._teardown_cpp_overlay(cpp_lib, cpp_handle)
        else:
            self._stop_audio_streams()
        self.set_fileHandle(None)
        self.set_fileclose(True)
        self.SigFinished.emit()

    # ---------------------------------------------------------------- rec_loop
    def rec_loop(self):
        """Recording via STEMLAB, same procedure as rec_loop of stemlab_125_14:
        float32 IQ from the data socket -> int16 into the file; once per second of data
        SigIncrementCurTime (time display, closes the startup notice) and monitor data
        (set_data); stops before 2 GB (recloopmanager then starts the next file).
        The file handle stays set: recloopmanager closes it after SigFinished."""
        self.GAINFACTOR = 1
        self.gain   = self.get_gain()
        size2G      = 2 ** 31
        self.stopix = False
        filename    = self.get_filename()
        RECSEC      = self.get_timescaler() * 2   # bytes per second of float32 IQ (2 x i16 in the file)
        TEST        = self.get_TEST()

        fileHandle = open(filename, "ab")
        self.set_fileHandle(fileHandle)
        self.set_datablocksize(self.DATABLOCKSIZE)
        data = np.empty(self.DATABLOCKSIZE, dtype=np.float32)

        if not TEST and getattr(self.stemlabcontrol, "data_sock", None) is None:
            self.SigError.emit("[stemlab_universal] No TCP socket for recording.")
            self.SigFinished.emit()
            return

        readbytes = 0
        totbytes  = 0
        locked    = False
        try:
            if TEST:
                while not self.stopix:       # dummy operation for testing without SDR
                    time.sleep(1)
                    a = np.array([1638, 7, -7], dtype=np.int16)
                    self.mutex.lock()
                    fileHandle.write(a.tobytes())
                    self.set_data(a)
                    self.mutex.unlock()
                    self.SigIncrementCurTime.emit()
            else:
                size = self.stemlabcontrol.data_sock.recv_into(data)
                self.set_data((data[0:size // 4] * 32767).astype(np.int16))
                while size > 0 and not self.stopix:
                    self.mutex.lock()
                    locked = True
                    fileHandle.write((self.gain * self.GAINFACTOR * data[0:size // 4] * 32767)
                                     .astype(np.int16).tobytes())
                    size = self.stemlabcontrol.data_sock.recv_into(data)
                    readbytes += size
                    if readbytes > RECSEC:
                        self.gain = self.get_gain()
                        self.set_data((self.gain * data[0:size // 4] * 32767).astype(np.int16))
                        self.SigIncrementCurTime.emit()
                        totbytes += int(readbytes / 2)
                        readbytes = 0
                    if totbytes > size2G - self.DATABLOCKSIZE * 4:
                        self.stopix = True
                    self.mutex.unlock()
                    locked = False
        except Exception as exc:
            if locked:
                self.mutex.unlock()
            if not self.stopix:
                self.SigError.emit(f"[stemlab_universal] Recording error: {exc}")
        self.SigFinished.emit()
