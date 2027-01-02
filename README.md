# COHIWizard
This branch is a deprecated old branch and is not maintained any more. Still available for historic reasons. Not recommended for real use.

COHIWizard is an application for the playback, recording, analysis and processing of broadband RF
signals on historical radio receivers. All transmitters active at the time of own recordings can then be tuned through and listened to on
the radio. Main functions are the playback of AM radio bands like LW, MW, SW and VLF but also streaming of AM modulated signals to the antique devices.
Representative application examples, hardware recommendations, installation guidelines as well as infor how to connect to the radios can be found on 
[COHIRADIA](https://www.cohiradia.org/en/). Recordings are stored as IQ data files with 32 bits per sample (2 x 16 bit complex) and an extended wav header in
the format used by most software defined radios (SDR).


# Installation:

## Method A (different versions, Windows 10/11 only): 

1) download the respective installation package from the [COHIRADIA webpage](https://www.radiomuseum.org/dsp_cohiradia.cfm) (zip file)
2) unpack the zip file to a local directory of your PC, say `cohihome`
3) start the exe File COHIWizard_v2.2.x.exe, x being the last sub-version

## Method B (most recent version) for execution under Python (also running under LINUX but not yet excessively tested. The main functions have been successfully executed under DEBIAN 12and DEBIAN 13): 

1) install Python v3.10 on your PC (development is being done with v3.10.11); the COHIWIzard or some of its components may fail with other versions
2) clone the repository from GITHUB to your PC to a folder, say `cohihome`
3) change to this folder
4) create a virtual environment with
```bash
python –m venv venv
```
5) activate the venv by
```bash
venv/Scripts/activate
```
6) install the required packages from the requirements.txt (in `cohihome`) file by typing
```bash
pip install -r requirements.txt
```
7) change dir to `cohihome`/sources
8) run the main script:
```bash
python COHIWizard.py
```

COHIWizard.py starts up a GUI with a recorder/player and various utilities for e.g. visualization of the spectra, resampling, annotation (beta version) and editing of wav-headers.

The stable version of this development branch is main. 
