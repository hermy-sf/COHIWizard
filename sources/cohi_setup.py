#!/usr/bin/env python3
"""
cohi_setup.py  -  installer / module manager for COHIWizard

Stage 1 (bootstrap, standard library only, any Python 3.10 - 3.13):
    - asks for the installation directory (default ~/COHIWizard)
    - creates <target>/venv and installs requirements.txt of the chosen branch
    - restarts itself inside the venv (stage 2)

Stage 2 (inside the venv, PyQt5 available):
    - GUI for selecting the optional modules (tabs) and the device drivers
    - downloads only the selected parts from GitHub (no git needed); files that
      are already up to date (same git blob sha) are skipped
    - removes deselected modules (directory and a .info placeholder remain)
      and deselected drivers (directory and unused libs in dev_drivers/libs)
    - rewrites config_modules.yaml
    - installs 3rd party software after confirmation: ffmpeg, osmo-fl2k (Linux),
      libm2k (+ udev rule / ADI USB driver), Zadig (Windows, fl2k)
    - creates launchers and a desktop shortcut

Usage:
    python3 cohi_setup.py                      first installation (GUI)
    python3 cohi_setup.py --target DIR         install / modify DIR
    python3 cohi_setup.py --no-gui --modules synthesizer,annotator \
            --drivers fl2k_universal --yes     unattended
    python3 cohi_setup.py --dry-run            only show what would be done

From the COHIWizard menu (Setup) it is started in stage 2 with the running
interpreter.  In a git checkout (developer tree) nothing is downloaded or
deleted unless --allow-git-tree is given; the tool then runs as dry run.
"""
import argparse
import hashlib
import http.client
import io
import json
import os
import platform
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor

# GitHub repositories offered at the start (console of stage 1 and "GitHub repository" in the
# setup window); --repo owner/name accepts any other repository
REPOS = ["hermy-sf/COHIWizard", "radiolab81/COHIWizard"]
REPO = REPOS[0]
DEFAULT_BRANCH = "cohiwizard_v2.4"  # TODO: back to "main" after merging v2.3
PY_MIN = (3, 10)
PY_MAX = (3, 13)
STATE_FILE = ".cohi_setup_state.json"
INFO_FILE = ".info"

# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------
# Mandatory parts. Every file at the top level of sources/ is also mandatory,
# except config_modules.yaml, which is generated.
CORE_FILES = ["requirements.txt", "LICENSE", "README.md",
              "sources/dev_drivers/__init__.py",
              "sources/dev_drivers/playlist_paths.py",
              "sources/dev_drivers/libcheck.py",
              "sources/dev_drivers/live_control.py"]
# documentation/: the user manual (pdf) of the branch, whatever its file name
# m3u_lists/: example station lists (m3u) for beginners
CORE_DIRS = ["sources/core/", "sources/player/", "sources/resampler/",
             "sources/logos/", "documentation/", "m3u_lists/"]
# directories whose files the user may edit: a file changed locally since its installation
# is not overwritten by an update (own files there are never touched anyway)
USER_EDITABLE_DIRS = ["m3u_lists/"]
GENERATED_FILES = ["sources/config_modules.yaml"]
# C++ sources of the shared DSP libs are always installed (small)
LIBS_DIR = "sources/dev_drivers/libs/"
LIBS_SOURCE_EXT = (".cpp", ".h")

# Linux: osmo-fl2k is built from the Osmocom sources (as in README 4.3 of COHI-Player-Universal).
# The packages of Debian/Ubuntu are version 0.1.1 (2018), which claims USB interface 1 of the
# FL2000; Linux >= 5.5 refuses this and the VGA output stays silent (fixed upstream 2020).
OSMO_FL2K_GIT = "https://gitea.osmocom.org/sdr/osmo-fl2k"
OSMO_FL2K_BUILD_PKGS = [("cmake", "cmake"), ("git", "git"), ("make", "make"), ("gcc", "gcc"),
                        ("g++", "g++"), ("pkg-config", "pkg-config")]

# Optional tabs in tab order: (directory, module, tab name). The resampler is
# mandatory but keeps its position in the tab order.
MODULES = [
    ("spectralviewer", "view_spectra", "View Spectra"),
    ("resampler", "resample", "Resampler"),
    ("wavheader_editor", "wavheader_editor", "Wavheader Editor"),
    ("yaml_editor", "yaml_editor", "Yaml Editor"),
    ("annotator", "annotate", "Annotator"),
    ("synthesizer", "synthesizer", "Synthesizer"),
    ("station_editor", "station_editor", "Station Editor"),
]
MANDATORY_MODULES = ["resampler"]

_FL2K_WIN_DLLS = ["libosmo-fl2k.dll", "libusb-1.0.dll", "libwinpthread-1.dll"]
DRIVERS = {
    "fl2k_universal": {
        "label": "FL2K USB-VGA dongle (universal)",
        "group": "universal",
        "libs": {"linux": ["libdspfl2k.so", "libdspflmod.so"],
                 "windows": ["libdspfl2k.dll", "libdspflmod.dll"] + _FL2K_WIN_DLLS},
        "needs": ["osmo_fl2k", "zadig"],
    },
    "stemlab_universal": {
        "label": "STEMLAB 125-14 (universal)",
        "group": "universal",
        # libdspflmod also links libosmo-fl2k
        "libs": {"linux": ["libdspflmod.so"],
                 "windows": ["libdspflmod.dll"] + _FL2K_WIN_DLLS},
        "needs": ["osmo_fl2k"],
    },
    "ADALM2000_universal": {
        "label": "ADALM2000 (universal)",
        "group": "universal",
        "libs": {},
        "needs": ["libm2k"],
    },
    "fl2k_stream": {
        "label": "FL2K USB-VGA dongle (reference driver)",
        "group": "reference",
        "libs": {},
        "extra_dirs": {"windows": ["sources/dev_drivers/__osmo-fl2k-64bit-20250105/"]},
        "needs": ["osmo_fl2k_tools", "zadig"],
    },
    "stemlab_125_14": {
        "label": "STEMLAB 125-14 (reference driver)",
        "group": "reference",
        "libs": {},
        "needs": [],
    },
    "ADALM2000": {
        "label": "ADALM2000 (reference driver)",
        "group": "reference",
        "libs": {},
        "needs": ["libm2k"],
    },
    # smiSDR / parlioSDR (play only). "also_dirs": code shared by these drivers; "requires":
    # drivers that must be installed with it (the live drivers use the signal chain of
    # stemlab_universal); "build_tool": a tool built from its source on Linux; "platforms":
    # operating systems the driver is offered on (default: all), no Windows binaries yet
    "smisdr_iq": {
        "label": "smiSDR / parlioSDR, I/Q with in-band signalling",
        "group": "other",
        "libs": {},
        "needs": [],
        "also_dirs": ["sources/dev_drivers/smisdr_common/"],
        "platforms": ["linux"],
    },
    "smisdr_raw": {
        "label": "smiSDR / parlioSDR, RAW HF (host up-conversion)",
        "group": "other",
        "libs": {},
        "needs": [],
        "also_dirs": ["sources/dev_drivers/smisdr_common/"],
        "platforms": ["linux"],
        "build_tool": {"dir": "sources/dev_drivers/smisdr_common/upconverter/", "binary": "cohi_native_upconverter"},
    },
    "smisdr_iq_universal": {
        "label": "smiSDR / parlioSDR, I/Q with in-band signalling, live audio (universal)",
        "group": "universal",
        "libs": {},
        "needs": [],
        "also_dirs": ["sources/dev_drivers/smisdr_common/"],
        "platforms": ["linux"],
        "requires": ["stemlab_universal"],
    },
    "smisdr_raw_universal": {
        "label": "smiSDR / parlioSDR, RAW HF, live audio (universal)",
        "group": "universal",
        "libs": {},
        "needs": [],
        "also_dirs": ["sources/dev_drivers/smisdr_common/"],
        "platforms": ["linux"],
        "requires": ["stemlab_universal"],
        "build_tool": {"dir": "sources/dev_drivers/smisdr_common/upconverter/", "binary": "cohi_native_upconverter"},
    },
}
# preferred default selection, the first one available in the branch is used
DEFAULT_DRIVERS = ["fl2k_universal", "fl2k_stream", "fl2k"]

FL2K_VID_PID = ("1D5C", "2000")
M2K_UDEV_RULE = (
    "# ADALM2000 Active Learning Module (installed by COHIWizard setup)\n"
    'SUBSYSTEM=="usb", ATTRS{idVendor}=="0456", ATTRS{idProduct}=="b673", MODE="0666", GROUP="plugdev"\n'
    'SUBSYSTEM=="usb", ATTRS{idVendor}=="0456", ATTRS{idProduct}=="b674", MODE="0666", GROUP="plugdev"\n'
)
M2K_UDEV_PATH = "/etc/udev/rules.d/53-adi-m2k-usb.rules"
FFMPEG_WIN_URL = ("https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
                  "ffmpeg-master-latest-win64-gpl-shared.zip")
FFMPEG_WIN_DIR = "ffmpeg-master-latest-win64-gpl-shared"   # default path of COHIWizard.py
LIBM2K_FALLBACK_TAG = "v0.9.1"
ZADIG_FALLBACK_URL = "https://github.com/pbatard/libwdi/releases/download/v1.5.1/zadig-2.9.exe"
M2K_USB_DRIVER_URL = ("https://github.com/analogdevicesinc/plutosdr-m2k-drivers-win/"
                      "releases/latest/download/PlutoSDR-M2k-USB-Drivers.exe")
PY_WIN_INSTALLER = "https://www.python.org/ftp/python/3.10.11/python-3.10.11-amd64.exe"

ZADIG_HINT = (
    "Zadig installs the USB driver for the FL2K dongle:\n"
    "  1. plug in the FL2K dongle\n"
    "  2. Options -> List All Devices\n"
    "  3. select the device with USB ID 1D5C 2000 (often shown as 'FL2000' or 'Interface 0')\n"
    "  4. choose driver 'WinUSB' and press 'Install Driver' / 'Replace Driver'"
)


def driver_spec(name):
    """Manifest entry of a driver; drivers unknown to this script (e.g. in older
    branches) only get their own directory, 3rd party needs guessed from the name."""
    if name in DRIVERS:
        return DRIVERS[name]
    low = name.lower()
    needs = []
    if "fl2k" in low:
        needs = ["osmo_fl2k_tools", "zadig"]
    elif "adalm" in low:
        needs = ["libm2k"]
    return {"label": name, "group": "other", "libs": {}, "needs": needs}


def driver_order(names):
    """Known drivers in manifest order, then the others alphabetically."""
    known = [d for d in DRIVERS if d in names]
    return known + sorted(n for n in names if n not in DRIVERS)


def driver_supported(name):
    """False for drivers not offered on this operating system (manifest key "platforms")."""
    return os_key() in driver_spec(name).get("platforms", ("linux", "windows"))


def branch_catalog(tree):
    """(available optional modules, available drivers of this OS) of a branch file list."""
    modules = [d for d, mod, _ in MODULES if f"sources/{d}/{mod}.py" in tree]
    drivers = set()
    for path in tree:
        parts = path.split("/")
        if (len(parts) == 4 and parts[:2] == ["sources", "dev_drivers"]
                and parts[3] == "cohi_playrecworker.py"
                and not parts[2].startswith(("__", "."))
                and driver_supported(parts[2])):
            drivers.add(parts[2])
    return modules, driver_order(drivers)


def expand_requires(names):
    """Selected drivers plus the drivers they need to run (manifest key "requires")."""
    out = list(names)
    for d in list(out):
        for r in driver_spec(d).get("requires", []):
            if r not in out:
                out.append(r)
    return out


def default_drivers(available):
    for d in DEFAULT_DRIVERS:
        if d in available:
            return [d]
    return available[:1]


def os_key():
    return "windows" if platform.system() == "Windows" else "linux"


def is_arm():
    return platform.machine().lower() in ("aarch64", "arm64", "armv7l", "armv6l")


ELF_MACHINES = {0x03: "x86 (32 bit)", 0x3E: "x86-64", 0x28: "ARM (32 bit)", 0xB7: "ARM64"}
THIS_MACHINE = {"x86_64": 0x3E, "amd64": 0x3E, "i386": 0x03, "i686": 0x03,
                "aarch64": 0xB7, "arm64": 0xB7, "armv7l": 0x28, "armv6l": 0x28}


def lib_unusable(path):
    """reason why the shared library path cannot be used on this computer, None if it
    can (the libraries in the repository are built for x86-64)"""
    if not os.path.isfile(path):
        return "missing"
    try:
        with open(path, "rb") as fh:
            head = fh.read(20)
    except OSError as exc:
        return f"not readable ({exc})"
    if head[:4] == b"\x7fELF" and len(head) == 20:
        lib = int.from_bytes(head[18:20], "little" if head[5] == 1 else "big")
        here = THIS_MACHINE.get(platform.machine().lower())
        if here is not None and lib != here:
            return f"built for {ELF_MACHINES.get(lib, hex(lib))}, this computer is {platform.machine()}"
    res = subprocess.run([sys.executable, "-c", "import ctypes,sys; ctypes.CDLL(sys.argv[1])", path],
                         capture_output=True, text=True)
    if res.returncode != 0:
        lines = (res.stderr or "").strip().splitlines()
        return "cannot be loaded" + (f" ({lines[-1]})" if lines else "")
    return None


def osmo_fl2k_dev_present():
    """header osmo-fl2k.h and library libosmo-fl2k usable by g++ (anywhere in its search paths,
    also /usr/local from an own build of osmo-fl2k)"""
    if not shutil.which("g++"):
        return False
    res = subprocess.run(["g++", "-x", "c++", "-", "-o", os.devnull, "-losmo-fl2k"],
                         input="#include <osmo-fl2k.h>\nint main(){return 0;}\n",
                         capture_output=True, text=True)
    return res.returncode == 0


def osmo_fl2k_state():
    """'ok', 'old' or 'missing' for the libosmo-fl2k which the dynamic loader finds. 0.1.1 (the
    Debian/Ubuntu package) does not work with current kernels; all later versions also have
    fl2k_i2c_read, which 0.1.1 lacks."""
    res = subprocess.run([sys.executable, "-c",
                          "import ctypes; print(hasattr(ctypes.CDLL('libosmo-fl2k.so.0'), 'fl2k_i2c_read'))"],
                         capture_output=True, text=True)
    if res.returncode != 0:
        return "missing"
    return "ok" if res.stdout.strip() == "True" else "old"


# instruction set extensions which make -march=native builds differ between CPUs
_ISA_FLAGS = ("sse", "ssse", "avx", "fma", "bmi", "f16c", "popcnt", "abm", "lzcnt", "movbe", "aes",
              "pclmul", "sha", "adx", "xsave", "vaes", "vpclmul", "gfni", "amx")


def cpu_signature():
    """fingerprint of the instruction set of this CPU: libraries built here with -march=native
    are only valid for the same one (e.g. not after moving a Linux on a USB stick to another
    computer)"""
    try:
        with open("/proc/cpuinfo") as fh:
            for line in fh:
                if line.startswith(("flags", "Features")):
                    flags = line.split(":", 1)[1].split()
                    if line.startswith("flags"):
                        flags = [f for f in flags if f.startswith(_ISA_FLAGS)]
                    digest = hashlib.sha1(" ".join(sorted(flags)).encode()).hexdigest()[:12]
                    return f"{platform.machine()}:{digest}"
    except OSError:
        pass
    return platform.machine()


def py_tag(version_info=None):
    v = version_info or sys.version_info
    return f"cp{v[0]}{v[1]}"


# ---------------------------------------------------------------------------
# HTTP / GitHub
# ---------------------------------------------------------------------------
_UA = {"User-Agent": "COHIWizard-setup"}

# Prefer IPv4: networks which announce IPv6 addresses but do not route IPv6
# are not rare. Then every connection to a dual stack host (e.g.
# raw.githubusercontent.com) first waits for an IPv6 timeout, and downloading
# a few hundred files takes many minutes. IPv6 addresses stay in the list as
# fallback, so IPv6-only networks still work. Only enabled when the setup
# runs (main), not when COHIWizard imports this module.
_orig_getaddrinfo = socket.getaddrinfo


def _getaddrinfo_ipv4_first(*args, **kwargs):
    return sorted(_orig_getaddrinfo(*args, **kwargs), key=lambda ai: ai[0] != socket.AF_INET)


def prefer_ipv4():
    socket.getaddrinfo = _getaddrinfo_ipv4_first


# Windows fallback for TLS-inspecting proxies / virus scanners and incomplete root
# stores: Python's own certificate check fails ("unable to get local issuer
# certificate") although the browser works. Then all further downloads go through
# PowerShell (Invoke-WebRequest), i.e. with the Windows certificate store, the
# Windows proxy settings and the user's proxy credentials - like the browser.
_win_fetch = {"active": False}
_win_fetch_lock = threading.Lock()


def _is_cert_error(exc):
    reason = getattr(exc, "reason", None)
    return isinstance(exc, ssl.SSLCertVerificationError) or isinstance(reason, ssl.SSLCertVerificationError)


def _use_windows_fetch(exc):
    """True if downloads shall go (from now on) through PowerShell"""
    if _win_fetch["active"]:
        return True
    if os_key() != "windows" or not _is_cert_error(exc):
        return False
    with _win_fetch_lock:
        if not _win_fetch["active"]:
            _win_fetch["active"] = True
            print("certificate check of Python failed (proxy or virus scanner with HTTPS "
                  "inspection?); downloading via Windows (PowerShell) from now on", flush=True)
            file_log(f"switching to PowerShell downloads after: {exc}")
    return True


def windows_fetch(url, dest, headers=None, timeout=600):
    """download url to dest with PowerShell Invoke-WebRequest (Windows only)"""
    hdr = {k: v for k, v in (headers or {}).items() if k.lower() not in ("user-agent", "range")}
    script = ("$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
              "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; "
              "[Net.WebRequest]::DefaultWebProxy.Credentials=[Net.CredentialCache]::DefaultNetworkCredentials; "
              "$h=@{}; if ($env:COHI_HDR) { ($env:COHI_HDR | ConvertFrom-Json).PSObject.Properties | "
              "ForEach-Object { $h[$_.Name]=$_.Value } }; "
              "Invoke-WebRequest -UseBasicParsing -Uri $env:COHI_URL -OutFile $env:COHI_OUT "
              "-UserAgent $env:COHI_UA -Headers $h")
    env = dict(os.environ, COHI_URL=url, COHI_OUT=dest, COHI_UA=_UA["User-Agent"],
               COHI_HDR=json.dumps(hdr) if hdr else "")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-Command", script], env=env, capture_output=True, text=True,
                           timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        raise OSError(f"PowerShell download failed: {exc}")
    if r.returncode != 0 or not os.path.isfile(dest):
        msg = (r.stderr or r.stdout or "").strip().splitlines()
        msg = msg[0] if msg else f"exit code {r.returncode}"
        code = next((c for c in (403, 404, 416) if f"({c})" in (r.stderr or "")), None)
        if code:
            raise urllib.error.HTTPError(url, code, msg, None, None)
        raise OSError(f"PowerShell download failed: {msg}")


def _windows_get(url, headers, timeout):
    fd, tmp = tempfile.mkstemp(prefix="cohi_dl_")
    os.close(fd)
    try:
        windows_fetch(url, tmp, headers, timeout=max(timeout, 120))
        with open(tmp, "rb") as fh:
            return fh.read()
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def http_get(url, headers=None, timeout=60, retries=5):
    hdr = dict(_UA)
    hdr.update(headers or {})
    last = None
    for attempt in range(retries):
        wait = 2.0 * (attempt + 1)
        try:
            if _win_fetch["active"]:
                return _windows_get(url, hdr, timeout)
            req = urllib.request.Request(url, headers=hdr)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 404, 416):
                raise
            last = exc
            try:
                wait = max(wait, min(float(exc.headers.get("Retry-After", 0)), 60.0))
            except (TypeError, ValueError):
                pass
        except (OSError, http.client.HTTPException) as exc:
            # besides URLError/timeouts also ssl.SSLError, connection resets and
            # truncated responses (IncompleteRead), seen on Windows and WLAN
            last = exc
            if not _win_fetch["active"] and _use_windows_fetch(exc):
                continue        # same attempt again, now via PowerShell
        if attempt < retries - 1:
            time.sleep(wait)
    raise last


def http_download(url, dest, progress=None, timeout=120):
    """Download url to dest (streaming); progress(done, total) optional."""
    tmp = dest + ".part"
    if not _win_fetch["active"]:
        try:
            return _http_download_python(url, dest, tmp, progress, timeout)
        except OSError as exc:
            if not _use_windows_fetch(exc):
                raise
    windows_fetch(url, tmp, timeout=3600)      # no progress display
    os.replace(tmp, dest)
    return dest


def _http_download_python(url, dest, tmp, progress, timeout):
    req = urllib.request.Request(url, headers=_UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as fh:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    os.replace(tmp, dest)
    return dest


def set_repo(repo):
    """Select the GitHub repository used by api_json() / raw_url()."""
    global REPO
    REPO = repo.strip().strip("/")


def repo_choices(*extra):
    """REPOS plus the given extra entries (e.g. the installed repository), no duplicates."""
    out = list(REPOS)
    for r in extra:
        if r and r not in out:
            out.insert(0, r)
    return out


def default_branch_of(branches, preferred=None):
    for b in (preferred, DEFAULT_BRANCH, "main", "master"):
        if b and b in branches:
            return b
    return branches[0] if branches else (preferred or DEFAULT_BRANCH)


def api_json(path):
    return json.loads(http_get("https://api.github.com/repos/" + REPO + path,
                               {"Accept": "application/vnd.github+json"}))


def raw_url(commit, path):
    return f"https://raw.githubusercontent.com/{REPO}/{commit}/{urllib.parse.quote(path)}"


def list_branches():
    try:
        names = [b["name"] for b in api_json("/branches?per_page=100")]
        return [n for n in names if n != "gh-pages"]
    except Exception:
        return [DEFAULT_BRANCH]


def resolve_branch(branch):
    """Return (commit sha, {path: (blob sha, size, mode)}) of a branch."""
    commit = api_json("/branches/" + urllib.parse.quote(branch))["commit"]["sha"]
    tree = api_json(f"/git/trees/{commit}?recursive=1")
    if tree.get("truncated"):
        raise RuntimeError("GitHub returned a truncated file list")
    files = {e["path"]: (e["sha"], e.get("size", 0), e.get("mode", "100644"))
             for e in tree["tree"] if e["type"] == "blob"}
    return commit, files


def latest_release_assets(repo):
    """{asset name: download url} of the latest release, {} on failure."""
    try:
        d = json.loads(http_get(f"https://api.github.com/repos/{repo}/releases/latest",
                                {"Accept": "application/vnd.github+json"}))
        return {a["name"]: a["browser_download_url"] for a in d.get("assets", [])}
    except Exception:
        return {}


class HTTPRangeFile(io.RawIOBase):
    """Seekable read-only file over HTTP range requests, so that single members
    of a large remote zip can be read without downloading all of it."""

    def __init__(self, url):
        super().__init__()
        req = urllib.request.Request(url, headers=dict(_UA, Range="bytes=0-0"))
        with urllib.request.urlopen(req, timeout=60) as resp:
            if resp.status != 206:
                raise OSError("server does not support range requests")
            self.url = resp.geturl()           # follow the redirect only once
            self.size = int(resp.headers["Content-Range"].split("/")[-1])
        self.pos = 0

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        base = {0: 0, 1: self.pos, 2: self.size}[whence]
        self.pos = max(0, base + offset)
        return self.pos

    def read(self, n=-1):
        if self.pos >= self.size:
            return b""
        end = self.size - 1 if n is None or n < 0 else min(self.size, self.pos + n) - 1
        data = http_get(self.url, {"Range": f"bytes={self.pos}-{end}"}, timeout=120)
        self.pos += len(data)
        return data

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)


def blob_sha(path):
    with open(path, "rb") as fh:
        data = fh.read()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


# ---------------------------------------------------------------------------
# Installation state
# ---------------------------------------------------------------------------
def find_git_root(path):
    path = os.path.abspath(path)
    while True:
        if os.path.exists(os.path.join(path, ".git")):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def venv_python(venv_dir):
    if os_key() == "windows":
        return os.path.join(venv_dir, "Scripts", "python.exe")
    return os.path.join(venv_dir, "bin", "python")


class Installation:
    """Local installation in <target>: sources/, venv/, launchers."""

    def __init__(self, target, python=None):
        self.target = os.path.abspath(target)
        self.sources = os.path.join(self.target, "sources")
        self.python = python or venv_python(os.path.join(self.target, "venv"))
        self.state_path = os.path.join(self.sources, STATE_FILE)
        self.state = {}
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                self.state = json.load(fh)
        except (OSError, ValueError):
            self.state = {}
        self.git_root = find_git_root(self.target)

    def p(self, repo_path):
        return os.path.join(self.target, *repo_path.split("/"))

    def exists(self):
        return os.path.isfile(os.path.join(self.sources, "COHIWizard.py"))

    def installed_modules(self):
        return [d for d, mod, _ in MODULES
                if os.path.isfile(os.path.join(self.sources, d, mod + ".py"))]

    def installed_drivers(self):
        base = os.path.join(self.sources, "dev_drivers")
        try:
            names = [d for d in os.listdir(base) if not d.startswith(("__", "."))
                     and os.path.isfile(os.path.join(base, d, "cohi_playrecworker.py"))]
        except OSError:
            names = []
        return driver_order(names)

    def save_state(self):
        os.makedirs(self.sources, exist_ok=True)
        with open(self.state_path, "w", encoding="utf-8") as fh:
            json.dump(self.state, fh, indent=1, sort_keys=True)


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------
def _excluded(path):
    parts = path.split("/")
    return ("__pycache__" in parts or path.endswith(".pyc")
            or (len(parts) > 2 and parts[1] in ("build", "dist")))


def wanted_files(tree, modules, drivers, osk=None):
    """Select the repo paths needed for the given modules and drivers."""
    osk = osk or os_key()
    dirs = list(CORE_DIRS)
    dirs += [f"sources/{d}/" for d, _, _ in MODULES if d in modules or d in MANDATORY_MODULES]
    libs = set()
    for d in drivers:
        dirs.append(f"sources/dev_drivers/{d}/")
        libs.update(driver_spec(d)["libs"].get(osk, []))
        dirs += driver_spec(d).get("extra_dirs", {}).get(osk, [])
        dirs += driver_spec(d).get("also_dirs", [])
    out = {}
    for path, entry in tree.items():
        if _excluded(path) or path in GENERATED_FILES:
            continue
        top_source = path.startswith("sources/") and path.count("/") == 1
        in_libs = path.startswith(LIBS_DIR) and path.count("/") == 3
        name = path.rsplit("/", 1)[-1]
        if (path in CORE_FILES or top_source
                or any(path.startswith(d) for d in dirs)
                or (in_libs and (name.endswith(LIBS_SOURCE_EXT) or name.startswith("Makefile")
                                 or name in libs))):
            out[path] = entry
    return out


def managed_libs(osk=None):
    osk = osk or os_key()
    out = set()
    for d in DRIVERS.values():
        out.update(d["libs"].get(osk, []))
    return out


class Plan:
    def __init__(self):
        self.download = []        # repo paths
        self.uptodate = 0
        self.remove_module_dirs = []
        self.remove_driver_dirs = []
        self.remove_files = []    # repo paths
        self.modules = []
        self.drivers = []
        self.new_drivers = []

    def summary(self):
        lines = [f"files to download/update: {len(self.download)} (up to date: {self.uptodate})"]
        if self.remove_module_dirs:
            lines.append("modules to remove: " + ", ".join(self.remove_module_dirs))
        if self.remove_driver_dirs:
            lines.append("drivers to remove: " + ", ".join(self.remove_driver_dirs))
        if self.remove_files:
            lines.append(f"obsolete files to delete: {len(self.remove_files)}")
        return "\n".join(lines)


def make_plan(inst, tree, modules, drivers):
    plan = Plan()
    plan.modules = [d for d, _, _ in MODULES if d in modules or d in MANDATORY_MODULES]
    plan.drivers = driver_order(expand_requires(drivers))
    have_drivers = inst.installed_drivers()
    plan.new_drivers = [d for d in plan.drivers if d not in have_drivers]
    want = wanted_files(tree, plan.modules, plan.drivers)
    # libraries built here with make; built on another CPU: download the portable ones again
    built_libs = inst.state.get("built_libs", {}) if inst.state.get("built_cpu") == cpu_signature() else {}
    for path, (sha, _size, _mode) in sorted(want.items()):
        local = inst.p(path)
        if os.path.isfile(local) and blob_sha(local) == sha:
            plan.uptodate += 1
        elif (os.path.isfile(local) and any(path.startswith(d) for d in USER_EDITABLE_DIRS)
              and blob_sha(local) != inst.state.get("files", {}).get(path)):
            # edited by the user (or an own file with the same name): keep it
            plan.uptodate += 1
        elif os.path.isfile(local) and built_libs.get(path) == sha:
            # built here from the same repository version: keep it, do not download the
            # x86-64 build of the repository again
            plan.uptodate += 1
        else:
            plan.download.append(path)
    plan.remove_module_dirs = [d for d in inst.installed_modules()
                               if d not in plan.modules and d not in MANDATORY_MODULES]
    plan.remove_driver_dirs = [d for d in have_drivers if d not in plan.drivers]
    # unused native libs of the current OS
    for lib in sorted(managed_libs() - set(want_lib_names(want))):
        if os.path.isfile(inst.p(LIBS_DIR + lib)):
            plan.remove_files.append(LIBS_DIR + lib)
    # extra driver directories (e.g. the osmo-fl2k Windows binaries)
    needed_extra = {e for d in plan.drivers for e in driver_spec(d).get("extra_dirs", {}).get(os_key(), [])}
    for d in DRIVERS.values():
        for e in d.get("extra_dirs", {}).get(os_key(), []):
            if e not in needed_extra and os.path.isdir(inst.p(e)):
                plan.remove_driver_dirs.append(e)
    # files installed earlier by this tool which are no longer in the branch
    removed_dirs = ([f"sources/{d}/" for d in plan.remove_module_dirs]
                    + [f"sources/dev_drivers/{d}/" for d in plan.remove_driver_dirs])
    for path in sorted(inst.state.get("files", {})):
        if (path not in want and path not in plan.remove_files
                and not any(path.startswith(r) for r in removed_dirs)
                and os.path.isfile(inst.p(path))
                and blob_sha(inst.p(path)) == inst.state["files"][path]):
            plan.remove_files.append(path)
    return plan


def want_lib_names(want):
    return [p.rsplit("/", 1)[-1] for p in want if p.startswith(LIBS_DIR)]


# ---------------------------------------------------------------------------
# User interaction (console version; the GUI provides the same methods)
# ---------------------------------------------------------------------------
SETUP_LOG = None     # <target>/cohi_setup.log, set in main() for stage 2


def file_log(msg):
    """append to the setup log file, so that failed runs can be analysed afterwards"""
    if not SETUP_LOG:
        return
    try:
        with open(SETUP_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def wait_for_exit(pid, ui, timeout=30):
    """wait until the COHIWizard that started the setup has ended: on Windows
    its open files and loaded DLLs cannot be replaced before"""
    try:
        import psutil
        proc = psutil.Process(pid)
    except Exception:
        return
    ui.log(f"waiting for COHIWizard (pid {pid}) to close ...")
    try:
        proc.wait(timeout)
    except Exception:
        ui.log("COHIWizard is still running; files in use may fail to update")


class ConsoleUI:
    def __init__(self, assume_yes=False):
        self.assume_yes = assume_yes
        self.graphical = False

    def log(self, msg):
        print(msg, flush=True)
        file_log(msg)

    def progress(self, done, total):
        if total:
            print(f"\r  {done}/{total}", end="" if done < total else "\n", flush=True)

    def ask(self, question):
        if self.assume_yes:
            self.log(question + " -> yes (--yes)")
            return True
        if not sys.stdin or not sys.stdin.isatty():
            self.log(question + " -> no (no terminal)")
            return False
        return input(question + " [y/N] ").strip().lower() in ("y", "yes", "j", "ja")

    def info(self, msg):
        self.log(msg)


# ---------------------------------------------------------------------------
# Applying a plan
# ---------------------------------------------------------------------------
class Installer:
    def __init__(self, inst, ui, branch, dry_run=False):
        self.inst = inst
        self.ui = ui
        self.branch = branch
        self.dry_run = dry_run
        self.manual_steps = []

    # --- files ------------------------------------------------------------
    def _fetch(self, commit, path, mode):
        dest = self.inst.p(path)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        data = http_get(raw_url(commit, path), timeout=120)
        tmp = dest + ".cohi_tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        # Windows: a virus scanner checking the new file, or a COHIWizard just
        # closing, keeps files locked for a moment -> retry for a few seconds
        for attempt in range(10):
            try:
                os.replace(tmp, dest)
                break
            except PermissionError:
                if attempt == 9:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    raise RuntimeError(f"{path} is in use; close COHIWizard and run the setup again")
                time.sleep(0.5 * (attempt + 1))
        if mode == "100755" and os_key() == "linux":
            os.chmod(dest, 0o755)

    def _remove_file(self, path):
        try:
            os.remove(self.inst.p(path))
            self.inst.state.get("files", {}).pop(path, None)
        except FileNotFoundError:
            self.inst.state.get("files", {}).pop(path, None)
        except OSError as exc:
            self.ui.log(f"  cannot delete {path}: {exc} (close COHIWizard and run the setup again)")

    def _clear_module_dir(self, mod):
        """Delete the files of a module, keep its directory tree and a .info placeholder."""
        top = os.path.join(self.inst.sources, mod)
        os.makedirs(top, exist_ok=True)
        for root, dirs, files in os.walk(top, topdown=False):
            for f in files:
                if root == top and f == INFO_FILE:
                    continue
                try:
                    os.remove(os.path.join(root, f))
                except OSError as exc:
                    self.ui.log(f"  cannot delete {os.path.join(root, f)}: {exc}")
            if os.path.basename(root) == "__pycache__":
                shutil.rmtree(root, ignore_errors=True)
        with open(os.path.join(top, INFO_FILE), "w", encoding="utf-8") as fh:
            fh.write(f"Module '{mod}' is not installed.\n"
                     "Install it with the COHIWizard setup tool (menu Setup or cohi_setup.py).\n")
        prefix = f"sources/{mod}/"
        for p in [p for p in self.inst.state.get("files", {}) if p.startswith(prefix)]:
            del self.inst.state["files"][p]

    def _remove_driver_dir(self, drv):
        path = drv if drv.startswith("sources/") else f"sources/dev_drivers/{drv}/"
        shutil.rmtree(self.inst.p(path), ignore_errors=True)
        if os.path.isdir(self.inst.p(path)):
            self.ui.log(f"  could not remove {path} completely (files in use?)")
        for p in [p for p in self.inst.state.get("files", {}) if p.startswith(path)]:
            del self.inst.state["files"][p]

    def apply(self, commit, tree, plan):
        ui = self.ui
        ui.log(plan.summary())
        if self.dry_run:
            for p in plan.download:
                ui.log("  would download " + p)
            for p in plan.remove_files:
                ui.log("  would delete " + p)
            ui.log("dry run: nothing changed")
            return True
        files_state = self.inst.state.setdefault("files", {})
        if plan.download:
            ui.log(f"downloading {len(plan.download)} files from {REPO} ({self.branch}) ...")
            done = [0]
            lock = threading.Lock()

            def job(path):
                try:
                    self._fetch(commit, path, tree[path][2])
                except Exception as exc:
                    return path, exc
                with lock:
                    done[0] += 1
                    ui.progress(done[0], len(plan.download))
                return path, None

            # one failed file must not stop the others: collect the failures and
            # retry them one by one after a pause (server/network/virus scanner)
            failed = {}
            with ThreadPoolExecutor(max_workers=8) as pool:
                for path, exc in pool.map(job, plan.download):
                    if exc is None:
                        files_state[path] = tree[path][0]
                    else:
                        failed[path] = exc
            if failed:
                ui.log(f"{len(failed)} files failed, retrying them one by one ...")
                time.sleep(3)
                for path in list(failed):
                    path, exc = job(path)
                    if exc is None:
                        files_state[path] = tree[path][0]
                        del failed[path]
                    else:
                        failed[path] = exc
            if failed:
                for path, exc in sorted(failed.items()):
                    ui.log(f"  FAILED {path}: {type(exc).__name__}: {exc}")
                self.inst.save_state()
                raise RuntimeError(f"{len(failed)} of {len(plan.download)} files could not be "
                                   f"downloaded (see log), e.g. {next(iter(sorted(failed)))}.\n"
                                   "Please run the setup again; only the missing files are loaded.")
        for path in wanted_files(tree, plan.modules, plan.drivers):
            files_state.setdefault(path, tree[path][0])
        # a freshly installed module no longer needs its placeholder
        for mod in plan.modules:
            info = os.path.join(self.inst.sources, mod, INFO_FILE)
            if os.path.isfile(info):
                with open(info, encoding="utf-8", errors="replace") as fh:
                    generated = "is not installed" in fh.read()
                if generated:
                    os.remove(info)
        for mod in plan.remove_module_dirs:
            ui.log("removing module " + mod)
            self._clear_module_dir(mod)
        # keep the directory structure: placeholder for modules never installed
        for mod, _, _ in MODULES:
            top = os.path.join(self.inst.sources, mod)
            if mod not in plan.modules and not os.path.isfile(os.path.join(top, INFO_FILE)):
                self._clear_module_dir(mod)
        for drv in plan.remove_driver_dirs:
            ui.log("removing driver " + drv)
            self._remove_driver_dir(drv)
        for path in plan.remove_files:
            ui.log("deleting " + path)
            self._remove_file(path)
        self.write_config_modules(plan)
        self.fix_config_wizard(plan)
        self.inst.state.update({"repo": REPO, "branch": self.branch, "commit": commit,
                                "modules": plan.modules, "drivers": plan.drivers,
                                "updated": time.strftime("%Y-%m-%d %H:%M:%S")})
        self.inst.save_state()
        return True

    # --- configuration ----------------------------------------------------
    def write_config_modules(self, plan):
        import yaml
        path = os.path.join(self.inst.sources, "config_modules.yaml")
        try:
            with open(path, encoding="utf-8") as fh:
                cfg = yaml.safe_load(fh) or {}
        except OSError:
            cfg = {}
        cfg["modules"] = {d: mod for d, mod, _ in MODULES if d in plan.modules}
        cfg["module_names"] = {d: name for d, _, name in MODULES if d in plan.modules}
        cfg["dev_workers"] = {d: "cohi_playrecworker.py" for d in plan.drivers}
        cfg["SDR_controllers"] = {d: "SDR_control.py" for d in plan.drivers}
        with open(path, "w", encoding="utf-8") as fh:
            yaml.dump(cfg, fh, sort_keys=False)
        self.ui.log("config_modules.yaml written")

    def fix_config_wizard(self, plan):
        """Point the last used device to an installed driver."""
        import yaml
        path = os.path.join(self.inst.sources, "config_wizard.yaml")
        if not os.path.isfile(path) or not plan.drivers:
            return
        try:
            with open(path, encoding="utf-8") as fh:
                cfg = yaml.safe_load(fh) or {}
        except (OSError, yaml.YAMLError):
            return
        if cfg.get("last_device_name") in plan.drivers:
            return
        cfg["last_device_name"] = plan.drivers[0]
        cfg["last_device"] = 0
        with open(path, "w", encoding="utf-8") as fh:
            yaml.dump(cfg, fh)
        self.ui.log(f"config_wizard.yaml: last device set to {plan.drivers[0]}")

    def pip_install_requirements(self):
        req = os.path.join(self.inst.target, "requirements.txt")
        if not os.path.isfile(req) or self.dry_run:
            return True
        sha = blob_sha(req)
        if self.inst.state.get("requirements_sha") == sha:
            return True
        ok = pip_install(self.inst.python, req, self.ui.log)
        if ok:
            self.inst.state["requirements_sha"] = sha
            self.inst.save_state()
        return ok

    # --- 3rd party software -----------------------------------------------
    def run_root(self, commands, why):
        """Run shell commands as root on Linux after confirmation."""
        script = " && ".join(commands)
        if not self.ui.ask(f"{why}\n\nThe following commands need administrator rights:\n\n"
                           f"  {script}\n\nRun them now?"):
            self.manual_steps.append(script)
            return False
        if os.geteuid() == 0:
            cmd = ["sh", "-c", script]
        elif self.ui.graphical and shutil.which("pkexec") and os.environ.get("DISPLAY", os.environ.get("WAYLAND_DISPLAY")):
            cmd = ["pkexec", "sh", "-c", script]
        elif shutil.which("sudo") and sys.stdin and sys.stdin.isatty():
            cmd = ["sudo", "sh", "-c", script]
        else:
            self.ui.log("no way to obtain administrator rights, please run manually:\n  sudo sh -c '" + script + "'")
            self.manual_steps.append(script)
            return False
        self.ui.log("$ " + " ".join(cmd))
        rc = run_logged(cmd, self.ui.log)
        if rc != 0:
            self.ui.log(f"command failed (exit code {rc})")
            self.manual_steps.append(script)
        return rc == 0

    def ensure_third_party(self, plan):
        if self.dry_run:
            self.ui.log("dry run: 3rd party software is not checked")
            return
        needs = {n for d in plan.drivers for n in driver_spec(d)["needs"]}
        if os_key() == "linux":
            self._linux_packages(needs)
        else:
            self._windows_ffmpeg()
        if "libm2k" in needs:
            self.ensure_libm2k()
        if "zadig" in needs and os_key() == "windows":
            if any("zadig" in driver_spec(d)["needs"] for d in plan.new_drivers):
                if self.ui.ask("The FL2K dongle needs the WinUSB driver under Windows.\n"
                               "Download and start Zadig now?\n\n" + ZADIG_HINT):
                    launch_zadig(self.inst.sources, self.ui.log)

    def ensure_native_libs(self, plan, tree):
        """Linux: the DSP libraries of the universal drivers (dev_drivers/libs,
        ADALM2000_universal) in the repository are portable x86-64 builds (SSE2 only).
        They are built here with make MARCH=-march=native (AVX2/FMA where the CPU has it)
        when g++/make/osmo-fl2k headers are present; if the libraries cannot be loaded here
        (e.g. ARM64 of a Raspberry Pi), the missing build tools are installed first. After
        an update of a directory built here, it is built again. If an optional build fails,
        the portable libraries are kept."""
        if os_key() != "linux" or self.dry_run:
            return
        dirs = {}
        for d in plan.drivers:
            for lib in driver_spec(d)["libs"].get("linux", []):
                dirs.setdefault(LIBS_DIR, set()).add(lib)
            ddir = f"sources/dev_drivers/{d}/"
            for path in tree:
                if path.startswith(ddir) and path.count("/") == ddir.count("/") and path.endswith(".so"):
                    dirs.setdefault(ddir, set()).add(path.rsplit("/", 1)[-1])
        built = set(self.inst.state.get("built_lib_dirs", []))
        if self.inst.state.get("built_cpu") != cpu_signature():
            built = set()       # built on another CPU (make_plan downloaded the portable ones)
            self.inst.state.pop("built_libs", None)
        changed = {p.rsplit("/", 1)[0] + "/" for p in plan.download}
        for rdir, libs in sorted(dirs.items()):
            local = os.path.join(self.inst.target, rdir)
            if not os.path.isfile(os.path.join(local, "Makefile")):
                continue
            bad = {lib: lib_unusable(os.path.join(local, lib)) for lib in sorted(libs)}
            bad = {k: v for k, v in bad.items() if v}
            if not bad and rdir in built and rdir not in changed:
                self.ui.log(f"{rdir}: libraries built for this computer")
                continue
            for lib, why in bad.items():
                self.ui.log(f"{rdir}{lib}: {why}")
            if not bad and not self._build_tools_present(rdir):
                # optional build: no root query, the portable libraries run everywhere
                self.ui.log(f"{rdir}: portable libraries usable on this computer; for an optimised "
                            f"build install g++, make" + (" and osmo-fl2k from its sources" if rdir == LIBS_DIR else "")
                            + " and start the setup again")
                continue
            self.ui.log(f"{rdir}: building the libraries for this computer (make MARCH=-march=native)")
            if not self._build_tools(rdir):
                self.manual_steps.append(f"cd {local} && make MARCH=-march=native")
                continue
            backup = tempfile.mkdtemp(prefix="cohi_libs_")
            for lib in libs:
                if lib not in bad:
                    shutil.copy2(os.path.join(local, lib), backup)
            ok = run_logged(["make", "clean"], self.ui.log, cwd=local) == 0 \
                and run_logged(["make", "MARCH=-march=native"], self.ui.log, cwd=local) == 0
            still = [] if not ok else [f"{lib}: {lib_unusable(os.path.join(local, lib))}"
                                       for lib in sorted(libs) if lib_unusable(os.path.join(local, lib))]
            if ok and not still:
                self.ui.log(f"{rdir}: built for this computer")
                built.add(rdir)
                for lib in libs:
                    if rdir + lib in tree:
                        self.inst.state.setdefault("built_libs", {})[rdir + lib] = tree[rdir + lib][0]
            else:
                self.ui.log(f"{rdir}: make failed" if not ok
                            else f"{rdir}: still not usable after make: " + "; ".join(still))
                for lib in os.listdir(backup):          # back to the portable libraries
                    shutil.copy2(os.path.join(backup, lib), local)
                built.discard(rdir)
                for lib in libs:
                    self.inst.state.get("built_libs", {}).pop(rdir + lib, None)
                if bad:
                    self.manual_steps.append(f"cd {local} && make MARCH=-march=native")
                else:
                    self.ui.log(f"{rdir}: the portable libraries from the repository are used")
            shutil.rmtree(backup, ignore_errors=True)
        self.inst.state["built_lib_dirs"] = sorted(built)
        self.inst.state["built_cpu"] = cpu_signature()
        self.inst.save_state()

    def ensure_smisdr_tools(self, plan, tree):
        """Tools built from source for the drivers (manifest key "build_tool"), e.g. the
        up-conversion tool of smisdr_raw. Linux: built with make on this computer, again after
        an update of its source; Windows: no binary is shipped, the user is told how to get it."""
        specs = {}
        for d in plan.drivers:
            spec = driver_spec(d).get("build_tool")
            if spec:
                specs[spec["dir"] + spec["binary"]] = spec
        if not specs or self.dry_run:
            return
        built = self.inst.state.setdefault("built_tools", {})
        for key, spec in sorted(specs.items()):
            rdir, binary = spec["dir"], spec["binary"]
            local = os.path.join(self.inst.target, rdir)
            if os_key() != "linux":
                if not os.path.isfile(os.path.join(local, binary + ".exe")):
                    self.manual_steps.append(
                        f"{binary}.exe is not part of the installation: build it in {local} "
                        f"(MSYS2/MinGW: make EXE=.exe) or set smisdr_upconverter_path in config_wizard.yaml")
                continue
            source = rdir + binary + ".cpp"
            sha = tree.get(source, (None,))[0]
            if os.path.isfile(os.path.join(local, binary)) and sha and built.get(key) == sha:
                self.ui.log(f"{rdir}{binary}: up to date")
                continue
            if not os.path.isfile(os.path.join(local, "Makefile")):
                continue
            self.ui.log(f"{rdir}: building {binary} for this computer (make)")
            if not self._build_tools(rdir):
                self.manual_steps.append(f"cd {local} && make")
                continue
            if run_logged(["make"], self.ui.log, cwd=local) != 0 \
                    or not os.path.isfile(os.path.join(local, binary)):
                self.ui.log(f"{rdir}: make failed")
                self.manual_steps.append(f"cd {local} && make")
                continue
            if sha:
                built[key] = sha
            self.ui.log(f"{rdir}{binary}: built")
        self.inst.save_state()

    def _build_tools_present(self, rdir):
        """g++, make and for dev_drivers/libs the osmo-fl2k development files are present"""
        return bool(shutil.which("g++") and shutil.which("make")
                    and (rdir != LIBS_DIR or osmo_fl2k_dev_present()))

    def _build_tools(self, rdir):
        """g++, make and for dev_drivers/libs the osmo-fl2k development files (osmo-fl2k built
        from its sources, never the outdated libosmo-fl2k-dev package); missing ones are
        installed after confirmation. True if everything is present."""
        pkgs = [p for p, ok in (("g++", shutil.which("g++")), ("make", shutil.which("make"))) if not ok]
        if pkgs:
            if not shutil.which("apt-get"):
                self.ui.log("please install with your package manager: " + " ".join(pkgs))
                return False
            if not self.run_root(["apt-get update", "apt-get install -y " + " ".join(pkgs)],
                                 "The DSP libraries of the drivers must be built for this computer; "
                                 "this needs: " + ", ".join(pkgs)):
                return False
        if rdir == LIBS_DIR and not osmo_fl2k_dev_present():
            return self.build_osmo_fl2k("no development files") and osmo_fl2k_dev_present()
        return True

    def _linux_packages(self, needs):
        if not shutil.which("ffmpeg"):
            if not shutil.which("apt-get"):
                msg = "please install with your package manager: ffmpeg"
                self.ui.log(msg)
                self.manual_steps.append(msg)
            else:
                self.run_root(["apt-get update", "apt-get install -y ffmpeg"],
                              "Missing system packages: ffmpeg")
        else:
            self.ui.log("ffmpeg: present")
        if "osmo_fl2k" not in needs and "osmo_fl2k_tools" not in needs:
            return
        state = osmo_fl2k_state()
        if state == "ok" and ("osmo_fl2k_tools" not in needs or shutil.which("fl2k_file")):
            self.ui.log("osmo-fl2k: present")
            return
        self.build_osmo_fl2k({"missing": "not installed",
                              "old": "version 0.1.x (e.g. the Debian/Ubuntu package), the FL2K "
                                     "dongle stays silent with current Linux kernels"}
                             .get(state, "fl2k_file missing"))

    def build_osmo_fl2k(self, reason):
        """build osmo-fl2k from the Osmocom sources as normal user and install it to /usr/local
        with its udev rule (access without root). A Debian/Ubuntu package which may also be
        installed stays, the dynamic loader prefers /usr/local/lib."""
        manual = (f"build osmo-fl2k from {OSMO_FL2K_GIT}: git clone, mkdir build, cd build, "
                  f"cmake ../ -DINSTALL_UDEV_RULES=ON, make, sudo make install, sudo ldconfig")
        self.ui.log(f"osmo-fl2k: {reason}; it is built from its sources")
        pkgs = [pkg for tool, pkg in OSMO_FL2K_BUILD_PKGS if not shutil.which(tool)]
        if not os.path.isfile("/usr/include/libusb-1.0/libusb.h"):
            pkgs.append("libusb-1.0-0-dev")
        if pkgs:
            if not shutil.which("apt-get"):
                self.ui.log("please install with your package manager: " + " ".join(pkgs))
                self.manual_steps.append(manual)
                return False
            if not self.run_root(["apt-get update", "apt-get install -y " + " ".join(pkgs)],
                                 f"osmo-fl2k (driver of the FL2K dongle) must be built from its "
                                 f"sources ({reason}); this needs: " + ", ".join(pkgs)):
                self.manual_steps.append(manual)
                return False
        src = os.path.join(self.inst.target, "osmotools", "osmo-fl2k")
        build = os.path.join(src, "build")
        if os.path.isdir(os.path.join(src, ".git")):
            rc = run_logged(["git", "-C", src, "pull", "--ff-only"], self.ui.log)
        else:
            shutil.rmtree(src, ignore_errors=True)
            os.makedirs(os.path.dirname(src), exist_ok=True)
            rc = run_logged(["git", "clone", OSMO_FL2K_GIT, src], self.ui.log, heartbeat=30)
        if rc != 0:
            self.ui.log("osmo-fl2k: git failed (internet connection?)")
            self.manual_steps.append(manual)
            return False
        os.makedirs(build, exist_ok=True)
        if run_logged(["cmake", "../", "-DINSTALL_UDEV_RULES=ON"], self.ui.log, cwd=build) != 0 \
                or run_logged(["make", f"-j{os.cpu_count() or 1}"], self.ui.log, cwd=build,
                              heartbeat=30) != 0:
            self.ui.log("osmo-fl2k: build failed")
            self.manual_steps.append(f"cd {build} && cmake ../ -DINSTALL_UDEV_RULES=ON && make "
                                     f"&& sudo make install && sudo ldconfig")
            return False
        if not self.run_root([f"cd '{build}'", "make install", "ldconfig",
                              "(udevadm control -R && udevadm trigger || true)"],
                             "osmo-fl2k is built and will be installed to /usr/local now."):
            return False
        state = osmo_fl2k_state()
        self.ui.log(f"osmo-fl2k: installed ({state}), fl2k_file: {shutil.which('fl2k_file')}")
        return state == "ok"

    def _windows_ffmpeg(self):
        # COHIWizard uses its own copy in sources\FFMPEG_WIN_DIR (ffmpeg_path in
        # config_wizard.yaml). An ffmpeg found in PATH is NOT used instead: it may
        # be old or a reduced build without the options and filters the drivers
        # need, so its presence must not prevent the local installation.
        local_dir = os.path.join(self.inst.sources, FFMPEG_WIN_DIR)
        local = os.path.join(local_dir, "bin", "ffmpeg.exe")
        if os.path.isfile(local):
            self.ui.log("ffmpeg: present in " + local_dir)
            return
        other = shutil.which("ffmpeg")
        if other:
            self.ui.log(f"ffmpeg in PATH ({other}) is not used, COHIWizard installs its own copy")
        if not self.ui.ask("ffmpeg is required by resampler, synthesizer and the drivers.\n"
                           "Download ffmpeg now (about 90 MB)?"):
            self.manual_steps.append(f"install ffmpeg into {local_dir} "
                                     f"(run the setup again or get {FFMPEG_WIN_URL})")
            return
        tmp = os.path.join(tempfile.gettempdir(), "cohi_ffmpeg.zip")
        self.ui.log("downloading ffmpeg ...")
        try:
            http_download(FFMPEG_WIN_URL, tmp, self.ui.progress)
            with zipfile.ZipFile(tmp) as z:
                z.extractall(self.inst.sources, [n for n in z.namelist() if ffmpeg_member_needed(n)])
        except Exception as exc:
            # not fatal: everything else is installed, the setup can be rerun later
            self.ui.log(f"ffmpeg could not be installed: {exc}")
            self.manual_steps.append(f"install ffmpeg into {local_dir}: run the setup again "
                                     f"(start menu 'COHIWizard Setup') or unpack {FFMPEG_WIN_URL}")
            return
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        self.ui.log("ffmpeg installed in " + local_dir)

    def _venv_has(self, module):
        return subprocess.run([self.inst.python, "-c", "import " + module],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0

    def _venv_info(self):
        out = subprocess.run([self.inst.python, "-c",
                              "import sys,sysconfig;print(sys.version_info[0],sys.version_info[1]);"
                              "print(sysconfig.get_paths()['platlib'])"],
                             capture_output=True, text=True, check=True).stdout.splitlines()
        major, minor = (int(x) for x in out[0].split())
        return (major, minor), out[1]

    def ensure_libm2k(self):
        if self._venv_has("libm2k"):
            self.ui.log("libm2k: present")
            self._win_unify_libusb()     # also repairs earlier installations
        elif self.ui.ask("The ADALM2000 drivers need libm2k (Analog Devices).\nInstall libm2k now?"):
            try:
                self._install_libm2k()
            except Exception as exc:
                self.ui.log(f"libm2k installation failed: {exc}")
                self.manual_steps.append("install libm2k: https://wiki.analog.com/university/tools/m2k/libm2k/libm2k")
        else:
            self.manual_steps.append("install libm2k: https://wiki.analog.com/university/tools/m2k/libm2k/libm2k")
        # USB access
        if os_key() == "linux":
            if not os.path.isfile(M2K_UDEV_PATH) and not os.path.isfile("/lib/udev/rules.d/53-adi-m2k-usb.rules"):
                rule = M2K_UDEV_RULE.replace("'", "")
                self.run_root([f"printf '%s' '{rule}' > {M2K_UDEV_PATH}",
                               "udevadm control --reload-rules", "udevadm trigger"],
                              "USB access to the ADALM2000 without root needs a udev rule.")
        elif self.ui.ask("Windows needs the Analog Devices USB driver for the ADALM2000.\n"
                         "Download and start the driver installer now?\n"
                         "(skip this if Scopy or the driver is already installed)"):
            dest = os.path.join(self.inst.sources, "tools", "PlutoSDR-M2k-USB-Drivers.exe")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            http_download(M2K_USB_DRIVER_URL, dest, self.ui.progress)
            os.startfile(dest)

    def _install_libm2k(self):
        assets = latest_release_assets("analogdevicesinc/libm2k")
        tag = LIBM2K_FALLBACK_TAG
        for name in assets:
            if name.startswith("libm2k-") and name.endswith("-python-wheels.zip"):
                tag = "v" + name[len("libm2k-"):-len("-python-wheels.zip")]
        ver = tag.lstrip("v")
        base = f"https://github.com/analogdevicesinc/libm2k/releases/download/{tag}/"
        (major, minor), platlib = self._venv_info()
        tag_py = f"cp{major}{minor}"
        tmpdir = tempfile.mkdtemp(prefix="cohi_m2k_")
        try:
            if os_key() == "windows":
                zpath = os.path.join(tmpdir, "m2k.zip")
                self.ui.log("downloading libm2k for Windows ...")
                http_download(base + f"libm2k-{ver}-windows.zip", zpath, self.ui.progress)
                with zipfile.ZipFile(zpath) as z:
                    names = z.namelist()
                    whl = [n for n in names if n.endswith(f"-{tag_py}-{tag_py}-win_amd64.whl")]
                    if not whl:
                        raise RuntimeError(f"no libm2k wheel for Python {major}.{minor}")
                    wpath = os.path.join(tmpdir, whl[0].rsplit("/", 1)[-1])
                    with open(wpath, "wb") as fh:
                        fh.write(z.read(whl[0]))
                    self._pip_wheel(wpath)
                    # native dlls next to _libm2k.pyd (found via the dll load dir);
                    # libusb-1.0.dll is replaced by the FL2K one, see _win_unify_libusb
                    for n in names:
                        base_name = n.rsplit("/", 1)[-1]
                        if n.count("/") == 1 and base_name.endswith(".dll") and "sharp" not in base_name \
                                and not base_name.endswith("_lv.dll"):
                            with open(os.path.join(platlib, base_name), "wb") as fh:
                                fh.write(z.read(n))
                    self._win_unify_libusb(platlib)
            elif is_arm():
                arch = "arm64" if platform.machine().lower() in ("aarch64", "arm64") else "armhf"
                zpath = os.path.join(tmpdir, "m2k.zip")
                self.ui.log(f"downloading libm2k for Debian {arch} ...")
                http_download(base + f"libm2k-{ver}-debian-13-{arch}.zip", zpath, self.ui.progress)
                with zipfile.ZipFile(zpath) as z:
                    debs = [n for n in z.namelist() if n.endswith(".deb")
                            and (n.rsplit("/", 1)[-1].startswith("libm2k_")
                                 or n.rsplit("/", 1)[-1].startswith("python3-libm2k_"))]
                    z.extractall(tmpdir, debs)
                paths = " ".join(os.path.join(tmpdir, d) for d in debs)
                if self.run_root([f"apt-get install -y {paths}"], "libm2k is installed as system package."):
                    enable_system_site_packages(os.path.dirname(os.path.dirname(self.inst.python)), self.ui.log)
            else:
                member = f"libm2k-{ver}-python-wheels/libm2k-{ver}-{tag_py}-{tag_py}-manylinux_2_28_x86_64.whl"
                wpath = os.path.join(tmpdir, member.rsplit("/", 1)[-1])
                self.ui.log("downloading libm2k wheel ...")
                url = base + f"libm2k-{ver}-python-wheels.zip"
                try:
                    zsrc = zipfile.ZipFile(io.BufferedReader(HTTPRangeFile(url), 4 << 20))
                except OSError:
                    zfile = os.path.join(tmpdir, "wheels.zip")
                    http_download(url, zfile, self.ui.progress)
                    zsrc = zipfile.ZipFile(zfile)
                with zsrc:
                    if member not in zsrc.namelist():
                        raise RuntimeError(f"no libm2k wheel for Python {major}.{minor}")
                    with open(wpath, "wb") as fh:
                        fh.write(zsrc.read(member))
                self._pip_wheel(wpath)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        if self._venv_has("libm2k"):
            self.ui.log("libm2k installed")
        else:
            raise RuntimeError("libm2k cannot be imported after installation")

    def _win_unify_libusb(self, platlib=None):
        """Windows: only one libusb-1.0.dll can live in a process (DLLs are bound
        by name). libm2k ships libusb 1.0.24, osmo-fl2k needs its own 1.0.28;
        whichever is loaded first is used by both, and libosmo-fl2k crashes
        (access violation in fl2k_open) with the old one. So the copy in the
        venv is replaced by the FL2K one (libusb keeps its ABI within 1.0.x)."""
        if os_key() != "windows" or self.dry_run:
            return
        try:
            platlib = platlib or self._venv_info()[1]
        except (OSError, subprocess.CalledProcessError):
            return
        dest = os.path.join(platlib, "libusb-1.0.dll")
        if not os.path.isfile(dest):
            return
        path = LIBS_DIR + "libusb-1.0.dll"
        local = self.inst.p(path)
        try:
            if os.path.isfile(local):
                with open(local, "rb") as fh:
                    data = fh.read()
            else:
                data = http_get(raw_url(self.branch, path), timeout=120)
            with open(dest, "rb") as fh:
                if fh.read() == data:
                    return
            with open(dest, "wb") as fh:
                fh.write(data)
            self.ui.log("libusb-1.0.dll in the venv replaced by the FL2K version")
        except Exception as exc:
            self.ui.log(f"cannot replace libusb-1.0.dll in the venv ({exc}); "
                        "FL2K drivers may crash while libm2k is loaded")

    def _pip_wheel(self, wpath):
        rc = run_logged([self.inst.python, "-m", "pip", "install", "--no-deps", wpath], self.ui.log)
        if rc != 0:
            raise RuntimeError("pip install of the libm2k wheel failed")

    # --- launchers --------------------------------------------------------
    def create_launchers(self, shortcut=True):
        if self.dry_run:
            return
        t = self.inst.target
        py = self.inst.python
        if os_key() == "windows":
            pyw = py[:-len("python.exe")] + "pythonw.exe" if py.endswith("python.exe") else py
            bat = os.path.join(t, "COHIWizard.bat")
            with open(bat, "w") as fh:
                fh.write(f'@echo off\r\ncd /d "{self.inst.sources}"\r\nstart "" "{pyw}" COHIWizard.py\r\n')
            # same with a console window that stays open, to read error messages
            con_bat = os.path.join(t, "COHIWizard_console.bat")
            with open(con_bat, "w") as fh:
                fh.write(f'@echo off\r\ncd /d "{self.inst.sources}"\r\n"{py}" COHIWizard.py\r\n'
                         'echo.\r\necho COHIWizard has ended. Press a key to close this window.\r\n'
                         'pause >nul\r\n')
            setup_bat = os.path.join(t, "COHIWizard_setup.bat")
            with open(setup_bat, "w") as fh:
                fh.write(f'@echo off\r\ncd /d "{self.inst.sources}"\r\n"{py}" cohi_setup.py --stage2 '
                         f'--target "{t}" --python "{py}"\r\n')
            self.ui.log("launcher: " + bat)
            if shortcut:
                lnk = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
                       "[Environment]::GetFolderPath('Desktop')+'\\COHIWizard.lnk');"
                       f"$s.TargetPath='{pyw}';$s.Arguments='COHIWizard.py';"
                       f"$s.WorkingDirectory='{self.inst.sources}';"
                       f"$s.IconLocation='{os.path.join(self.inst.sources, 'COHIWizard_ico4.ico')}';$s.Save()")
                subprocess.run(["powershell", "-NoProfile", "-Command", lnk])
        else:
            sh = os.path.join(t, "COHIWizard.sh")
            with open(sh, "w") as fh:
                fh.write(f'#!/bin/sh\ncd "{self.inst.sources}" && exec "{py}" COHIWizard.py "$@"\n')
            os.chmod(sh, 0o755)
            sh2 = os.path.join(t, "COHIWizard_setup.sh")
            with open(sh2, "w") as fh:
                fh.write(f'#!/bin/sh\ncd "{self.inst.sources}" && exec "{py}" cohi_setup.py --stage2 '
                         f'--target "{t}" --python "{py}" "$@"\n')
            os.chmod(sh2, 0o755)
            self.ui.log("launcher: " + sh)
            if shortcut:
                appdir = os.path.expanduser("~/.local/share/applications")
                os.makedirs(appdir, exist_ok=True)
                icon = os.path.join(self.inst.sources, "logos", "SplasScreen_s.png")
                entry = ("[Desktop Entry]\nType=Application\nName=COHIWizard\n"
                         f"Exec=\"{sh}\"\nPath={self.inst.sources}\nIcon={icon}\n"
                         "Terminal=false\nCategories=AudioVideo;HamRadio;\n")
                with open(os.path.join(appdir, "cohiwizard.desktop"), "w") as fh:
                    fh.write(entry)
                self.ui.log("menu entry: " + os.path.join(appdir, "cohiwizard.desktop"))
                self._desktop_icon_linux(entry)

    def _desktop_icon_linux(self, entry):
        """Copy of the menu entry on the desktop. The desktop folder is localised
        (Desktop, Schreibtisch, ...), so ask xdg-user-dir. Desktops start a
        .desktop file only if it is executable and marked as trusted: GNOME/Nautilus
        via metadata::trusted, Xfce >= 4.18 (MX Linux) via metadata::xfce-exe-checksum."""
        desk = ""
        try:
            desk = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True,
                                  text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
        home = os.path.expanduser("~")
        if not desk or os.path.normpath(desk) == os.path.normpath(home):
            desk = os.path.join(home, "Desktop")
        if not os.path.isdir(desk):
            self.ui.log(f"no desktop folder {desk}, desktop icon skipped")
            return
        path = os.path.join(desk, "cohiwizard.desktop")
        try:
            with open(path, "w") as fh:
                fh.write(entry)
            os.chmod(path, 0o755)
        except OSError as e:
            self.ui.log(f"desktop icon not created: {e}")
            return
        with open(path, "rb") as fh:
            checksum = hashlib.sha256(fh.read()).hexdigest()
        for key, value in (("metadata::trusted", "true"),
                           ("metadata::xfce-exe-checksum", checksum)):
            try:
                subprocess.run(["gio", "set", path, key, value], capture_output=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass
        self.ui.log("desktop icon: " + path)


def ffmpeg_member_needed(name):
    """Members of the ffmpeg zip that are installed: bin/ (ffmpeg.exe, ffprobe.exe
    and the shared DLLs) and the license; not ffplay.exe (23 MB), doc/, include/, lib/."""
    parts = name.split("/")
    if len(parts) < 2 or not parts[-1]:
        return False
    if len(parts) == 2:
        return parts[1].upper().startswith("LICENSE")
    return parts[1] == "bin" and parts[-1].lower() != "ffplay.exe"


def enable_system_site_packages(venv_dir, log):
    cfg = os.path.join(venv_dir, "pyvenv.cfg")
    try:
        with open(cfg) as fh:
            lines = fh.read().splitlines()
        lines = [l for l in lines if not l.startswith("include-system-site-packages")]
        lines.append("include-system-site-packages = true")
        with open(cfg, "w") as fh:
            fh.write("\n".join(lines) + "\n")
        log("venv now also uses the system site-packages")
    except OSError as exc:
        log(f"cannot change {cfg}: {exc}")


def run_logged(cmd, log, cwd=None, heartbeat=None):
    """Run cmd and log its output; with heartbeat=N seconds a 'still working'
    line is logged whenever the command has been silent for N seconds."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            cwd=cwd, text=True, errors="replace")
    if not heartbeat:
        for line in proc.stdout:
            log("  " + line.rstrip())
        return proc.wait()
    start = time.monotonic()
    last = [start]
    done = threading.Event()

    def ticker():
        while not done.wait(5):
            now = time.monotonic()
            if now - last[0] >= heartbeat:
                last[0] = now
                mins = int(now - start) // 60
                log(f"  ... still working ({mins} min elapsed), please wait ...")

    t = threading.Thread(target=ticker, daemon=True)
    t.start()
    try:
        for line in proc.stdout:
            last[0] = time.monotonic()
            log("  " + line.rstrip())
        return proc.wait()
    finally:
        done.set()


PIP_PATIENCE = (
    "\n"
    "************************************************************************\n"
    "  Installing the Python packages (PyQt5, numpy, scipy, matplotlib, ...).\n"
    "  This is the longest step of the installation: depending on the\n"
    "  internet connection and the virus scanner it can take 10 - 30 minutes.\n"
    "  Especially PyQt5 may run for several minutes without any new output.\n"
    "  Please be patient and do NOT close this window.\n"
    "************************************************************************\n")


# pip >= 24.2 verifies certificates with the operating system's store on Python >= 3.10
# (truststore), like the browser: needed behind TLS-inspecting proxies / virus scanners.
# The pip of Python 3.10.11 is older and cannot update itself there, so the wheel is
# downloaded with http_get (PowerShell fallback) and installed from the local file.
PIP_TRUSTSTORE_MIN = (24, 2)
PIP_WHEEL_VERSION = "24.3.1"


def ensure_modern_pip(python, log):
    """Windows: make sure that the venv has a pip with system certificate store"""
    try:
        out = subprocess.run([python, "-m", "pip", "--version"], capture_output=True, text=True,
                             timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        ver = tuple(int(x) for x in out.split()[1].split(".")[:2])
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        ver = (0, 0)
    if ver >= PIP_TRUSTSTORE_MIN:
        return True
    log(f"updating pip {'.'.join(map(str, ver))} -> {PIP_WHEEL_VERSION} (certificate check with the Windows store)")
    try:
        meta = json.loads(http_get(f"https://pypi.org/pypi/pip/{PIP_WHEEL_VERSION}/json"))
        whl = next(u for u in meta["urls"] if u["filename"].endswith(".whl"))
        path = os.path.join(tempfile.gettempdir(), whl["filename"])
        with open(path, "wb") as fh:
            fh.write(http_get(whl["url"], timeout=300))
        if hashlib.sha256(open(path, "rb").read()).hexdigest() != whl["digests"]["sha256"]:
            raise OSError("checksum of the pip wheel does not match")
    except Exception as exc:
        log(f"could not download pip {PIP_WHEEL_VERSION} ({exc}); continuing with the installed pip")
        return False
    rc = run_logged([python, "-m", "pip", "install", "--no-index", "--disable-pip-version-check", path], log)
    if rc != 0:
        log("pip update failed; continuing with the installed pip")
    return rc == 0


def pip_install(python, requirements, log):
    """pip install -r requirements; on ARM PyQt5 comes from the system packages."""
    if os_key() == "windows":
        ensure_modern_pip(python, log)
    req = requirements
    if is_arm():
        with open(requirements) as fh:
            lines = [l for l in fh if not l.lower().startswith(("pyqt5", "pyqtwebengine", "pyinstaller"))]
        req = os.path.join(tempfile.gettempdir(), "cohi_requirements_arm.txt")
        with open(req, "w") as fh:
            fh.writelines(lines)
    log(PIP_PATIENCE)
    rc = run_logged([python, "-m", "pip", "install", "-r", req], log, heartbeat=60)
    if rc != 0:
        log("pip install failed")
    return rc == 0


# ---------------------------------------------------------------------------
# Windows FL2K driver check (also used by the player)
# ---------------------------------------------------------------------------
def windows_fl2k_driver_state():
    """'absent' (no dongle plugged in), 'ok' (WinUSB/libusb driver) or 'missing'."""
    if os_key() != "windows":
        return "ok"
    vid, pid = FL2K_VID_PID
    ps = ("Get-CimInstance Win32_PnPEntity | Where-Object { $_.DeviceID -like "
          f"'USB\\VID_{vid}&PID_{pid}*' }} | ForEach-Object {{ $_.Service }}")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                             text=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "ok"            # cannot tell, do not bother the user
    services = [s.strip().lower() for s in out.splitlines() if s.strip()]
    if not services and not out.strip():
        # a device without driver has no Service, check presence separately
        ps2 = ("(Get-CimInstance Win32_PnPEntity | Where-Object { $_.DeviceID -like "
               f"'USB\\VID_{vid}&PID_{pid}*' }}).Count")
        try:
            cnt = subprocess.run(["powershell", "-NoProfile", "-Command", ps2], capture_output=True,
                                 text=True, timeout=20,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return "ok"
        return "missing" if cnt not in ("", "0") else "absent"
    if any(s in ("winusb", "libusb0", "libusbk") for s in services):
        return "ok"
    return "missing"


def launch_zadig(sources_dir, log=print):
    """Download Zadig into sources/tools (once) and start it (asks for admin rights)."""
    dest = os.path.join(sources_dir, "tools", "zadig.exe")
    if not os.path.isfile(dest):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        assets = latest_release_assets("pbatard/libwdi")
        url = next((u for n, u in assets.items() if n.startswith("zadig") and n.endswith(".exe")),
                   ZADIG_FALLBACK_URL)
        log("downloading " + url)
        http_download(url, dest)
    log(ZADIG_HINT)
    os.startfile(dest)


# ---------------------------------------------------------------------------
# Stage 1: bootstrap
# ---------------------------------------------------------------------------
def default_target():
    if os_key() == "windows":
        return os.path.join(os.path.expanduser("~"), "COHIWizard")
    return os.path.expanduser("~/COHIWizard")


def create_venv(venv_dir, ui):
    """python -m venv; on Debian/Ubuntu install the missing venv package after confirmation."""
    cmd = [sys.executable, "-m", "venv", venv_dir]
    if is_arm():
        cmd.insert(3, "--system-site-packages")
    for attempt in range(2):
        ui.log("creating virtual environment " + venv_dir)
        if subprocess.run(cmd).returncode == 0 and os.path.isfile(venv_python(venv_dir)):
            return True
        shutil.rmtree(venv_dir, ignore_errors=True)
        if attempt == 1 or os_key() != "linux" or not install_venv_package(ui):
            break
    ui.log("creating the venv failed.")
    if os_key() == "linux":
        ui.log(f"On Debian/Ubuntu install it with:  sudo apt install python3.{sys.version_info[1]}-venv "
               "(or python3-venv) and run the setup again.")
    return False


def install_venv_package(ui):
    """apt-get install python3.X-venv (fallback python3-venv) with sudo; True if it ran."""
    if not shutil.which("apt-get"):
        return False
    pkg = f"python3.{sys.version_info[1]}-venv"
    if not ui.ask(f"The Python package '{pkg}' (venv support) is missing.\n"
                  f"Install it now with apt (needs administrator rights)?"):
        return False
    script = f"apt-get update && (apt-get install -y {pkg} || apt-get install -y python3-venv)"
    if os.geteuid() == 0:
        cmd = ["sh", "-c", script]
    elif shutil.which("sudo") and sys.stdin and sys.stdin.isatty():
        cmd = ["sudo", "sh", "-c", script]
    elif shutil.which("pkexec") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        cmd = ["pkexec", "sh", "-c", script]
    else:
        ui.log("no way to obtain administrator rights")
        return False
    ui.log("$ " + " ".join(cmd))
    return subprocess.run(cmd).returncode == 0


def bootstrap(args):
    ui = ConsoleUI(args.yes)
    if not (PY_MIN <= sys.version_info[:2] <= PY_MAX):
        ui.log(f"COHIWizard needs Python {PY_MIN[0]}.{PY_MIN[1]} - {PY_MAX[0]}.{PY_MAX[1]}, "
               f"this is {platform.python_version()}.")
        if os_key() == "windows":
            ui.log("Run cohi_setup.bat, it installs Python 3.10 if necessary, or get it from " + PY_WIN_INSTALLER)
        return 1
    target = args.target
    if not target:
        target = default_target()
        if not args.yes and sys.stdin and sys.stdin.isatty():
            ans = input(f"Installation directory [{target}]: ").strip()
            target = os.path.abspath(os.path.expanduser(ans)) if ans else target
    target = os.path.abspath(target)
    os.makedirs(target, exist_ok=True)
    inst = Installation(target)
    interactive = not args.yes and sys.stdin and sys.stdin.isatty()
    repos = repo_choices(args.repo, inst.state.get("repo"))
    repo = args.repo or inst.state.get("repo") or REPOS[0]
    if not args.repo and interactive:
        print("GitHub repository:")
        for i, r in enumerate(repos, 1):
            print(f"  {i}) {r}" + ("   [default]" if r == repo else ""))
        ans = input(f"Choose 1-{len(repos)} or type owner/name [{repo}]: ").strip()
        if ans.isdigit() and 1 <= int(ans) <= len(repos):
            repo = repos[int(ans) - 1]
        elif "/" in ans:
            repo = ans
    set_repo(repo)
    args.repo = REPO
    branch = args.branch or inst.state.get("branch") or DEFAULT_BRANCH
    try:
        names = [b["name"] for b in api_json("/branches?per_page=100") if b["name"] != "gh-pages"]
    except Exception:
        names = []
    if names and branch not in names:
        # the branch (installer default or installed one) does not exist in this repository
        fallback = default_branch_of(names)
        if interactive:
            print(f"Branch '{branch}' does not exist in {REPO}. Available branches:")
            for i, b in enumerate(names, 1):
                print(f"  {i}) {b}" + ("   [default]" if b == fallback else ""))
            ans = input(f"Choose 1-{len(names)} [{fallback}]: ").strip()
            branch = names[int(ans) - 1] if ans.isdigit() and 1 <= int(ans) <= len(names) else fallback
        elif args.branch:
            ui.log(f"warning: branch {branch} not found in {REPO}")
        else:
            ui.log(f"branch {branch} not found in {REPO}, using {fallback}")
            branch = fallback
    ui.log(f"COHIWizard setup: target {target}, repository {REPO}, branch {branch}")

    venv_dir = os.path.join(target, "venv")
    py = venv_python(venv_dir)
    if not os.path.isfile(py):
        if not create_venv(venv_dir, ui):
            return 1
        if is_arm():
            ui.log("ARM: PyQt5 is taken from the system, install it with: "
                   "sudo apt install python3-pyqt5 python3-pyqt5.qtwebengine")
    req = os.path.join(target, "requirements.txt")
    try:
        commit = api_json("/branches/" + urllib.parse.quote(branch))["commit"]["sha"]
        with open(req, "wb") as fh:
            fh.write(http_get(raw_url(commit, "requirements.txt")))
    except Exception as exc:
        ui.log(f"cannot download requirements.txt from GitHub ({exc}); check the internet connection")
        return 1
    if not pip_install(py, req, ui.log):
        return 1
    inst.state["requirements_sha"] = blob_sha(req)
    inst.save_state()
    cmd = [py, os.path.abspath(__file__), "--stage2", "--target", target, "--repo", REPO,
           "--branch", branch, "--python", py] + passthrough_args(args)
    ui.log("starting stage 2 ...")
    if not args.no_gui:
        ui.log("The 'COHIWizard setup' window opens now (it may appear behind this window).\n"
               "Please continue there: choose modules and drivers and click 'Install / apply changes'.")
    return subprocess.call(cmd)


def passthrough_args(args):
    out = []
    for flag in ("no_gui", "yes", "dry_run", "allow_git_tree", "no_shortcut"):
        if getattr(args, flag):
            out.append("--" + flag.replace("_", "-"))
    if args.modules is not None:
        out += ["--modules", args.modules]
    if args.drivers is not None:
        out += ["--drivers", args.drivers]
    return out


# ---------------------------------------------------------------------------
# Stage 2: headless
# ---------------------------------------------------------------------------
def parse_list(text, valid, what):
    items = [x.strip() for x in (text or "").split(",") if x.strip()]
    bad = [x for x in items if x not in valid]
    if bad:
        raise SystemExit(f"unknown {what}: {', '.join(bad)}; valid: {', '.join(valid)}")
    return items


def run_headless(args):
    ui = ConsoleUI(args.yes)
    inst = Installation(args.target, args.python)
    dry = args.dry_run or (inst.git_root is not None and not args.allow_git_tree)
    if dry and not args.dry_run:
        ui.log(f"{inst.git_root} is a git checkout: dry run (use --allow-git-tree to override)")
    branch = args.branch or inst.state.get("branch") or DEFAULT_BRANCH
    ui.log(f"reading file list of branch {branch} ...")
    commit, tree = resolve_branch(branch)
    av_modules, av_drivers = branch_catalog(tree)
    have_drivers = [d for d in inst.installed_drivers() if driver_supported(d)]
    # installed drivers which the branch does not have can be kept
    valid_drivers = driver_order(set(av_drivers) | set(have_drivers))
    modules = (parse_list(args.modules, av_modules, "modules of branch " + branch)
               if args.modules is not None else inst.installed_modules() or av_modules)
    drivers = (parse_list(args.drivers, valid_drivers, "drivers of branch " + branch)
               if args.drivers is not None else have_drivers or default_drivers(av_drivers))
    if not drivers:
        ui.log("at least one driver must be selected")
        return 1
    ok = run_install(inst, ui, branch, modules, drivers, dry, not args.no_shortcut, (commit, tree))
    return 0 if ok else 1


def run_install(inst, ui, branch, modules, drivers, dry_run, shortcut=True, resolved=None):
    if resolved is None:
        ui.log(f"reading file list of branch {branch} ...")
        resolved = resolve_branch(branch)
    commit, tree = resolved
    plan = make_plan(inst, tree, modules, drivers)
    installer = Installer(inst, ui, branch, dry_run)
    installer.apply(commit, tree, plan)
    # branches without the setup tool (e.g. older ones): keep a copy for the launchers
    own = os.path.join(inst.sources, "cohi_setup.py")
    if not dry_run and not os.path.isfile(own) and os.path.isdir(inst.sources):
        shutil.copy2(os.path.abspath(__file__), own)
        ui.log("cohi_setup.py copied to " + inst.sources)
    if not installer.pip_install_requirements():
        installer.manual_steps.append(f'"{inst.python}" -m pip install -r requirements.txt')
    installer.ensure_third_party(plan)
    installer.ensure_native_libs(plan, tree)
    installer.ensure_smisdr_tools(plan, tree)
    installer.create_launchers(shortcut)
    if installer.manual_steps:
        ui.info("Please complete these steps manually:\n\n" + "\n".join("- " + s for s in installer.manual_steps))
    ui.log("done.")
    return True


# ---------------------------------------------------------------------------
# Stage 2: GUI
# ---------------------------------------------------------------------------
def run_gui(args):
    from PyQt5 import QtCore, QtWidgets
    from PyQt5.QtCore import Qt

    class Bridge(QtCore.QObject):
        sig_log = QtCore.pyqtSignal(str)
        sig_progress = QtCore.pyqtSignal(int, int)
        sig_ask = QtCore.pyqtSignal(str)
        sig_info = QtCore.pyqtSignal(str)

    class GuiUI:
        """Thread-safe UI for the installer running in a worker thread."""
        graphical = True

        def __init__(self, bridge):
            self.bridge = bridge
            self.answer = False

        def log(self, msg):
            self.bridge.sig_log.emit(str(msg))
            file_log(msg)

        def progress(self, done, total):
            self.bridge.sig_progress.emit(int(done), int(total))

        def ask(self, question):
            self.bridge.sig_ask.emit(question)     # BlockingQueuedConnection
            return self.answer

        def info(self, msg):
            self.bridge.sig_info.emit(msg)

    class Worker(QtCore.QThread):
        sig_done = QtCore.pyqtSignal(bool, str)

        def __init__(self, job):
            super().__init__()
            self.job = job

        def run(self):
            try:
                self.job()
                self.sig_done.emit(True, "")
            except Exception as exc:
                self.sig_done.emit(False, f"{type(exc).__name__}: {exc}")

    class SetupDialog(QtWidgets.QDialog):
        def __init__(self):
            super().__init__()
            self.inst = Installation(args.target, args.python)
            self.forced_dry = self.inst.git_root is not None and not args.allow_git_tree
            self.setWindowTitle("COHIWizard setup")
            self.resize(760, 720)
            lay = QtWidgets.QVBoxLayout(self)

            top = QtWidgets.QFormLayout()
            top.addRow("Installation:", QtWidgets.QLabel(self.inst.target))
            self.cb_repo = QtWidgets.QComboBox()
            self.cb_repo.setEditable(True)      # any other owner/name can be typed
            self.cb_repo.addItems(repo_choices(self.inst.state.get("repo"), REPO))
            self.cb_repo.setCurrentText(REPO)
            top.addRow("GitHub repository:", self.cb_repo)
            self.cb_branch = QtWidgets.QComboBox()
            branches = list_branches()
            current = args.branch or self.inst.state.get("branch") or DEFAULT_BRANCH
            if current not in branches:
                branches.insert(0, current)
            self.cb_branch.addItems(branches)
            self.cb_branch.setCurrentText(current)
            top.addRow("GitHub branch:", self.cb_branch)
            if self.inst.state.get("commit"):
                top.addRow("Installed:", QtWidgets.QLabel(
                    f"{self.inst.state.get('repo', REPO)} / {self.inst.state.get('branch')} "
                    f"@ {self.inst.state['commit'][:10]} "
                    f"({self.inst.state.get('updated', '')})"))
            lay.addLayout(top)

            if self.forced_dry:
                warn = QtWidgets.QLabel(f"<b>{self.inst.git_root}</b> is a git checkout (developer tree). "
                                        "The setup only shows what it would do (dry run).")
                warn.setWordWrap(True)
                warn.setStyleSheet("color: #b05000")
                lay.addWidget(warn)

            have_mod = self.inst.installed_modules()
            have_drv = self.inst.installed_drivers()
            fresh = not self.inst.exists()

            grp = QtWidgets.QGroupBox("Modules (tabs)")
            g = QtWidgets.QGridLayout(grp)
            for i, name in enumerate(["Core", "Player"]):
                cb = QtWidgets.QCheckBox(name + " (required)")
                cb.setChecked(True)
                cb.setEnabled(False)
                g.addWidget(cb, 0, i)
            self.cb_mod = {}
            col = 2
            row = 0
            for d, _, label in MODULES:
                cb = QtWidgets.QCheckBox(label + (" (required)" if d in MANDATORY_MODULES else ""))
                cb.setChecked(fresh or d in have_mod or d in MANDATORY_MODULES)
                cb.setEnabled(d not in MANDATORY_MODULES)
                self.cb_mod[d] = cb
                g.addWidget(cb, row, col)
                col += 1
                if col > 2:
                    col = 0
                    row += 1
            lay.addWidget(grp)

            # filled by load_branch() from the file list of the selected branch
            self.drv_group = QtWidgets.QGroupBox("Device drivers (at least one)")
            self.drv_grid = QtWidgets.QGridLayout(self.drv_group)
            self.cb_drv = {}
            self.mod_user = {d: cb.isChecked() for d, cb in self.cb_mod.items()}
            self.resolved = None
            lay.addWidget(self.drv_group)

            self.cb_shortcut = QtWidgets.QCheckBox("Create launcher and desktop/menu shortcut")
            self.cb_shortcut.setChecked(not args.no_shortcut)
            self.cb_dry = QtWidgets.QCheckBox("Dry run (only show what would be done)")
            self.cb_dry.setChecked(args.dry_run or self.forced_dry)
            self.cb_dry.setEnabled(not self.forced_dry)
            lay.addWidget(self.cb_shortcut)
            lay.addWidget(self.cb_dry)

            self.log = QtWidgets.QPlainTextEdit()
            self.log.setReadOnly(True)
            self.log.setMaximumBlockCount(20000)
            lay.addWidget(self.log, 1)
            self.bar = QtWidgets.QProgressBar()
            self.bar.setValue(0)
            lay.addWidget(self.bar)

            btns = QtWidgets.QHBoxLayout()
            self.bt_apply = QtWidgets.QPushButton("Install / apply changes")
            self.bt_apply.clicked.connect(self.start)
            self.bt_start = QtWidgets.QPushButton("Start COHIWizard")
            self.bt_start.clicked.connect(self.start_wizard)
            self.bt_start.setEnabled(self.inst.exists() and not self.forced_dry)
            self.bt_close = QtWidgets.QPushButton("Close")
            self.bt_close.clicked.connect(self.close)
            btns.addWidget(self.bt_apply)
            btns.addStretch(1)
            btns.addWidget(self.bt_start)
            btns.addWidget(self.bt_close)
            lay.addLayout(btns)

            self.bridge = Bridge()
            self.gui_ui = GuiUI(self.bridge)
            self.bridge.sig_log.connect(self.append_log)
            self.bridge.sig_progress.connect(self.set_progress)
            self.bridge.sig_ask.connect(self.on_ask, Qt.BlockingQueuedConnection)
            self.bridge.sig_info.connect(self.on_info)
            self.worker = None
            self.load_branch(self.cb_branch.currentText())
            self.cb_branch.currentTextChanged.connect(self.load_branch)
            self.cb_repo.activated.connect(lambda _i: self.change_repo())
            self.cb_repo.lineEdit().editingFinished.connect(self.change_repo)

        def change_repo(self):
            """another repository: read its branch list, select the default branch"""
            repo = self.cb_repo.currentText().strip().strip("/")
            if not repo or repo == REPO or "/" not in repo or self.worker is not None:
                self.cb_repo.setCurrentText(REPO)
                return
            old = REPO
            set_repo(repo)
            QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                names = [b["name"] for b in api_json("/branches?per_page=100")
                         if b["name"] != "gh-pages"]
            except Exception as exc:
                set_repo(old)
                self.cb_repo.setCurrentText(old)
                self.append_log(f"cannot read repository {repo}: {exc}")
                return
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            self.append_log(f"repository {repo}: {len(names)} branches")
            self.cb_branch.blockSignals(True)
            self.cb_branch.clear()
            self.cb_branch.addItems(names)
            branch = default_branch_of(names)
            self.cb_branch.setCurrentText(branch)
            self.cb_branch.blockSignals(False)
            self.load_branch(branch)

        def load_branch(self, branch):
            """read the branch file list and offer only its modules and drivers"""
            previous = {d: cb.isChecked() for d, cb in self.cb_drv.items()}
            for d, cb in self.cb_mod.items():
                if cb.isEnabled():
                    self.mod_user[d] = cb.isChecked()
            self.resolved = None
            QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                self.resolved = (branch,) + resolve_branch(branch)
            except Exception as exc:
                self.append_log(f"cannot read branch {branch}: {exc}")
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            tree = self.resolved[2] if self.resolved else {}
            av_mod, av_drv = branch_catalog(tree)
            if self.resolved:
                self.append_log(f"branch {branch}: {len(av_drv)} drivers, "
                                f"{len(av_mod)} optional modules available")
            for d, cb in self.cb_mod.items():
                if d in MANDATORY_MODULES:
                    continue
                avail = d in av_mod
                cb.setEnabled(avail)
                cb.setChecked(avail and self.mod_user.get(d, False))
                cb.setToolTip("" if avail else f"not available in branch {branch}")
            # rebuild the driver checkboxes
            while self.drv_grid.count():
                w = self.drv_grid.takeAt(0).widget()
                if w is not None:
                    w.deleteLater()
            have_drv = [d for d in self.inst.installed_drivers() if driver_supported(d)]
            names = driver_order(set(av_drv) | set(have_drv))
            defaults = have_drv or default_drivers(av_drv)
            self.cb_drv = {}
            titles = {"universal": "Universal drivers (recommended)",
                      "reference": "Reference drivers", "other": "Drivers of this branch"}
            col = 0
            for group in ("universal", "reference", "other"):
                members = [d for d in names if driver_spec(d)["group"] == group]
                if not members:
                    continue
                self.drv_grid.addWidget(QtWidgets.QLabel(f"<i>{titles[group]}</i>"), 0, col)
                for r, d in enumerate(members, start=1):
                    label = driver_spec(d)["label"]
                    if d not in av_drv:
                        label += " (installed, not in branch)"
                    cb = QtWidgets.QCheckBox(label)
                    cb.setToolTip(d)
                    cb.setChecked(previous[d] if d in previous else d in defaults)
                    cb.toggled.connect(self.check_drivers)
                    self.cb_drv[d] = cb
                    self.drv_grid.addWidget(cb, r, col)
                col += 1
            if not names:
                self.drv_grid.addWidget(QtWidgets.QLabel("no drivers found"), 0, 0)
            self.check_drivers()

        def check_drivers(self):
            ok = any(cb.isChecked() for cb in self.cb_drv.values()) and self.resolved is not None
            self.bt_apply.setEnabled(ok and self.worker is None)
            self.bt_apply.setToolTip("" if ok else "select at least one driver")

        def append_log(self, msg):
            self.log.appendPlainText(msg)

        def set_progress(self, done, total):
            self.bar.setMaximum(max(total, 1))
            self.bar.setValue(done)

        def on_ask(self, question):
            r = QtWidgets.QMessageBox.question(self, "COHIWizard setup", question,
                                               QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
            self.gui_ui.answer = r == QtWidgets.QMessageBox.Yes

        def on_info(self, msg):
            QtWidgets.QMessageBox.information(self, "COHIWizard setup", msg)

        def start(self):
            modules = [d for d, cb in self.cb_mod.items() if cb.isChecked()]
            drivers = [d for d, cb in self.cb_drv.items() if cb.isChecked()]
            removed = [d for d in self.inst.installed_modules() + self.inst.installed_drivers()
                       if d not in modules + drivers and d not in MANDATORY_MODULES]
            if removed and not self.cb_dry.isChecked():
                if QtWidgets.QMessageBox.question(
                        self, "COHIWizard setup",
                        "The following parts will be removed from this installation:\n\n  "
                        + "\n  ".join(removed) + "\n\nContinue?",
                        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
                    return
            branch = self.cb_branch.currentText()
            if self.resolved is None or self.resolved[0] != branch:
                return
            resolved = self.resolved[1:]
            dry = self.cb_dry.isChecked()
            shortcut = self.cb_shortcut.isChecked()
            self.inst = Installation(args.target, args.python)
            self.bt_apply.setEnabled(False)
            self.bt_start.setEnabled(False)
            self.bt_close.setEnabled(False)
            self.cb_branch.setEnabled(False)
            self.cb_repo.setEnabled(False)
            self.worker = Worker(lambda: run_install(self.inst, self.gui_ui, branch,
                                                     modules, drivers, dry, shortcut, resolved))
            self.worker.sig_done.connect(self.finished)
            self.worker.start()

        def finished(self, ok, err):
            self.worker = None
            self.bt_close.setEnabled(True)
            self.cb_branch.setEnabled(True)
            self.cb_repo.setEnabled(True)
            self.check_drivers()
            if not ok:
                self.append_log("ERROR: " + err)
                file_log("ERROR: " + err)
                QtWidgets.QMessageBox.critical(self, "COHIWizard setup", "Setup failed:\n\n" + err)
                return
            ready = Installation(args.target, args.python).exists() and not self.cb_dry.isChecked()
            self.bt_start.setEnabled(ready)
            if ready and QtWidgets.QMessageBox.question(
                    self, "COHIWizard setup", "Setup finished. Start COHIWizard now?",
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No) == QtWidgets.QMessageBox.Yes:
                self.start_wizard()

        def start_wizard(self):
            # Start COHIWizard detached from the setup and its console: on
            # Windows 11 (Windows Terminal) closing the installer's console
            # window would otherwise also end the just started COHIWizard.
            py = self.inst.python
            if os_key() == "windows":
                pyw = os.path.join(os.path.dirname(py), "pythonw.exe")
                if os.path.isfile(pyw):
                    cmd = [pyw, "COHIWizard.py"]
                    flags = subprocess.DETACHED_PROCESS
                else:
                    # python.exe of a venv is a launcher: detached, the real
                    # interpreter would open a visible console -> hidden one
                    cmd = [py, "COHIWizard.py"]
                    flags = subprocess.CREATE_NO_WINDOW
                flags |= subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_BREAKAWAY_FROM_JOB
                try:
                    subprocess.Popen(cmd, cwd=self.inst.sources, creationflags=flags,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, close_fds=True)
                except OSError:
                    # breakaway not allowed by the job object of the caller
                    subprocess.Popen(cmd, cwd=self.inst.sources,
                                     creationflags=flags & ~subprocess.CREATE_BREAKAWAY_FROM_JOB,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, close_fds=True)
            else:
                subprocess.Popen([py, "COHIWizard.py"], cwd=self.inst.sources,
                                 start_new_session=True)
            self.close()

        def closeEvent(self, ev):
            if self.worker is not None:
                ev.ignore()
            else:
                ev.accept()

    app = QtWidgets.QApplication(sys.argv[:1])
    dlg = SetupDialog()
    # bring the window to the front: started from a console it otherwise often
    # opens behind it (Windows refuses plain focus stealing, so briefly stay on top)
    dlg.setWindowFlags(dlg.windowFlags() | Qt.WindowStaysOnTopHint)
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()

    def release_on_top():
        dlg.setWindowFlags(dlg.windowFlags() & ~Qt.WindowStaysOnTopHint)
        dlg.show()
    QtCore.QTimer.singleShot(1500, release_on_top)
    return app.exec_()


# ---------------------------------------------------------------------------
def build_parser():
    ap = argparse.ArgumentParser(description="COHIWizard setup / module manager")
    ap.add_argument("--target", help="installation directory (contains sources/ and venv/)")
    ap.add_argument("--repo", help="GitHub repository owner/name (default: the installed one or "
                    + REPOS[0] + "; known: " + ", ".join(REPOS) + ")")
    ap.add_argument("--branch", help=f"GitHub branch (default {DEFAULT_BRANCH} or the installed one)")
    ap.add_argument("--modules", help="comma separated optional modules: "
                    + ",".join(m[0] for m in MODULES if m[0] not in MANDATORY_MODULES))
    ap.add_argument("--drivers", help="comma separated drivers of the branch, e.g. " + ",".join(DRIVERS))
    ap.add_argument("--no-gui", action="store_true", help="no GUI, use --modules/--drivers")
    ap.add_argument("--yes", action="store_true", help="answer all questions with yes")
    ap.add_argument("--dry-run", action="store_true", help="only show what would be done")
    ap.add_argument("--allow-git-tree", action="store_true", help="also modify a git checkout")
    ap.add_argument("--no-shortcut", action="store_true", help="no desktop/menu shortcut")
    ap.add_argument("--stage2", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--python", help=argparse.SUPPRESS)
    ap.add_argument("--wait-pid", type=int, help=argparse.SUPPRESS)
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    prefer_ipv4()
    if not args.stage2:
        return bootstrap(args)
    args.target = os.path.abspath(args.target or os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    args.python = args.python or sys.executable
    set_repo(args.repo or Installation(args.target, args.python).state.get("repo") or REPOS[0])
    global SETUP_LOG
    if os.path.isdir(args.target):
        SETUP_LOG = os.path.join(args.target, "cohi_setup.log")
        file_log(f"=== setup stage 2, {platform.platform()}, Python {platform.python_version()}")
    if args.wait_pid:
        wait_for_exit(args.wait_pid, ConsoleUI())
    if args.no_gui:
        return run_headless(args)
    return run_gui(args)


if __name__ == "__main__":
    sys.exit(main())
