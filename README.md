# COHIWizard

> **Dev-Branch `cohiwizard_v2.4` – current stable version (v2.3).**
> This branch contains COHIWizard v2.4 developer version.

COHIWizard is an application for the playback, recording, analysis and processing of broadband RF
signals. Its main purpose is archiving AM radio bands like LW, MW, SW and VLF in the context of
[COHIRADIA](https://www.cohiradia.org/en/), but other purposes can be thought of. Recordings are
stored as IQ data files with 32 bits per sample (2 x 16 bit complex) and an extended wav header in
the format used by most software defined radios (SDR).

Suitable recordings can be played back into historic radio receivers with an external antenna jack:
all transmitters active at the time of the recording can then be tuned through and listened to on
the radio. Information on hardware can be found on the [COHIRADIA webpage](https://www.cohiradia.org/en/).

## Supported hardware

| Device | Playback | Recording |
|---|---|---|
| [STEMLAB 125-14 / 125-10](https://redpitaya.com/stemlab-125-14/) (Red Pitaya), via LAN/WLAN | yes | yes |
| FL2000 USB-VGA dongle ([osmo-fl2k](https://osmocom.org/projects/osmo-fl2k/wiki)), 8 bit | yes | no |
| [ADALM2000](https://www.analog.com/en/resources/evaluation-hardware-and-software/evaluation-boards-kits/adalm2000.html) (Analog Devices), USB | yes | no |
| [parlioSDR](https://github.com/radiolab81/parlioSDR)/[smiSDR](https://github.com/radiolab81/smisdr) (FPGA or ESP32-P4 with software DUC), via LAN, 8-14 bit | yes | no (at this time; possible later) |

Each device is operated by a driver in `sources/dev_drivers`:

- **Universal drivers (recommended):** `fl2k_universal`, `stemlab_universal`, `ADALM2000_universal`,
  `smisdr_iq_universal`, `smisdr_raw_universal`.
  Besides plain IQ playback they can add AM carriers generated from audio sources (web radio streams,
  local audio files, m3u/pls playlists) to the IQ band or synthesize a band from audio sources only
  ("modulator types" *IQ band only*, *IQ band and audio modulator*, *audio modulator only*).
  The stations are defined in a station list, either a csv file or one extended m3u file.
  The computationally expensive parts run in C++ libraries.
- **Reference drivers:** `fl2k_stream`, `stemlab_125_14`, `ADALM2000`, the drivers of v2.2
  (IQ playback only).
- **smiSDR / parlioSDR drivers:** `smisdr_iq` (IQ data with in-band signalling, up-conversion in the
  FPGA or in the software DUC of the ESP32P4) and `smisdr_raw` (finished RF samples, up-conversion on
  the PC). Play only. Settings, operating modes of parlioSDR (v2) and tests: [`sources/dev_drivers/smisdr_common/README.md`](sources/dev_drivers/smisdr_common/README.md).

## What is new in v2.4

- **Remote control of the field strength of every live station over UDP** (AMWaveSynth protocol, as in
  COHI-Player-Universal): one text datagram `FREQ_HZ:GAIN` per command, e.g. `603000:0.35`, to the UDP
  port `live_control_port` (default `8888`, all network interfaces, `0` / `off` = no control port; setting in
  `config_wizard.yaml`). `FREQ_HZ` is the carrier of the station as in the station list (tolerance < 1 Hz),
  `GAIN` scales carrier and modulation together: `1.0` = unchanged (start value), `0` = station off, negative
  values count as `0`, values above `16` are limited, malformed datagrams (also `nan` / `inf`) and frequencies
  without a station are ignored. This allows, e.g., the AMWaveSynthPropagationSimulator to open and close
  bands around sunrise / sunset in real time. It works with all drivers that have live stations: the
  real RF output (`fl2k_universal`, `smisdr_raw_universal`, `ADALM2000_universal`) as well as the complex I/Q output
  (`stemlab_universal`, `smisdr_iq_universal`) - the DSP libraries mix all carriers in one complex baseband and
  derive both outputs from it. A command is applied as a linear ramp over one DSP block (no clicks). The AGC
  of the library follows the signal *without* field strength control, so the other stations keep their
  level when one is lowered; with the AGC off and a manual gain high enough for the peak limiter to act, the
  limiter keeps the sum at full scale and raises the other stations again when one is lowered (reduce the gain
  or switch the AGC on). The gains live in the running DSP library only: every new Play starts with `1.0`, so a
  simulator should repeat its values periodically. **The DSP libraries have to be rebuilt** (`make` in
  `sources/dev_drivers/libs/` and in `ADALM2000_universal/`, new header `LiveControl.h`); an old library only
  prints a note and plays without field strength control. Test:
  `echo -n "603000:0.3" | nc -u -w0 127.0.0.1 8888`.

- **Sferics (lightning) over UDP**, also in the AMWaveSynth protocol, on a second port:
  `live_sferics_port` in `config_wizard.yaml` (default `8889`, `0` / `off` = no sferics). One datagram
  `AMPLITUDE:DURATION_MS`, e.g. `800:12.5`, triggers a flash: a noise burst with an exponentially decaying
  envelope (fall to 1 % after `DURATION_MS`). `AMPLITUDE/128` is the peak value of the noise relative to a
  station carrier at gain 1.0, as in the COHI-Player. The burst is complex noise, so the real RF output and the
  complex I/Q output carry the same noise level; it is not scaled by the field strength of the stations. It is
  added after the level control (AGC / clip guard), so a flash does not duck the stations; very strong
  flashes are limited to full scale, like in the Player. `AMPLITUDE <= 0`, negative durations, `nan` / `inf`
  and malformed datagrams are ignored, `AMPLITUDE` is limited to `1e6`; a new flash replaces a running one.
  Same drivers and same rebuild of the DSP libraries as for the field strength control. Test:
  `echo -n "800:12.5" | nc -u -w0 127.0.0.1 8889`.

- **Noise floor over UDP** on a third port: `live_noise_port` in `config_wizard.yaml` (default `8890`,
  `0` / `off` = no noise floor). One datagram `SNR_DB[:BW_KHZ[:TILT]]` sets a continuous band noise:
  `SNR_DB` is the carrier-to-noise ratio of a station (gain 1.0) in a bandwidth of `BW_KHZ` (default `9`, min
  `0.1`); `SNR_DB >= 100` or `off` switches the noise off, values below `-20` are limited to `-20`. With
  `TILT` = `1` the noise follows a simplified ITU-R P.372 spectrum (falling with frequency, two low passes at
  150 / 400 kHz on the absolute RF frequency, the SNR is valid at 1 MHz); `0` or no third field = white.
  Complex I/Q outputs use a 17-tap complex filter around the centre frequency, the real RF outputs two
  one-pole filters, as in the COHI-Player. Like the sferics the noise is added after the level control and
  limited to full scale; strong noise therefore clips the sum slightly (60 dB SNR leaves the station levels
  unchanged). Malformed datagrams (`nan`, `inf`, a fourth field, text) are ignored. Same drivers and same
  rebuild of the DSP libraries as above. Test: `echo -n "40:9:1" | nc -u -w0 127.0.0.1 8890`,
  off: `echo -n "off" | nc -u -w0 127.0.0.1 8890`.



## Installation

From version 2.3 on COHIWizard always runs from its Python sources in a virtual Python environment
of its own. Installation, updates and the selection of modules and device drivers are done by the
setup tool `cohi_setup.py`.

### Windows 10/11 (64 bit): installer (recommended)

1. Download the installer
   **[COHIWizard_Setup_2.3.exe](https://cohiradia.radiomuseum.org/download/software/COHI_installer_v1.1/Output/COHIWizard_Setup_2.3.exe)**
   and start it.
2. The installer needs **no administrator rights**. It installs for the current user, by default
   into `%USERPROFILE%\COHIWizard`, a private Python 3.10 (nothing is registered in Windows) and the
   current setup tool, which it then starts.
3. A console window opens in which the setup tool creates the virtual environment and installs the
   required Python packages. **This can take 10 – 30 minutes**, please be patient.
4. In the window *COHIWizard setup* select the modules (tabs) and device drivers and press
   *Install / apply changes*. The setup tool also installs the external software needed by the
   selected drivers after a confirmation: ffmpeg, the osmo-fl2k library and the USB driver tool
   Zadig (FL2K dongle), libm2k (ADALM2000). For `smisdr_raw` and `smisdr_raw_universal` the
   up-conversion tool `cohi_native_upconverter` is needed; no Windows binary is shipped (build it
   with MSYS2: `make EXE=.exe`, see the README).
5. Start COHIWizard from the setup window or later from the start menu (*COHIWizard*; for error
   messages *COHIWizard (with console for error messages)*).

The start menu also contains *COHIWizard Setup (manage modules and drivers)* and the uninstaller.

### Windows, alternative with an installed Python

Download [`cohi_setup.bat`](https://raw.githubusercontent.com/hermy-sf/COHIWizard/cohiwizard_v2.3/sources/cohi_setup.bat)
and start it. It looks for an installed Python 3.10 – 3.13 (if none is found, it installs Python
3.10.11 for the current user), fetches the current `cohi_setup.py` from GitHub and starts it.

### LINUX (tested with Debian 12 and 13 on x86_64 and with Debian 13 on the Raspberry Pi 5)

Download the setup tool (**Standard**)
[`cohi_setup.py`](https://raw.githubusercontent.com/hermy-sf/COHIWizard/cohiwizard_v2.3/sources/cohi_setup.py)
and start it with the system Python (3.10 – 3.13):

```bash
wget https://raw.githubusercontent.com/hermy-sf/COHIWizard/cohiwizard_v2.3/sources/cohi_setup.py
python3 cohi_setup.py
```

##### Installation of COHIWizard and its dependencies from several different Git repositories; makes it easier to install multiple different forks and test environments 

Download the setup tool for Early Users and Developers
[`cohi_setup_multirepo.py`](https://raw.githubusercontent.com/radiolab81/COHIWizard/cohiwizard_v2.3/sources/cohi_setup_multirepo.py)
and start it with the system Python (3.10 – 3.13):

```bash
wget https://raw.githubusercontent.com/radiolab81/COHIWizard/cohiwizard_v2.3/sources/cohi_setup_multirepo.py
python3 cohi_setup_multirepo.py
```

Both tools asks for the installation directory (default `~/COHIWizard`), creates the virtual
environment, installs the Python packages and opens the setup window. Missing system packages
(python3-venv, ffmpeg, osmo-fl2k, udev rules for the FL2K dongle and the ADALM2000) are installed with
apt after a query (root rights via sudo or pkexec). For the drivers `smisdr_raw` and
`smisdr_raw_universal` it builds the up-conversion tool with `make` (g++ required). It creates the launchers `COHIWizard.sh` and
`COHIWizard_setup.sh` and a menu entry.

**Raspberry Pi 5:** the installation works the same way; the setup tool compiles the C++ libraries
of the universal drivers on the Pi itself, which takes longer than on a PC. Use skin 2 or 3
(`skinindex` in `config_wizard.yaml`, see the user manual). The Raspberry Pi 4 is not suitable for
COHIWizard.

Without a graphical desktop the setup tool can be used from the command line, e.g.

```bash
python3 cohi_setup.py --no-gui --modules synthesizer,annotator --drivers fl2k_universal,smisdr_iq
python3 cohi_setup.py --help
```

### Updating, adding or removing modules and drivers

Start the setup tool again: start menu entry *COHIWizard Setup*, `COHIWizard_setup.bat` /
`COHIWizard_setup.sh` in the installation directory, or in the running COHIWizard via the menu
*Setup → Install / remove modules and drivers ...*. Only new or changed files are downloaded; your
settings in `config_wizard.yaml` are kept. The GitHub branch can be selected in the setup window:
`cohiwizard_v2.3` (current, recommended version; default), `main` (previous version v2.2) or
another development branch.

### Developers: working with a clone of the repository

1. Install Python 3.10 – 3.13 (development is done with 3.10.11).
2. Clone the branch and create a virtual environment:

   ```bash
   git clone -b cohiwizard_v2.3 https://github.com/hermy-sf/COHIWizard.git
   cd COHIWizard
   python -m venv venv
   ```

3. Activate the virtual environment – Windows: `venv\Scripts\activate`,
   LINUX: `source venv/bin/activate` – and install the packages:

   ```bash
   pip install -r requirements.txt
   ```

4. Start the program:

   ```bash
   cd sources
   python COHIWizard.py
   ```

In a git checkout the setup tool does not change any files (it only performs a dry run, unless it is
called with `--allow-git-tree`). The external software for the drivers (ffmpeg, osmo-fl2k, libm2k,
Zadig under Windows) then has to be installed manually; see the user manual, section *Device
drivers*. The Windows installer itself is built from `installer/` (Inno Setup, `build_installer.ps1`).

### Troubleshooting: "Illegal instruction" when pressing Play (universal drivers)

The universal drivers use C++ DSP libraries (`sources/dev_drivers/libs/libdspfl2k`, `libdspflmod`,
`sources/dev_drivers/ADALM2000_universal/libdspadlm`). The libraries in the repository are portable
x86-64 builds that run on every 64-bit PC. Older installations may still contain builds that need
AVX2 and crash with *Illegal instruction* on CPUs without it (e.g. Core i 2nd/3rd generation,
Pentium/Celeron, Core 2). Remedy:

- **LINUX:** start the setup tool again. If `g++`, `make` and osmo-fl2k built from its sources
  (see below) are installed, it builds the libraries optimised for your CPU; otherwise it
  keeps the portable ones. Libraries optimised for another CPU (e.g. a Linux on a USB stick that
  was installed on a different computer) are replaced by the portable ones and built again.
  Manually:

  ```bash
  sudo apt install g++ make libosmo-fl2k-dev
  cd ~/COHIWizard/sources/dev_drivers/libs && make clean && make MARCH=-march=native
  cd ../ADALM2000_universal && make clean && make MARCH=-march=native
  ```

  A plain `make` (without `MARCH=`) builds the portable version.
- **Windows:** update with the setup tool (start menu *COHIWizard Setup*) to get the portable DLLs.

### Troubleshooting: FL2K dongle stays silent (LINUX)

The package `osmo-fl2k` / `libosmo-fl2k0` of Debian and Ubuntu is version 0.1.1 from 2018. It does
not work with Linux kernels from 5.5 on (the VGA output stays silent); this was fixed in osmo-fl2k
in 2020. The setup tool therefore builds osmo-fl2k from the Osmocom sources and installs it to
`/usr/local`, where it takes precedence over a package that may also be installed. Manually (as in
the README of COHI-Player-Universal):

```bash
sudo apt install libusb-1.0-0-dev cmake git make gcc g++ pkg-config
git clone https://gitea.osmocom.org/sdr/osmo-fl2k
mkdir osmo-fl2k/build && cd osmo-fl2k/build
cmake ../ -DINSTALL_UDEV_RULES=ON && make
sudo make install && sudo ldconfig
sudo udevadm control -R && sudo udevadm trigger
```

## Documentation

- **User manual (v2.3):**
  [`documentation/User_Manual_COHIWizard_v2.3_en.pdf`](https://github.com/hermy-sf/COHIWizard/blob/cohiwizard_v2.3/documentation/User_Manual_COHIWizard_v2.3_en.pdf).
  The setup tool installs it into the `documentation` folder of the installation; in COHIWizard it
  is opened with the menu *Documentation → open pdf*. It describes installation, all tabs, the device
  drivers and the configuration files.
- **smiSDR / parlioSDR drivers:** [`sources/dev_drivers/smisdr_common/README.md`](sources/dev_drivers/smisdr_common/README.md)
  (settings in `config_wizard.yaml`, operating modes, level, build of the up-conversion tool, tests);
  these drivers are not yet part of the user manual.
- **Versions and installation:** description on the COHIRADIA webpage,
  [Software – COHIWizard](https://www.cohiradia.org/en/docs/documentation/software/#cohiwizard).
- **COHIRADIA project, hardware setup and recordings:** [www.cohiradia.org](https://www.cohiradia.org/en/).
- **Source code documentation** (Sphinx, work in progress): folder [`docs/`](docs/).
- **Interface of the tab modules:** [`documentation/standard_module_methods.md`](documentation/standard_module_methods.md).

## Branches

- `cohiwizard_v2.4`: current developer version; 
- `cohiwizard_v2.3`: current, recommended version v2.3 ; 

## License

GNU General Public License v3.0, see [LICENSE](LICENSE).
