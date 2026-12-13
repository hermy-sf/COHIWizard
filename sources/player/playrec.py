"""
Created on Feb 24 2024

#@author: scharfetter_admin
"""
from statistics import mode
import time
from struct import unpack
import numpy as np
import os
import pytz
from pathlib import Path
from PyQt5 import QtWidgets, QtGui
from PyQt5.QtWidgets import *
from PyQt5.QtGui import *
from PyQt5.QtCore import *
from PyQt5 import QtGui
import importlib
#from scipy import signal as sig
import yaml
import shutil
import pyqtgraph as pg
import logging
import subprocess
from auxiliaries import auxiliaries as auxi
from auxiliaries import WAVheader_tools
from dev_drivers.playlist_paths import parse_station_list, band_problem
from datetime import datetime
import datetime as ndatetime
from player import stemlab_control
from player import iq_download
from player import m3u_download
from auxiliaries import ffmpeg_installtools as ffinst
import platform




class _AbsoluteClickStyle(QProxyStyle):
    """a left click into the groove of a scrollbar (page areas before/after the slider
    handle) moves the handle directly to the click position instead of one page step;
    the handle stays grabbed until the mouse button is released, so sliderReleased
    is emitted as after dragging the handle"""
    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.SH_ScrollBar_LeftClickAbsolutePosition:
            return 1
        return super().styleHint(hint, option, widget, returnData)


def data_bytes_available(m):
    """number of IQ data bytes actually present in the current file m["f1"], in whole
    sample frames: file size minus start of the data (m["readoffset"]). The size fields
    of the header are not used, they are wrong for wav files > 2**32 bytes, files whose
    header was not updated after recording and dat files with a generated header"""
    wavheader = m["wavheader"]
    align = max(1, int(wavheader['nBlockAlign']))
    offset = m.get("readoffset", wavheader.get('data_offset', 216))
    try:
        size = os.path.getsize(m["f1"]) - offset
    except (OSError, KeyError, TypeError):
        size = wavheader['data_nChunkSize']
    size = max(0, int(size))
    return size - size % align


def playlength_seconds(m):
    """play time of the current file in seconds, from the data actually present and
    the same bytes per second (m["timescaler"]) that are used for the file positions"""
    wavheader = m["wavheader"]
    timescaler = m.get("timescaler") or wavheader['nSamplesPerSec'] * wavheader['nBlockAlign']
    if timescaler <= 0:
        return 0
    return data_bytes_available(m) / timescaler


def data_file_position(m, position_raw):
    """absolute file position for a byte position position_raw within the IQ data:
    start of the data chunk (m["readoffset"], see core/wavchunks.py) plus whole sample frames,
    limited to the data actually present; a position not aligned to nBlockAlign would
    swap I and Q (16 bit) or mix bytes of different samples (24 bit)"""
    wavheader = m["wavheader"]
    align = max(1, int(wavheader['nBlockAlign']))
    offset = m.get("readoffset", wavheader.get('data_offset', 216))
    rel = max(0, min(int(position_raw), data_bytes_available(m)))
    return offset + rel - rel % align

class playrec_m(QObject):
    __slots__ = ["None"]
    SigModelXXX = pyqtSignal()

    def __init__(self):
        super().__init__()
        # Constants
        self.CONST_SAMPLE = 0 # sample constant
        self.mdl = {}
        self.mdl["fileopened"] = False
        self.mdl["imported_device_modules"] = []
        self.mdl["imported_sdr_controllers"] = []
        self.mdl["currentSDRindex"] = -1
        self.mdl["playlist_active"] = False
        self.mdl["sample"] = 0
        self.mdl["LO_offset"] = 0
        self.mdl["UTC"] = False
        self.mdl["TEST"] = False
        self.mdl["Buttloop_pressed"] = False
        self.mdl["playthreadActive"] = False
        self.mdl["errorf"] = False
        self.mdl["icorr"] = 0
        self.mdl["gain"] = 1
        self.mdl["curtime"] = 0
        self.mdl["pausestate"] = False
        self.mdl["stopstate"] = False
        self.mdl["timechanged"] = False
        self.mdl["SPECDEBUG"] = True 
        self.mdl["expected_seconds"] = 0
        self.mdl["AGC"] = True
        self.mdl["Reset_AGC"] = True
        self.mdl["skinhandler"] = []
        self.mdl["modulator"] = False
        self.mdl["modulator_playlist"] = ""
        # Create a custom logger
        logging.getLogger().setLevel(logging.DEBUG)
        self.logger = logging.getLogger(__name__)
        # Create handlers
        warning_handler = logging.StreamHandler()
        debug_handler = logging.FileHandler("system_log.log")
        warning_handler.setLevel(logging.WARNING)
        debug_handler.setLevel(logging.DEBUG)
        # Create formatters and add it to handlers
        warning_format = logging.Formatter('%(name)s - %(levelname)s - %(message)s')
        debug_format = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        warning_handler.setFormatter(warning_format)
        debug_handler.setFormatter(debug_format)
        # Add handlers to the logger
        self.logger.addHandler(warning_handler)
        self.logger.addHandler(debug_handler)
        self.logger.debug('Init logger in playrec  reached')
        #only directories containing a driver worker count as drivers; this excludes e.g. dev_drivers/libs
        #(shared DSP libraries) and hidden directories like .claude or .git
        _drvdir = os.path.join(os.getcwd(), "dev_drivers")
        self.mdl["devicelist"] = [cf for cf in os.listdir(_drvdir)
                                  if not cf.startswith(".")
                                  and os.path.isfile(os.path.join(_drvdir, cf, "cohi_playrecworker.py"))]
        self.mdl["SDRcontrol"] = None
        self.mdl["device_ID_dict"] = {}
        self.mdl["REC_AGC"] = False
        self.mdl["volume_mode"] = "mean" #default, may be changed by device driver, e.g. to "crest" for stemlabcontrol
        self.mdl["modulator_type"] = "band_only" #default, may be changed by config_wizard.yaml
        self.mdl["mixer_db"] = 0 #Mixer slider: audio overlay level rel. to audio_mix_level, not persistent
        #os.path.isdir(os.getcwd)

class playrec_c(QObject):
    """_view method
    """
    __slots__ = ["contvars"]

    SigAny = pyqtSignal()
    SigRelay = pyqtSignal(str,object)
    SigEOFStart = pyqtSignal() #?? ever used ? TODO check and remove if not required
    SigActivateOtherTabs = pyqtSignal(str,str,object)
    SigTimertick = pyqtSignal()

    def __init__(self, playrec_m): 
        super().__init__()

        self.m = playrec_m.mdl
        #TODO: change for general devicedrivers
        self.stemlabcontrol = stemlab_control.StemlabControl()
        self.m["playlist_ix"] = 0
        self.logger = playrec_m.logger
        self.RecBitsPerSample = 16 #Default 16 bit recording, may be changed in the future
        # timing diagnosis (self.st = self.et ...): set here, otherwise REC as first action after
        # the start (play_manager not yet called) raised AttributeError in play_tstarter
        self.st = self.et = time.time()
        #self.TESTFILELISTCONTINUOUS = True
        try:
            stream = open("config_wizard.yaml", "r")
            self.m["metadata"] = yaml.safe_load(stream)
            stream.close()
            self.ismetadata = True
        except:
            self.ismetadata = False
        try:
            self.default_directory = self.m["metadata"]["last_audiosource_path"]
        except:
            self.default_directory = ""
        try:
            self.m["rootpath"] = self.m["metadata"]["rootpath"]
        except:
            self.m["rootpath"] = os.getcwd()
        #TODO: the following was removed, CHECK after tests 04-06-2025
        # try:
        #     #search for ffmpeg path in metadata; if not found the install checker will be called
        #     #TODO This is a weak point: in case the ffmpeg path is not in the config yaml, the auto-install procedure will be called
        #     #TODO: this should be changed to a more general solution
        #     self.m["ffmpeg_path"] = self.m["metadata"]["ffmpeg_path"]
        #     print(f">>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>> playrec_c.__init__: searching for ffmpeg path in metadata: {self.m['metadata']}")
        # except:
        #     self.m["ffmpeg_path"] = os.path.join(os.getcwd(),"ffmpeg-master-latest-win64-gpl-shared","bin")
        #     print(f">>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>> playrec_c.__init__: ffmpeg path not found, generating: {self.m['metadata']}")
        self.m["ffmpeg_path"] = self.m["metadata"]["ffmpeg_path"]
        self.m["ffmpeg_autocheck"] = False
        self.startup_notice = None      # non-modal 'device is starting' info, see show_startup_notice()
        self.startup_session = 0        # invalidates pending startup checks of earlier Play/REC starts
        #self.checkffmpeg_install()
        
        #self.SigRelay.connect()

    def popup(self,i):
        """
        """
        self.yesno = i.text()

    def query(self,query):
        """Query for automatic installation
 
        :param query: string with the query
        :type query: str
        """
        msg = QMessageBox()
        msg.setIcon(QMessageBox.Question)
        msg.setText("Question")
        msg.setInformativeText(query)
        msg.setWindowTitle("autoinstall ffmpeg")
        msg.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        msg.buttonClicked.connect(self.popup)
        msg.exec_()

        if self.yesno == "&Yes":
            return True
        else:
            return False

    def checkffmpeg_install(self):
        errorstatus = False
        value = None
        errorstatus, value = ffinst.is_ffmpeg_installed(self.m["ffmpeg_path"]) 
        print(f"ffmpeg path check in rxhandler of playrec: {value}")
        if not errorstatus:
            #returns new installpath for ffmpeg
            self.m["ffmpeg_path"] = value
            errorstatus = False
            value = ""
            return(errorstatus,value)
        querystr = "ffmpeg is not installed on this computer. \n This 3rd party software is required for running the modules synthesizer and resampler as well as some device drivers. \n \n Would you like it to be installed now by COHIWizard ? If not, you can also install manually and skip this procedure now. However the mentioned modules will not work unless ffmpeg has been installed."
        if self.query(querystr):
            self.logger.debug("try to install ffmpeg")
            errorstatus, value = self.ffmpeg_install_handler()
            if errorstatus:
                #installation failure
                self.SigActivateOtherTabs.emit("Player","inactivate",["View Spectra","Wavheader Editor", "Annotator","Yaml Editor"])
                #self.activate_control_elements(False)
                self.errorhandler("NOCLEAR \n" + value)
            else:
                #ffmpeg_exepath = value[0]
                #return new installpath for ffmpeg
                self.m["ffmpeg_path"] = value[1]
            #save ffmpeg path in configuration yaml
            self.m["metadata"]["ffmpeg_path"] = self.m["ffmpeg_path"]
            auxi.keep_dialog_keys(self.m["metadata"])
            stream = open("config_wizard.yaml", "w")
            yaml.dump(self.m["metadata"], stream)
            stream.close()
        else:
            ffmpeg_link = "https://www.ffmpeg.org/download.html"
            #ffmpeg_link = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
            #TODO TODO TODO: place this URL in a more general place like config_wizard.yaml for easy exchange
            #pathinfo = os.path.join(os.getcwd(), "ffmpeg-master-latest-win64-gpl")
            infotext = "<font size = 8> Synthesizer and resampler require ffmpeg to be installed on your computer; <br> Please install ffmpeg manually as follows: <br> (1) Download from: <a href='%s'>ffmpeg </a> <br> (2) unpack the zip/tar file to a target folder <br> (3) set the path to the ffmpeg executable (ffmpeg.exe in Windows, ffmpeg in LINUX) <br> (4) delete the config_wizard.yaml file and restart the COHIWizard. <br> <br>Synthesizer , resampler and probably some other applications will be inactivated until ffmpeg is available. </font>" % ffmpeg_link
            self.logger.error(infotext)
            #self.logger.error(pathinfo)
            auxi.standard_errorbox(infotext)
            #self.activate_control_elements(False)
            self.SigActivateOtherTabs.emit("Player","inactivate",["View Spectra","Wavheader Editor", "Annotator","Yaml Editor"])
            errorstatus = True
            value = infotext
        return(errorstatus,value)
    
    def ffmpeg_install_handler(self):
        #self.m["ffmpeg_path"]
        #root_dir = os.path.dirname(os.path.abspath(__file__))
        errorstatus = False
        value = ""
        ffmpeg_dir = os.getcwd()        
        system = platform.system().lower()
        
        if system == "linux" >= 0:
            errorstatus, value = ffinst.install_ffmpeg_linux(ffinst,ffmpeg_dir)
        elif system == "windows":
            errorstatus, value = ffinst.install_ffmpeg_windows(ffinst,ffmpeg_dir)
        else:
            print("This OS is not being supported")
            errorstatus = True
            value = "This OS is not being supported"
            return(errorstatus, value)
        
        print("Installation has been completed.")
        return(errorstatus, value)

    
    def instantiate_SDRcontrol(self,SDRindex):
        #self.stemlabcontrol = getattr(self.m["imported_device_modules"][self.m["currentSDRindex"]],'playrec_worker')(self.stemlabcontrol)
        self.m["SDRcontrol"] = getattr(self.m["imported_sdr_controllers"][SDRindex],'SDR_control')()
        #TODO: Überbrückungslösung f erste Tests:
        self.stemlabcontrol = self.m["SDRcontrol"]
        ######################################################
        pass

    def checkSTEMLABrates(self):        # TODO: this is rather a controller method than a GUI method. Transfer to other module
        """
        CONTROLLER
        _checks if the items ifreq, irate and icorr in system_state have the proper values acc. to RFCorder filename convention
        checks if system_state["irate"] has a value out of the values defined for the STEMLAB in system_state["rates"] 
        standard errorhandling via errorstate (True, False) and value (errormessage or '')
        :param: none
        :type: none

        :return: errorstate, value
        :rtype: bool, str
        """
        device_ID_dict =self.stemlabcontrol.identify()
        if "volume_mode" in device_ID_dict:
            self.m["volume_mode"] = device_ID_dict["volume_mode"]

        errorstate = False
        value = ""
        self.m["errorf"] = False
        if self.m["ifreq"] < device_ID_dict["min_IFREQ"] or self.m["ifreq"] > device_ID_dict["max_IFREQ"]:
        #TODO CHECK CHECK CHECK:
            value = "center frequency not in range " + str(device_ID_dict["min_IFREQ"]) + " - " + str(device_ID_dict["max_IFREQ"]) + "\n \n Please check if it is an SDR wav File (not audio) and what TX device it is meant for."
            errorstate = True
        if device_ID_dict["rate_type"] == "discrete":
            if self.m["irate"] not in device_ID_dict["rates"]:
                value = "The sample rate of this file is inappropriate for the device " + device_ID_dict["device_name"] + "\n \n Please check if it is an SDR wav File (not audio) and what TX device it is meant for. \n \n" + \
                "YOU MAY USE THE 'Resample' TAB TO CREATE A PLAYABLE FILE ! \n \n " + \
                "SR must be in the set " + str(list(device_ID_dict["rates"].keys()))
                errorstate = True
        elif device_ID_dict["rate_type"] == "continuous":
            if self.m["irate"] < list(device_ID_dict["rates"].keys())[0] or self.m["irate"] > list(device_ID_dict["rates"].keys())[1]:
                value = "The sample rate of this file is inappropriate for the device " + device_ID_dict["device_name"] + "\n \n Please check if it is an SDR wav File (not audio) and what TX device it is meant for. \n \n" + \
                "YOU MAY USE THE 'Resample' TAB TO CREATE A PLAYABLE FILE ! \n\n" + \
                "SR must be in the interval:" + str(list(device_ID_dict["rates"].keys())[0]) + " - " + str(list(device_ID_dict["rates"].keys())[1])
                errorstate = True
        else:
            errorstate = True
            value = f"Error in device identification, please check device driver SDR_control.py, rate type = {device_ID_dict['rate_type']}"

        if self.m["icorr"] < -100 or self.m["icorr"] > 100:
            value = "frequency correction min ppm must be in \
                      the interval (-100 - 100) after _c \n \
                      Probably not a COHIRADIA File "
            errorstate = True

        if self.m["device_ID_dict"]["device_name"] == "DONOTUSE":
            errorstate = True
            value = f"THIS DEVICE DRIVER IS NOT YET AVAILABLE (still under development)"  

        return(errorstate, value)
        
    def stemlabcontrol_errorhandler(self,errorstring):
        """handler for error signals from stemlabcontrol class
            display error in standard errormessagebox
            NOT YET IMPLEMENTED: reset playerbuttongroup and GUI
        VIEW
        :param: errorstring
        :type: str
        :raises [none]: [none]
        :return: none
        :rtype: none
        """     
        self.errorhandler(errorstring)
        #auxi.standard_errorbox(errorstring)
        #self.logger.error(errorstring)

    def display_status(self,messagestring): #shows connection status messages from stemlabcontrol
        """handler for message signals from stemlabcontrol class
            display message in GUI status field, if exists
            currently not used, reserved function
        :param: messaagestring
        :type: str
        :raises [none]: [none]
        :return: none
        :rtype: none
        """         
        #print(f"display status of stemlabcontrol, status = {messagestring}") #TODO: define displaystatus in more elaborate form


    STARTUP_NOTICE_DELAY_MS = 1500   # USB devices: notice only if no data after this time

    def show_startup_notice(self):
        """non-modal info that the SDR device is still starting up (fl2k dongle
        just plugged in, STEMLAB server start, ...); closed by hide_startup_notice()
        on the first SigIncrementCurTime of the worker, on STOP and on errors
        """
        if self.startup_notice is not None:
            return
        _dev = self.m["device_ID_dict"]
        _name = _dev.get("device_name", "SDR device")
        _what = "Recording" if self.m.get("modality") == "rec" else "Playback"
        text = f"{_name} is starting up, please wait ...\n\n{_what} starts as soon as the device delivers data."
        if "fl2k" in _name.lower():
            text += ("\n\nAn fl2k dongle plugged in only now must first be released from the "
                     "kernel mass storage driver; this may take more than 10 s.")
        elif _dev.get("connection_type") == "ethernet":
            text += "\n\nThe SDR server on the STEMLAB is being started and connected; this takes several seconds."
        box = QMessageBox(QMessageBox.Information, "Starting SDR device", text,
                          QMessageBox.NoButton, self.m.get("QTMAINWINDOWparent"))
        box.setWindowModality(Qt.NonModal)
        box.show()
        self.startup_notice = box
        # paint it now: the STEMLAB start blocks the GUI thread for several seconds
        QApplication.processEvents()
        QApplication.processEvents()

    def hide_startup_notice(self):
        self.startup_session += 1
        if self.startup_notice is not None:
            self.startup_notice.close()
            self.startup_notice.deleteLater()
            self.startup_notice = None

    def arm_startup_notice(self):
        """called after the worker thread has been started: show the notice if
        the device has not delivered data within STARTUP_NOTICE_DELAY_MS
        """
        if self.m.get("modality") == "rec" and getattr(self, "rec_next_file", False):
            return      # next file of a running recording: the device is already delivering
        session = self.startup_session
        def _check():
            if session == self.startup_session and self.m["playthreadActive"] and not self.m["pausestate"]:
                self.show_startup_notice()
        QTimer.singleShot(self.STARTUP_NOTICE_DELAY_MS, _check)

    def play_manager(self):
        """Callback function for Play Button; Calls file_open
           starts data streaming to STEMLAB sdr server via method play_tstarter
        VIEW
        :raises [none]: [none]
        :return: False if IP address not set, File could not be opened
                 False if STEMLAB socket cannot be started
                 False if playback thread cannot be started
                 True if player can be started successfully
        :rtype: Boolean
        """        
        errorstate = False
        value = ""
        #self.st = self.et
        self.st = time.time()
        self.et = time.time()
        self.logger.debug(f"999 playrec play manager timing segment etime: {self.et-self.st} s: PRW segment 1:play_manager start")

        if self.m["playthreadActive"]:
            self.logger.debug("playthread is active, no action") 
            return(errorstate,value)
        self.SigRelay.emit("cexex_playrec",["updatecurtime",0])
        if self.m["f1"] == "":
            errorstate = True
            value = "No file opened, cannot proceed" 
            return(errorstate,value)
            #return False
    ######################  TODO: change for general devicedrivers
        #self.m["Reset_AGC"] = True
        self.SigRelay.emit("cexex_playrec",["setgain",0])
        #time.sleep(0.1)
        #print(f"REMOVE: playrec-->play_manager: gain: {self.m['gain']}")
        self.stemlabcontrol.SigError.connect(self.stemlabcontrol_errorhandler)
        self.stemlabcontrol.SigMessage.connect(self.display_status) #currently not activem activate by re-writing display_status(message)
        try:
            self.stemlabcontrol.SigData.connect(self.stemlabcontrol_data_handler) #TODO: check if this is required, maybe not
        except:
            pass

        errorstate, value = self.stemlabcontrol.set_play()
        if errorstate:
            self.playrec_c.errorhandler(value)
        self.st = self.et
        self.et = time.time()
        self.logger.debug(f"999 playrec play manager timing segment etime: {self.et-self.st} s: PRW segment 2: sdr_control accomplished")

        self.m["modality"] = "play"
    ######################  END change for general devicedrivers
    
        #generate List of files if nextfile present in wavheader:
        self.contingent_file_list = []
        self.contingent_file_list.append(self.m["f1"])
        if self.m["modulator"]:
            self.m["wavheader"]['nextfilename'] = ""
        else:    
            self.m["wavheader"]['nextfilename'] = self.m["wavheader"]['nextfilename'].rstrip("\x00")
        curr_nextfilestem = Path(self.m["wavheader"]['nextfilename'].rstrip()).stem
        while True:
            if len(curr_nextfilestem) > 0:
                nextfilename = self.m["my_dirname"] + "/" + curr_nextfilestem + ".wav"
                if (os.path.isfile(nextfilename)) and not self.contingent_file_list.__contains__(nextfilename):
                    #TODO TODO TODO: if filename already in continget_file_list, then skip !
                    self.contingent_file_list.append(nextfilename)
                    nextwavheader = WAVheader_tools.get_sdruno_header(WAVheader_tools,nextfilename)
                    curr_nextfilestem = Path(nextwavheader['nextfilename'].rstrip()).stem
                else:
                    break #no special errorhandling so far, though file not existent; do not want to interrupt playing up to here
            else:
                break 

        # start server unless already started
        self.m["rates"] = self.m["device_ID_dict"]["rates"]
        
        self.m["sdr_configparams"] = {"ifreq":self.m["ifreq"], "irate":self.m["irate"],
                "rates": self.m["rates"], "icorr":self.m["icorr"],
                "HostAddress":self.m["HostAddress"], "LO_offset":self.m["LO_offset"],
                "synth_only": self.m.get("modulator", False) and self.m.get("f1", "") == "no_file.dat"}

        self.m["sdr_configparams"]["QMAINWINDOWparent"] = self.m["QTMAINWINDOWparent"]
    ######################  TODO: change for general devicedrivers
        # call respective driver here:

        # dev_driver#(self.m["configparams"],)
        # e.g. for fl2k: start fl2k_tcp and then launch connected data_messenger
        # in self.SDR#control.sdrserverstart(self.m["sdr_configparams"])
        # statt stemlabcontrol wird eine generelle Instanz SDRcontrol  gestartet
        self.st = self.et
        self.et = time.time()
        self.logger.debug(f"999 playrec play manager timing segment etime: {self.et-self.st} s: PRW segment 3: call tworker start ")

        if self.m["TEST"] is False:
            self.m["sdr_configparams"]["TEST"] = False
            if self.device_boots_server():
                self.show_startup_notice()
            errorstate, process = self.stemlabcontrol.sdrserverstart(self.m["sdr_configparams"])
            # This 5s pause gives a real SDR server (e.g. STEMLAB) time to
            # boot after sdrserverstart(). Devices connected directly via
            # USB (e.g. fl2k) don't start a server at all -- sdrserverstart()
            # is a no-op for them -- so the wait serves no purpose there.
            if self.device_boots_server():
                time.sleep(5)
            #stdout, stderr = process.communicate()
            #print(stderr.decode())
            if errorstate: #TODO TODO TODO: errorhandling: generate errormsg in function instead of True/False
                #self.SigRelay.emit("cexex_playrec",["reset_GUI",0]) #TODO remove after tests
                self.SigRelay.emit("cexex_playrec",["reset_playerbuttongroup",0])
                #errorstate = True
                value = "SDR Server could not be started, please check if STEMLAB is connected correctly."
                return(errorstate,value)
            self.logger.info(f'play_manager configparams: {self.m["sdr_configparams"]}')
            if self.stemlabcontrol.config_socket(self.m["sdr_configparams"]): #TODO TODO TODO: better errorhandling and messaging with errorstate, value and errorhandler
                self.logger.info("config_socket now activated in play_manager")
                errorstate,value = self.play_tstarter() 
            else:
                errorstate = True  #TODO TODO TODO: better errorhandling and messaging with errorstate, value and errorhandler
                value = "Cannot configure SDR socket. Please check your STEMLAB connection."
            self.st = self.et
            self.et = time.time()
            self.logger.debug(f"999 playrec play manager timing segment etime: {self.et-self.st} s: PRW SUBsegment 3A: play_tstarter start actually called")

        else:
            self.m["sdr_configparams"]["TEST"] = True
            ################TODO TODO TODO: for test only, remove later
            #self.stemlabcontrol.config_socket(self.m["sdr_configparams"])
            ############################################################
            errorstate,value = self.play_tstarter()
                #return(errorstate,value)
            # if not self.play_tstarter():
            #     return False
    ######################  END: change for general devicedrivers
        self.st = self.et
        self.et = time.time()
        self.logger.debug(f"999 playrec play manager timing segment etime: {self.et-self.st} s: PRW segment : playrecworker started")


        self.logger.info("stemlabcontrols activated")
        # errorstate = True
        # value = "dummy error for testing"
        
        self.SigRelay.emit("cexex_playrec",["listhighlighter",0])
        return(errorstate,value)

    def device_boots_server(self):
        """True if starting the device means starting a server that needs time to boot
        (STEMLAB). False for USB devices and for network devices that are always on:
        their identify() dict says so with "server_boot": False (smisdr_iq, smisdr_raw).
        Without that key the former behaviour applies: everything but USB boots a server."""
        dev = self.m["device_ID_dict"]
        return bool(dev.get("server_boot", dev.get("connection_type") != "USB"))

    def errorhandler(self,value):
        """handles errors when methods return errormessages on errorstate == True
        (1) displays errormessage conveyed in 'value' and writes error to logfile
        (2) if 'value' contains the keyword 'ERRORSP' at the initial position, some special actions are performed

        :param value: error description which is to be displayed in the errormessage
        :type value: str
        """
        self.logger.error(str(value))
        self.hide_startup_notice()
        self.m["playthreadActive"] = False
        self.relay_playstate()
        try: 
            if value.find("ERRORSSP") == 0:
                #do something special here:
                #
                #
                self.logger.error(str(value[7:]))
                auxi.standard_errorbox(str(value[7:]))
                self.cb_Butt_STOP()
            else:
                self.logger.error(str(value))
                auxi.standard_errorbox(str(value))
                self.cb_Butt_STOP()
        except:
            if str(value) == "None":
                value = "unknown error, maybe the internet connection was required and could not be established. Please check."
            auxi.standard_errorbox(str(value))
            self.logger.error(str(value))
            self.cb_Butt_STOP()

    def stemlabcontrol_data_handler(self, data):
        """handler for data signals from stemlabcontrol class
        handles data received from the STEMLAB sdr server
        :param data: data received from the STEMLAB sdr server
        :type data: dict
        """
        print(f"stemlabcontrol_data_handler, content of data: {data}")
        self.m["sdr_configparams"]["SDR_control_returns"] = data
        pass


    def play_tstarter(self):
        """_start playback via data stream to STEMLAB sdr server
        starts thread 'playthread' for data streaming to the STEMLAB
        instantiates thread worker method
        initializes signalling_

        : Signals handled :
        - SigFinished: emitted by: thread worker on end of stream thread termination, activate slot function for Stop button
        - thread.finished:thread termination
        - thread.started: start worker method streaming loop
        - SigIncrementCurTime: emitted by thread worker every second
                increment playtime counter by 1 second
        - SigError(errorstring): emitted by thread worker on error, invokes errormessager

        :return: _False if error, True on succes_
        :rtype: _Boolean_
        """        
        #self.st = time.time()
        self.st = self.et
        self.et = time.time()
        self.logger.debug(f"999 playrec tworker segment etime: {self.et-self.st} s: TWKR segment 0: tstarter reached")

        errorstate = False
        value = ""
        device_ID_dict =self.stemlabcontrol.identify()
        device_ID_dict ["resolutions"]
        #print("file opened in playloop thread starter")
        
        if self.m["wavheader"]['nBitsPerSample'] in device_ID_dict ["resolutions"]:
        #if self.m["wavheader"]['nBitsPerSample'] == 16 or self.m["wavheader"]['nBitsPerSample'] == 24 or self.m["wavheader"]['nBitsPerSample'] == 32:
            if self.m["wavheader"]['nBitsPerSample'] == 24:
                auxi.standard_infobox("In 24 bit mode the volume control probably does not work !")
            #TODO: Anpassen an andere Fileformate, Einbau von Positionen 
        # elif self.m["wavheader"]['nBitsPerSample'] == 8: #TODO TODO: specify supported bitdepth in driver specification
        #     print("8 bit file, cannot be played with stemlab")
        else:
            #auxi.standard_errorbox("dataformat not supported, only 16, 24 and 32 bits per sample are possible")
            errorstate = True
            value = f"dataformat not supported, only {device_ID_dict ['resolutions']} bits per sample are possible"
            return(errorstate,value)
        self.m["timescaler"] = self.m["wavheader"]['nSamplesPerSec']*self.m["wavheader"]['nBlockAlign']
        #TODO TODO TODO: generate list of playlengths in case of nextfile-chain !
        if not self.m["modulator"]:
            # from the true file size, not from the header (see data_bytes_available)
            self.m["playlength"] = playlength_seconds(self.m)
        else:
            self.m["playlength"] = 1e6

        #self.m["playlength"] = self.m["wavheader"]['filesize']/self.m["wavheader"]['nAvgBytesPerSec'] #TODO test OLD: before 22-12-2024
        self.playthread = QThread()
######################  TODO: change for general devicedrivers
# instead of self.stemlabcontrol --> self.SDRcontrol
# instead of class playrec_worker --> class cohi_playrecworker
        #TODO TODO TODO: check ob diese Implementierung nun die stemlab-Workerfunktionen richtig bedient
        #self.playrec_tworker = playrec_worker(self.stemlabcontrol)

        watchdogflag = False
        self.playrec_tworker = getattr(self.m["imported_device_modules"][self.m["currentSDRindex"]],'playrec_worker')(self.stemlabcontrol)
        
        # connect relay signals between SDRcontrol and playrecworker
        if hasattr(self.stemlabcontrol, 'SigRelay') and callable(getattr(self.playrec_tworker, 'dialog_handler')):
            self.stemlabcontrol.SigRelay.connect(self.playrec_tworker.dialog_handler)
            try:
                if callable(getattr(self.stemlabcontrol, 'handle_workerfinished')):
                    self.playrec_tworker.SigFinished.connect(self.stemlabcontrol.handle_workerfinished)
            except:
                pass
                #print("handle_workerfinished not callable, no action")
        else:
            #print("no Sigrelay in playrec-->play_tstarter: stemlabcontrol: handle_workerfinished not callable, no action taken")
            if ("watchdog" in device_ID_dict.keys()) and False: ###TODO TODO TODO: for activating watchdog functionality replace False --> True
                #start watchdog and process deadlock surveillance
                ###TODO TODO TODO: check and TEST, activate call of RP_shutdown substitute method for watchdog reser in stemlabcontrol
                # remove comment after tests 08-12-2025
                sdrcont_timercmd = ["watchdog_increment", self.playrec_tworker]
                try: #connect timertick to watchdog clock of stemlabcontrol
                    self.SigTimertick.connect(lambda: self.stemlabcontrol.RPShutdown(sdrcont_timercmd))
                except:
                    pass
                sdrcont_argument = ["watchdog_reset", self.playrec_tworker] # TEST remove comment after tests 08-12-2025
                try:  # connect watchdog reset to 'alife'-signal from playrec_tworker
                    self.playrec_tworker.SigIncrementCurTime.connect(           
                                                lambda: self.stemlabcontrol.RPShutdown(sdrcont_argument))  # TEST remove comment after tests 08-12-2025
                except:
                    pass
                #start watchdog
                watchdogflag = True    
            #####this is a patch for handling special exceptions of a driver, e.g. fl2k when disconnecting device during operation
            # the method self.stemlabcontrol.RPShutdown is re-used, because it is thought not to be 
            # required in future drivers


######################  END: change for general devicedrivers
        self.st = self.et
        self.et = time.time()
        self.logger.debug(f"999 playrec tworker segment etime: {self.et-self.st} s: TWKR segment 1: setup thread")

        self.playrec_tworker.moveToThread(self.playthread)
        self.playrec_tworker.set_timescaler(self.m["timescaler"])
        self.playrec_tworker.set_TEST(self.m["TEST"])
        self.playrec_tworker.set_pause(False)
        #self.playrec_tworker.set_modality(self.m["modality"])
        self.playrec_tworker.set_gain(self.m["gain"])
        if hasattr(self.playrec_tworker, "set_audio_mix_db"):   # not all drivers have an audio overlay
            self.playrec_tworker.set_audio_mix_db(
                self.m["mixer_db"] if self.m["modulator_type"] == "band_and_audio" else 0)
        ################## TODO CHECK: was changed for general devicedrivers
        #self.m["sdr_configparams"]["QMAINWINDOWparent"] = self.m["QTMAINWINDOWparent"]

        #self.m["sdr_configparams"].append({"ifreq":self.m["ifreq"], "irate":self.m["irate"],"rates": self.m["rates"], "icorr":self.m["icorr"],"HostAddress":self.m["HostAddress"], "LO_offset":self.m["LO_offset"]})
        self.playrec_tworker.set_configparameters(self.m["sdr_configparams"]) # = {"ifreq":self.m["ifreq"], "irate":self.m["irate"],"rates": self.m["rates"], "icorr":self.m["icorr"],"HostAddress":self.m["HostAddress"], "LO_offset":self.m["LO_offset"]}
        self.logger.debug("set tworker gain to: %f",self.m["gain"])
        #print(f"gain: {self.m['gain']}")
        format = [self.m["wavheader"]["wFormatTag"], self.m["wavheader"]['nBlockAlign'], self.m["wavheader"]['nBitsPerSample']]
        self.playrec_tworker.set_formattag(format)
        
        #self.prfilehandle = self.playrec_tworker.get_fileHandle() #TODO CHECK IF REQUIRED test output, no special other function
        if self.m["modality"] == "play": #TODO: activate
            # if not self.TESTFILELISTCONTINUOUS: # This is obsolete , test after 22-08-2026
            #     self.playrec_tworker.set_filename(self.m["f1"])
            #     self.playthread.started.connect(self.playrec_tworker.play_loop16)
            # else:
            self.playrec_tworker.set_filename(self.contingent_file_list)
            self.playthread.started.connect(self.playrec_tworker.play_loop_filelist) #TODO TODO TODO TODO: activate for nextfile list
        else:
            self.playrec_tworker.set_filename(self.m["f1"])
            self.playthread.started.connect(self.playrec_tworker.rec_loop)

        self.playrec_tworker.SigFinished.connect(self.EOF_manager)
        self.playrec_tworker.SigInfomessage.connect(self.infosigmanager)
        self.playrec_tworker.SigFinished.connect(self.recloopmanager)
        self.playrec_tworker.SigError.connect(self.errorsigmanager)
        self.playrec_tworker.SigNextfile.connect(self.nextfilemanager) #?? ever used ? TODO check and remove if not required
        self.SigEOFStart.connect(self.EOF_manager) #?? ever used ? TODO check and remove if not required
        self.playrec_tworker.SigFinished.connect(self.playrec_tworker.deleteLater)
        if watchdogflag:
            # stop watchdog
            sdrcont_argument = ["watchdog_stop", self.playrec_tworker] ############TODO TODO TODO Check and test after 08-12-2025
            try:
                self.playrec_tworker.SigFinished.connect(lambda: self.stemlabcontrol.RPShutdown(sdrcont_argument)) ############TODO TODO TODO Check and test after 08-12-2025
            except:
                pass
        self.playthread.finished.connect(self.playthread.deleteLater)
        self.playrec_tworker.SigIncrementCurTime.connect(
                                                lambda: self.SigRelay.emit("cexex_playrec",["updatecurtime",1]))
        #self.SigRelay.emit("cexex_playrec",["updatecurtime",1])
        self.playrec_tworker.SigIncrementCurTime.connect(lambda: self.SigRelay.emit("cexex_playrec",["showRFdata",0]))
        self.playrec_tworker.SigIncrementCurTime.connect(self.hide_startup_notice)
        if self.m["modality"] == "rec":        
            self.playrec_tworker.SigBufferOverflow.connect(
                                         lambda: self.SigRelay.emit("cexex_playrec",["indicate_bufoverflow",0])) #TODO reactivate
        self.playthread.start()
        self.st = self.et
        self.et = time.time()
        self.logger.debug(f"999 playrec tworker segment etime: {self.et-self.st} s: TWKR segment 2: thread started")

        if self.playthread.isRunning():
            self.m["playthreadActive"] = True
            self.relay_playstate()
            self.arm_startup_notice()
            self.logger.info("playthread started in playthread_threadstarter = play_tstarter() (threadstarter)")
            # TODO replace playthreadflag by not self.playthread.isFinished()
            errorstate = False
            value = ""
            if watchdogflag:
                # start watchdog
                sdrcont_argument = ["watchdog_start", self.playrec_tworker] ############TODO TODO TODO NEW
                errorstate, value = self.stemlabcontrol.RPShutdown(sdrcont_argument) ############TODO TODO TODO NEW

        else:
            #auxi.standard_errorbox("STEMLAB data transfer thread could not be started")
            errorstate = True
            value = "STEMLAB data transfer thread could not be started, please check if STEMLAB is connected correctly"

        self.st = self.et
        self.et = time.time()
        self.logger.debug(f"999 playrec tworker segment etime: {self.et-self.st} s: TWKR segment 4: tstarter job accomplished")

        return(errorstate,value)

    def nextfilemanager(self,filename):
        """sets parameters for the currently opened file in list of files played by tworker in case of liwt in nextfile chain
            reads new wavheader
            resets the time updater via signalling

        :param filename: name of the currently opened file
        :type filename: str
        """
        self.m["f1"] = filename
        self.m["wavheader"] = WAVheader_tools.get_sdruno_header(self,self.m["f1"])
        self.SigRelay.emit("cexex_playrec",["updatecurtime",0])
        self.SigRelay.emit("cexex_playrec",["showFilename", filename])
        self.m["Reset_AGC"] = True
        

    def infosigmanager(self,message):
        self.hide_startup_notice()
        auxi.standard_infobox(message)
        print(message)

    def errorsigmanager(self,message):
        self.hide_startup_notice()
        auxi.standard_errorbox(message)
        if platform.system() == "Windows" and ("fl2k" in message.lower() or "dongle" in message.lower()):
            self.fl2k_driver_check()

    def fl2k_driver_check(self):
        """Windows: if an FL2K dongle is plugged in but has no WinUSB driver, offer to start Zadig
        (once per session)"""
        if getattr(self, "_fl2k_driver_checked", False):
            return
        self._fl2k_driver_checked = True
        try:
            import cohi_setup
            if cohi_setup.windows_fl2k_driver_state() != "missing":
                return
            if self.query("The FL2K dongle is connected but has no WinUSB driver. \n \n"
                          "Start Zadig now to install the driver ? \n \n" + cohi_setup.ZADIG_HINT):
                cohi_setup.launch_zadig(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        except Exception as e:
            self.logger.error(f"fl2k driver check / Zadig failed: {e}")

    def recordingsequence(self,expected_seconds, next_file=False):
        """handle recordig of a file:
        (1) check for sufficient diskspace

        :param expected_seconds: expected duration of the recording in seconds
        :type expected_seconds: int
        :param next_file: True for the next file of a recording > 2 GB (recloopmanager):
            no startup notice, the SDR server is already running
        :type next_file: bool
        """
        #CHECK FOR SUFFICIENT DISK SPACE ON VOLUME
        errorstate = False
        value = ""
        self.rec_next_file = next_file        # also suppresses the delayed notice (arm_startup_notice)
        self.stemlabcontrol.SigError.connect(self.stemlabcontrol_errorhandler)
        expected_filesize = expected_seconds * self.m["irate"] * self.RecBitsPerSample/4 #2**31
        #TODO TODO TODO: not correct !
        errorstate, value = self.checkdiskspace(expected_filesize, self.m["recording_path"])
        if errorstate:
            return(errorstate,value)
        ovwrt_flag = False
        WAVheader_tools.write_sdruno_header(self,self.m["f1"],self.m["wavheader"],ovwrt_flag) ##TODO TODO TODO Linux conf: self.m["f1"],self.m["wavheader"] must be in Windows format
        self.m["sdr_configparams"] = {"ifreq":self.m["ifreq"], "irate":self.m["irate"],
                    "rates": self.m["rates"], "icorr":self.m["icorr"],
                    "HostAddress":self.m["HostAddress"], "LO_offset":self.m["LO_offset"]}
        if self.m["TEST"] is False and next_file and getattr(self.stemlabcontrol, "data_sock", None) is not None:
            # next file of a recording > 2 GB: the SDR server keeps running and the data socket
            # stays connected, only a new worker writes into the new file. Restarting the server
            # via ssh and reconnecting here made the following file receive only a fraction of
            # the data (2 GB took 25 min instead of 7 min at 1250 kS/s)
            errorstate, value = self.play_tstarter()
            if errorstate:
                return(errorstate, value)
        elif self.m["TEST"] is False:
            if self.m["device_ID_dict"].get("connection_type") != "USB" and not next_file:
                self.show_startup_notice()
            if not self.stemlabcontrol.sdrserverstart(self.m["sdr_configparams"]):
                self.cb_Butt_STOP()
                errorstate = False
                value = ""
                return(errorstate, value)
            errorstate, value = self.stemlabcontrol.set_rec()
            if errorstate:
                return(errorstate, value)
            # configparams = {"ifreq":self.m["ifreq"], "irate":self.m["irate"],
            #         "rates": self.m["rates"], "icorr":self.m["icorr"],
            #         "HostAddress":self.m["HostAddress"], "LO_offset":self.m["LO_offset"]}
            if self.stemlabcontrol.config_socket(self.m["sdr_configparams"]):
                errorstate,value = self.play_tstarter()
                if errorstate:
                    return(errorstate, value)
            else:
                errorstate = True
                value = "Cannot configure STEMLAB socket, please check the connection to STEMLAB."
                return(errorstate, value)
        else:
            errorstate,value = self.play_tstarter()
            if errorstate:
                return(errorstate, value)
        self.m["recstate"] = True
        self.m["stopstate"] = False
        return(errorstate, value)

    def checkdiskspace(self,expected_filesize, _dir): #TODO: transfer to auxiliary module 
        """check if free diskspace is sufficient for writing expeczed_filesize bytes on directory _dir
        :param: expected_filesize
        :type: int
        :param: _dir
        :type: str
        ...
        :raises: none
        ...
        :return: True if enough space, False else
        :rtype: Boolean
        """
        errorstate = False
        value = ""
        total, used, free = shutil.disk_usage(_dir)
        if free < expected_filesize:
            #print(f"not enough diskspace for this process, please free at least {expected_filesize - free} bytes")
            #auxi.standard_errorbox(f"not enough diskspace for this process, please free at least {expected_filesize - free} bytes")
            errorstate = True
            value = f"not enough diskspace for this process, please free at least {expected_filesize - free} bytes"
        return(errorstate, value)


    def generate_recfilename(self):
        """generate filename for recording file from:
        recording_path/cohiwizard_datestring_Ttimestring_LOfrequency.dat
        :return: False if STEMLAB socket cannot be started
                 False if playback thread cannot be started 
        :rtype: Boolean
        """
        try:
            dt_now = datetime.now()
            dt_now = dt_now.astimezone(pytz.utc)

            filenamestem = "cohiwizard_" + dt_now.strftime('%Y%m%d') +"_" + dt_now.strftime('%H%M%S')  +"Z"
            filenamestem += "_" + str(int(self.m["ifreq"]/1000)) + "kHz.wav"
            filepath = os.path.join(self.m["recording_path"],filenamestem)

            # self.m["f1"] = self.m["recording_path"] + "/cohiwizard_" + dt_now.strftime('%Y%m%d') +"_" + dt_now.strftime('%H%M%S')  +"Z"
            # self.m["f1"] += "_" + str(int(self.m["ifreq"]/1000)) + "kHz.wav"
            #self.RecBitsPerSample
            creation_date = datetime.now()
            creation_date = creation_date.astimezone(pytz.utc)
            self.playrec_tworker = getattr(self.m["imported_device_modules"][self.m["currentSDRindex"]],'playrec_worker')(self.stemlabcontrol)

            #self.DATABLOCKSIZE = playrec_worker(self).DATABLOCKSIZE
            self.DATABLOCKSIZE = self.playrec_tworker.DATABLOCKSIZE
            #calculate expected filesize
            filesize = int(2*self.DATABLOCKSIZE*(2**31//(self.DATABLOCKSIZE*2)))
            self.m["wavheader"] = WAVheader_tools.basic_wavheader(self,self.m["icorr"],self.m["irate"],self.m["ifreq"],self.RecBitsPerSample,filesize,creation_date)
            self.m["wavheader"]["starttime"] = [creation_date.year, creation_date.month, 0, creation_date.day, creation_date.hour, creation_date.minute, creation_date.second, int(creation_date.microsecond/1000)]  
            self.m["wavheader"]["starttime_dt"] = creation_date
            errorstate = False
            value = filepath
        except:
            errorstate = True
            value = "Unknown error, cannot generate output filename, procedure is being aborted."
        return(errorstate, value)
        
    def recloopmanager(self):
        #print("playrec recloop next loop")
        if self.m["modality"] == "play":
            return
        prfilehandle = self.playrec_tworker.get_fileHandle()
        if prfilehandle is not None and not prfilehandle.closed:
            prfilehandle.close()
        self.playthread.quit()
        self.playthread.wait()
        #time.sleep(0.1)
        self.SigRelay.emit("cm_all_",["fileopened",False])   ####TODO geht nicht
        if self.m["stopstate"]:
            self.logger.info("EOF-manager: player has been stopped")
            # recording thread has finished (wait() above); without this reset
            # playthreadActive stayed True after every recording
            self.m["playthreadActive"] = False
            self.relay_playstate()
            file_stats = os.stat(self.m["f1"])
            self.m["wavheader"]['filesize'] = file_stats.st_size
            self.m["wavheader"]['data_nChunkSize'] = self.m["wavheader"]['filesize'] - 208
        spt = datetime.now()
        spt = spt.astimezone(pytz.utc)
        self.m["wavheader"]['stoptime_dt'] = spt
        self.m["wavheader"]['stoptime'] = [spt.year, spt.month, 0, spt.day, spt.hour, spt.minute, spt.second, int(spt.microsecond/1000)] 
        self.m["ovwrt_flag"] = True
        WAVheader_tools.write_sdruno_header(self,self.m["f1"],self.m["wavheader"],self.m["ovwrt_flag"]) ##TODO TODO TODO Linux conf: self.m["f1"],self.m["wavheader"] must be in Windows format
        if not self.m["stopstate"]:
            f1old = self.m["f1"]
            wavheader_old = self.m["wavheader"]
            #print("fire up next recloop #########################")
            self.logger.debug("playrec recloopmanager fire up next recloop ")
            errorstate, value = self.generate_recfilename()
            if errorstate:
                self.errorhandler(value)
            else:
                self.m["f1"] = value
            #wavheader_old['nextfilename'] = self.m["f1"]
            wavheader_old['nextfilename'] = Path(self.m["f1"]).name
            WAVheader_tools.write_sdruno_header(self,f1old,wavheader_old,self.m["ovwrt_flag"]) ##TODO TODO TODO Linux conf: self.m["f1"],self.m["wavheader"] must be in Windows format
            errorstate, value = self.recordingsequence(self.m["expected_seconds"], next_file=True)
            if errorstate:
                self.errorhandler(value)

    def iqfile_keep_loaded(self):
        """True if f1 is a real IQ file that stays loaded after STOP/EOF.
        The synthesizer dummy 'no_file.dat' is never kept.
        """
        _f1 = self.m.get("f1", "")
        if self.m.get("modality") == "rec":
            # f1 is the file just recorded, not an opened IQ file (header and my_filename
            # are not set up for playback); modality returns to "play" when a file is opened
            return False
        return bool(_f1) and _f1 != "no_file.dat" and os.path.isfile(_f1)

    def relay_playstate(self):
        """relays playthreadActive and whether a recording is running to all
        modules; playrec_c.SigRelay only reaches playrec_v, which forwards it
        """
        self.SigRelay.emit("cexex_playrec",["relay_playstate",0])

    def EOF_manager(self):
        """_target of SigFinished from playloop. If signal is received, a decision is made whether 
            to stop the player completely, 
            continue with next file if 'nextfile' in wavheader exists
            continue restarting the same file as long as in endless mode_

        :param : none
        :type : none
        '''
        :raises [ErrorType]: [ErrorDescription]
        '''
        :return:
        :rtype:
        """ 
        if self.m["modality"] == "rec":
            return
        #TODO: check why this sequence incl file close needs to be outside the playthred worker; causes some problems
        
        #prfilehandle = self.playrec_tworker.get_fileHandle() ###TODO TODO TODO: obsolete, file is closed by tworker
        self.hide_startup_notice()
        self.playthread.quit()
        self.playthread.wait()
        time.sleep(0.05)
        # The thread is now confirmed to have actually finished (wait()
        # returned), so it's safe to let a new Start create a fresh
        # self.playthread/self.playrec_tworker. Previously
        # reset_playerbuttongroup() cleared playthreadActive synchronously
        # inside cb_Butt_STOP(), well before the old worker/native device
        # teardown was actually done -- a fast re-Start could then
        # overwrite self.playthread with a new QThread while this handler
        # (running for the OLD session's SigFinished) was still using it,
        # and/or race the old device's still-in-progress native close.
        self.m["playthreadActive"] = False
        self.relay_playstate()
        #prfilehandle.close() ###TODO TODO TODO: obsolete, file is closed by tworker
        # Do not unload a real IQ file here: this runs asynchronously after
        # STOP, i.e. after reset_playerbuttongroup() has already kept the
        # file loaded; an unconditional False made the next Play fail once.
        self.m["fileopened"] = self.iqfile_keep_loaded()
        #self.SigRelay.emit("cm_all_",["fileopened",False]) ####TODO geht nicht
        self.m["wavheader"]['nextfilename'] = self.m["wavheader"]['nextfilename'].rstrip() ###TODO TODO TODO: obsolete, file is closed by tworker
        if self.m["stopstate"] == True:
            self.logger.info("EOF-manager: player has been stopped")
            time.sleep(0.5)
            return
        
        if self.m["Buttloop_pressed"]:
            time.sleep(0.1)
            #("restart same file in endless loop")
            self.logger.debug("restart same file in endless loop")
            #no next file, but endless mode active, replay current system_state["f1"]
            errorstate,value = self.play_tstarter()
            if errorstate:
                self.errorhandler(value)
            time.sleep(0.1)
            self.logger.info("playthread active: %s", self.m["playthreadActive"])
            self.m["fileopened"] = True
            self.SigRelay.emit("cm_all_",["fileopened",True])####TODO geht nicht
            self.SigRelay.emit("cexex_playrec",["updatecurtime",0])
        elif self.m["playlist_len"] > 0:
            if self.m["playlist_ix"] == 0:
                self.SigRelay.emit("cexex_playrec",["listhighlighter",self.m["playlist_ix"]])
                self.m["playlist_ix"] += 1 #TODO: aktuell Hack, um bei erstem File keine Doppelabspielung zu triggern
            if self.m["playlist_ix"] < self.m["playlist_len"]: #TODO check if indexing is correct
                self.m["playthreadActive"] = False
                self.relay_playstate()
                self.SigRelay.emit("cexex_playrec",["listhighlighter",self.m["playlist_ix"]])
                self.logger.debug("EOF manager: playlist index: %i", self.m['playlist_ix'])
                self.logger.info("fetch next list file")
                Formatcheck_False = True
                while Formatcheck_False:
                    item_valid = False
                    while (not item_valid) and (self.m["playlist_ix"] < self.m["playlist_len"]):
                        item = self.m["playlist"][self.m["playlist_ix"]]
                        self.m["my_filename"] = item
                        self.m["f1"] = self.m["my_dirname"] + '/' + item 
                        #self.SigRelay.emit("cm_all_",["f1",self.m["my_dirname"] + '/' + item]) #TODO: geht nicht
                        self.logger.info("EOF manager file in loop: %s", self.m["f1"])
                        self.logger.debug("EOF manager file in loop: %s , index: %i", item, self.m["playlist_ix"])
                        self.m["wavheader"] = WAVheader_tools.get_sdruno_header(self,self.m["f1"])

                        self.m["wavheader"]['nextfilename'] = self.m["wavheader"]['nextfilename'].rstrip("\x00")
                        self.m["wavheader"]['nextfilename'] = self.m["wavheader"]['nextfilename'].rstrip()
                        #self.SigRelay.emit("cm_all_",["wavheader",self.m["wavheader"]])#TODO: geht nicht
                        #self.SigRelay.emit("cm_all_",["my_filename",self.m["my_filename"]])#TODO: geht nicht
                        ####TODO: maybe the following is obsolete:
                        #self.SigRelay.emit("cm_all_",["fileopened",True])#TODO: geht nicht
                        self.SigRelay.emit("cexex_all_",["updateGUIelements",0])

                        item_valid = True
                        if not self.m["wavheader"]:
                            self.logger.warning("EOF_manager: wrong wav file, skip to next listentry")
                            self.m["playlist_ix"] += 1
                            item_valid = False

                    if not (self.m["playlist_ix"] < self.m["playlist_len"]):
                        self.m["playlist_ix"] = 0
                        self.logger.info("EOF_manager: end of list, stop player")
                        time.sleep(0.5)
                        self.SigRelay.emit("cexex_playrec",["updatecurtime",0])
                        self.cb_Butt_STOP()
                        self.SigRelay.emit("cexex_playrec",["reset_GUI",0]) #TODO remove after tests
                        self.SigRelay.emit("cexex_playrec",["reset_playerbuttongroup",0])
                        return()
                    self.m["readoffset"] = self.m["wavheader"].get('data_offset', 216)
                    self.m["playlist_ix"] += 1                #TODO: self.m Eintragung von icorr etc erfolgt an mehreren STellen, fileopen, extract dat header und hier. Könnte an einer Stelle passieren, immer, sobald ein wav-header extrahiert wird
                    self.m["ifreq"] = self.m["wavheader"]['centerfreq'] + self.m["LO_offset"]
                    self.m["irate"] = self.m["wavheader"]['nSamplesPerSec']
                    self.m["icorr"] = 0
                    self.m["timescaler"] = self.m["wavheader"]['nSamplesPerSec']*self.m["wavheader"]['nBlockAlign']
                    self.logger.debug("EOF manager new wavheader: %i", self.m["wavheader"]["nSamplesPerSec"])
                    #TODO: write new header to wav editor is this necessary ?
                    #TODO TODO TODO TODO: check for correct SDR-settings already during buildup fo the playlist
                    errorstate, value = self.checkSTEMLABrates()
                    Formatcheck_False = False
                    if errorstate:
                        Formatcheck_False = True
                        #self.errorhandler(value)
                        print(f"invalid STEMLABRATES, skip file in list: {self.m['f1']}")
                    self.SigRelay.emit("cexex_playrec",["listhighlighter",self.m["playlist_ix"]])
                    time.sleep(0.1)
                
                #TODO: rplace by os.path.join:
                self.m["my_filename"], self.m["ext"] = os.path.splitext(os.path.basename(self.m["f1"]))
                self.logger.debug("EOF manager new file before playing: %s", self.m["my_filename"])
                if not self.m["TEST"]:
                    self.stemlabcontrol.sdrserverstop()
                    self.logger.info("EOF manager start play_manager")
                errorstatus, value = self.play_manager()
                if errorstatus:
                    self.errorhandler(value)
                self.m["fileopened"] = True
                self.SigRelay.emit("cm_all_",["fileopened",True])
                self.SigRelay.emit("cexex_all_",["updateGUIelements",0])
                time.sleep(0.5) #necessary because otherwise file may not yet have been opened by playloopworker and then updatecurtime crashes because of invalid filehandel 
                #may be solved by updatecurtime not accessing the filehandle returned from playworker but directly from self.m["f1"]
                #self.updatecurtime(0) #TODO: true datetime from record
                self.SigRelay.emit("cexex_playrec",["updatecurtime",0])
            else:
                #reset playlist_ix
                self.m["playlist_ix"] = 0
                self.logger.info("EOF_manager: stop player")
                time.sleep(0.5)
                self.SigRelay.emit("cexex_playrec",["updatecurtime",0])
                self.cb_Butt_STOP()
                #self.SigRelay.emit("cexex_playrec",["reset_GUI",0]) #TODO remove after tests
                self.SigRelay.emit("cexex_playrec",["reset_playerbuttongroup",0])
        else:
            #no next file,no endless loop --> stop player
            #print("stop player")
            self.logger.info("EOF_manager: stop player 2")
            time.sleep(0.5)
            self.cb_Butt_STOP()
            ##TODO: introduce separate stop_manager

    def cb_Butt_STOP(self):
        """
        Callback function for Stop Button; 
        sets stopstate flag True
        stops playrec_thread
        stops sdrserver if running --> stops data streaming to STEMLAB sdr server
        resets all player buttons to initial state
        set all tabs which 
        :raises [none]: [none]
        :return: none
        :rtype: none
        """        
        #TODO: activate for player
        #print("STOP PRESSED R")
        self.hide_startup_notice()
        self.m["stopstate"] = True
        self.m["recstate"] = False
        self.m["pausestate"] =False
        if self.m["playthreadActive"] is False:
            self.m["fileopened"] = False ###CHECK
            self.SigRelay.emit("cm_all_",["fileopened",False]) #TODO: funktioniert nicht
        else:
            self.playrec_tworker.stop_loop()
        if self.m["TEST"] is False:
            self.stemlabcontrol.sdrserverstop()
        self.SigRelay.emit("cexex_playrec",["updatecurtime",0])
        self.SigRelay.emit("cexex_playrec",["reset_playerbuttongroup",0])
        #self.SigRelay.emit("cexex_all_",["reset_GUI",0]) #TODO: probably doesnt work
        self.SigRelay.emit("cexex_playrec",["reset_GUI",0])
        #TODO TODO TODO: activate other tabs
        self.SigActivateOtherTabs.emit("Player","activate",[])

    def jump_1_byte(self):             #increment current time in playtime window and update statusbar
        """
        _increments file reading position by +1 byte for manually correcting for sample jumps 
        which deviate from integer multiples of sample size (4, 8); possible needs to be repeated several times
        this is an emergency method for exceptional usecases and not for regular operation
        if self.modality == "play":
            - update position slider
            - set file read pointer to new position, |if increment| > 1
        :param : none
        :type : int
        '''
        :raises [ErrorType]: [ErrorDescription]
        '''
        :return: True/False on successful/unsuccesful operation
        :rtype: bool
        """ 
        self.logger.debug("tracking: jump 1 byte")
        if self.m["modality"] == 'play' and not self.m["pausestate"]:
            if self.m["fileopened"]:
                self.prfilehandle = self.playrec_tworker.get_fileHandle()
                self.prfilehandle.seek(1,1) #TODO: ##OPTION from current position## 0 oder 1 ?
        # TODO: not yet safe, because increment may happen beyond EOF, check for EOF
                

    def jump_to_position_c(self):
        """
        :param : none
        :type : none
        '''
        :raises [ErrorType]: [ErrorDescription]
        '''
        :return: none
        :rtype: none
        """ 
        self.logger.debug("jumptoposition reached")
        ####################################################################
        #sbposition = self.ui.ScrollBar_playtime.value() #TODO: already in updatecurtime(...)        
        #ERSETZE DURCH: ####################################################
        sbposition = self.m["playprogress"]
        ####################################################################
        self.m["curtime"] = int(np.floor(sbposition/1000*self.m["playlength"]))  # seconds
        timestr = str(self.m["wavheader"]['starttime_dt'] + ndatetime.timedelta(seconds=self.m["curtime"]))
        self.SigRelay.emit("cexex_playrec",["setplaytimedisplay",timestr])
        position_raw = self.m["curtime"]*self.m["timescaler"]  #timescaler = bytes per second
        # absolute file position: start of the data chunk + whole sample frames
        position = data_file_position(self.m, position_raw)
        if self.m["fileopened"] is True:
            self.logger.debug("jumptoposition reached")
            self.logger.debug("system_state['fileopened']: %s",self.m["fileopened"])
            self.prfilehandle = self.playrec_tworker.get_fileHandle()
            self.prfilehandle.seek(int(position), 0) #TODO: Anpassen an andere Fileformate
        #calculate corresponding position in the record file; value = 216 : 1000
        #jump to the targeted position with integer multiple of wavheader["nBitsPerSample"]/4

    def LO_bias_checkbounds(self):
        """ Purpose: checks if LO bias setting is within valid bounds; 
        :param [ParamName]: none
        :type [ParamName]: none
        :raises none
        :return: True if successful, otherwise False
        :rtype: Boolean
        """
        # LO_offset is already updated from the GUI by the view
        # (update_LO_bias at the start of Play); the caller resets the
        # player button group on False, so no STOP here (it would unload
        # the file while no playback is active)
        eff_ifreq = self.m["wavheader"]["centerfreq"] + self.m["LO_offset"]
        if (eff_ifreq <= 0):
            auxi.standard_errorbox("invalid negative center frequency offset, magnitude greater than LO frequency of the record, please correct value")
            self.SigRelay.emit("cexex_playrec",["resetLObias",0])
            return False
        if (eff_ifreq > 60000000):
            auxi.standard_errorbox("invalid  center frequency offset, sum of record LO and offset must be < 60000 kHz, please correct value")
            self.SigRelay.emit("cexex_playrec",["resetLObias",0])
            return False
        return True


class playrec_v(QObject):
    """_view methods for resampling module
    TODO: gui.wavheader --> something less general ?
    """
    __slots__ = ["viewvars"]

    SigCancel = pyqtSignal()    # TODO: not used so far
    #SigUpdateGUI = pyqtSignal(object) # TODO: remove after checks
    SigSyncGUIUpdatelist = pyqtSignal(object)
    SigGUIReset =pyqtSignal()
    SigRelay = pyqtSignal(str,object)
    SigActivateOtherTabs = pyqtSignal(str,str,object)

    def __init__(self, gui, playrec_c, playrec_m):
        super().__init__()

        self.m = playrec_m.mdl
        self.DATABLOCKSIZE = 1024*32
        self.GAINOFFSET = 40
        self.AGC_TARGETVOLUME_DEFAULT = 0.4
        self.gui = gui
        self.playrec_c = playrec_c
        #self.norepeat = False
        self.m["UTC"] = False
        self.m["TEST"] = False
        self.LO_LOW = 0
        self.LO_HIGH = 50000
        self.m["stopstate"] = True
        self.m["wavheader"] = {}
        self.m["wavheader"]['centerfreq'] = 0
        self.m["icorr"] = 0
        self.lastupdatecurtime = datetime.now()
        
        self.logger = playrec_m.logger
        self.init_playrec_ui()
        self.playrec_c.SigRelay.connect(self.rxhandler)
        #self.playrec_c.SigRelay.connect(self.SigRelay.emit)  ##TODO TODO TODO: das ist sehr gefährlich ! CHECK !
        self.CURTIMEINCREMENT = 5
        self.m["pausestate"] = False
        self.blinkstate = False
        self.m["recstate"] = False
        self.m["recording_path"] = ""
        self.m["recstate"] = False
        self.m["modality"] = ""
        self.m["pausestate"] = False
        self.m["Reset_AGC"] = True
        self.gui.lineEdit_playrec_LO.setText("1125")

        # Closing the main window (or Alt+F4/task-close) never stopped an
        # active playback session: the worker thread, its native SDR
        # device handle (e.g. the fl2k USB device) and any ffmpeg child
        # processes it spawned kept running after the Qt event loop
        # returned, so the process (and, for a PyInstaller console build,
        # its terminal window) never actually exited on its own. Run the
        # same graceful-stop path the STOP button uses, and give it a
        # bounded moment to actually finish, before the app quits for real.
        QApplication.instance().aboutToQuit.connect(self._on_about_to_quit)

    def _on_about_to_quit(self):
        self.playrec_c.cb_Butt_STOP()
        deadline = time.time() + 3.0
        while self.m["playthreadActive"] and time.time() < deadline:
            QApplication.processEvents()
            time.sleep(0.05)

    def modulator_listselected(self,cf,boxix):
        '''
        Handles the selection of a modulator module from the list of available modulators. 
        It imports the necessary classes for the selected modulator and updates the GUI accordingly.
        :param cf: name of the modulator module
        :type cf: str
        :param boxix: index of the modulator module in the list
        :type boxix: int
        :raises [none]: [none]
        :return: boxix: updated index of the modulator module in the list
        :rtype: none'''
        #         errorstate = False
        # value = ""
        #         return errorstate, value
        #import playrec_worker classes
        full_module_path = f"dev_drivers.{cf}.cohi_playrecworker"                
        try:
            self.m["imported_device_modules"].append(importlib.import_module(full_module_path))
            # import SDRcontrol classes
            full_module_path = f"dev_drivers.{cf}.SDR_control"
            self.m["imported_sdr_controllers"].append(importlib.import_module(full_module_path))
            #text = self.gui.comboBox_playrec_targetSR_2.currentText()
            #set SDR choice combobox to stemlab 125-14
            if cf.find("stemlab_125_14") == 0 and cf == "stemlab_125_14":
                self.m["currentSDRindex"] = boxix
                self.m["standardSDRindex"] = boxix
            boxix += 1
            self.gui.comboBox_stemlab.addItem(str(cf)) #shifted from (***)
        except:
            print(f"module {cf} not in driver list, will be ignored")
            messagetext = f"Hardware driver {cf} cannot be activated.\n\
            Please check, if you need to install some additional software components (in case of ADALM2000 e.g. the libm2k library)\n\
            COHIWizard will still be operative for all other correctly installed hardware devices"
            dontshowlabel = f"dontshow{cf}"
            if dontshowlabel not in self.metadata.keys():
                checkboxtext = "Don't show this message again"
                ok_pressed, dont_show_again = auxi.show_infobox_withcheck(messagetext, checkboxtext)
                if dont_show_again:
                    try:
                        self.metadata[dontshowlabel] = True 
                        # not dumping self.metadata: the copy may be older than config_wizard.yaml
                        auxi.update_configyaml(dontshowlabel, True)
                    except:
                        self.logger.error("playrec: 'dont show' labelling: cannot write metadata")
                        pass
        return boxix




    def init_playrec_ui(self):

        self.gui.playrec_radioButtonpushButton_write_logfile.clicked.connect(self.togglelogfilehandler)
        self.standardpath = os.getcwd()  #TODO: this is a core variable in core model
        try:
            stream = open("config_wizard.yaml", "r")
            self.m["metadata"] = yaml.safe_load(stream)
            stream.close()
            self.ismetadata = True
            
        except:
            self.ismetadata = False
        try:
            self.gui.playrec_radioButtonpushButton_write_logfile.setChecked(self.m["metadata"]["logfilehandler"])    
        except:
            self.gui.playrec_radioButtonpushButton_write_logfile.setChecked(True)
        

        self.gui.pushButton_Loop.setChecked(False)
        self.gui.pushButton_Loop.clicked.connect(self.Buttloopmanager)
        #self.gui.listWidget_playlist.model().rowsInserted.connect(self.playlist_update)
        #self.gui.listWidget_playlist.model().rowsRemoved.connect(self.playlist_update) 

        self.gui.pushButton_Shutdown.clicked.connect(self.shutdown)
        self.gui.pushButton_FF.clicked.connect(
            lambda: self.updatecurtime(self.CURTIMEINCREMENT))
        self.gui.pushButton_REW.clicked.connect(
                    lambda: self.updatecurtime(-self.CURTIMEINCREMENT))
        self.gui.pushButton_adv1byte.clicked.connect(
                    lambda: self.playrec_c.jump_1_byte())          ########### INACTIVATE if 1 byte correction should be disabled
        self.gui.pushButton_adv1byte.setEnabled(False)  #TODO: rename: manual tracking
        self.gui.verticalSlider_Gain.valueChanged.connect(self.cb_setgain)
        if hasattr(self.gui, "verticalSlider_Mixer"):   # only in skin 5
            self.gui.verticalSlider_Mixer.valueChanged.connect(self.cb_setmixer)
            # write to config_wizard.yaml only after the slider has come to rest
            self.mixer_save_timer = QTimer()
            self.mixer_save_timer.setSingleShot(True)
            self.mixer_save_timer.setInterval(500)
            self.mixer_save_timer.timeout.connect(self.save_mixer_db)
        self.gui.ScrollBar_playtime.sliderReleased.connect(self.jump_to_position)
        # click into the groove jumps to the click position (reference kept: setStyle does not own it)
        self._playtime_style = _AbsoluteClickStyle()
        self.gui.ScrollBar_playtime.setStyle(self._playtime_style)
        #self.gui.ScrollBar_playtime.mousePressEvent = self.gui.scrollbar_mousePressEvent

        self.gui.lineEdit_LO_bias.setFont(QFont('arial',12))
        self.gui.lineEdit_LO_bias.setEnabled(False)
        self.gui.lineEdit_LO_bias.setText("0000")
        self.gui.radioButton_LO_bias.setEnabled(True)
        self.gui.lineEdit_LO_bias.textChanged.connect(lambda: self.update_LO_bias("verbose","nochange"))
        self.gui.radioButton_LO_bias.clicked.connect(self.activate_LO_bias)
        self.gui.radioButton_LO_bias.setEnabled(False)
        self.m["AGC"] = True
        self.m["REC_AGC"] = False
        # # TEST: new initialization of metadata from yaml:

        # testkey = dict()
        # currkey = ""
        # for curr_key in self.m["metadata"]: testkey[curr_key] = self.m["metadata"][curr_key]
        # # now all keys from metadata are in testkey, can check for existence of certain keys and set values accordingly

        try:
            stream = open("config_wizard.yaml", "r")
            self.metadata = yaml.safe_load(stream)
            stream.close()
            if 'REC_AGC' in self.metadata.keys():
                if self.metadata["REC_AGC"]:
                    self.m["REC_AGC"] = True
        except:
            pass
        try:
            self.gui.radioButton_AGC.setEnabled(True)
            self.gui.radioButton_AGC.setChecked(True)
            self.gui.radioButton_AGC.clicked.connect(self.activate_AGC)
        except:
            pass
        #self.gui.pushButton_Play.setIcon(QIcon("./core/ressources/icons/play_v4.PNG"))
        self.gui.pushButton_Play.clicked.connect(self.cb_Butt_toggleplay)
        self.gui.pushButton_Stop.clicked.connect(self.playrec_c.cb_Butt_STOP)
        self.gui.pushButton_REC.clicked.connect(self.cb_Butt_REC)
        self.hide_bufoverflow()
        # MODE and SDR combo boxes: the Windows styles make the popup list only as wide as
        # the box and elide longer entries in the middle ('IQ band ...odulator'); the list
        # is widened to its longest entry before it opens (see eventFilter), and the tooltip
        # shows the full text of the current entry, which may be cut off in the closed box
        self._popup_combos = [cb for cb in (getattr(self.gui, "comboBox_modulator_type", None),
                                            getattr(self.gui, "comboBox_stemlab", None)) if cb is not None]
        for cb in self._popup_combos:
            cb.installEventFilter(self)
        self.show_playlist_mode()
        # logo (skin 5): scaled with its aspect ratio to the size of its grid cell instead of
        # being stretched; skins with scaledContents keep their behaviour
        self._logo_pixmap = None
        logo = getattr(self.gui, "label_LOGO", None)
        if logo is not None and not logo.hasScaledContents() and logo.pixmap() is not None \
                and not logo.pixmap().isNull():
            self._logo_pixmap = QPixmap(logo.pixmap())
            logo.installEventFilter(self)
            # the main window is shown before this filter exists: the resize events of
            # the first layout are missed and the unscaled (much too large) logo would
            # stay until the next window resize, so scale it now and after startup
            self.rescale_logo()
            QTimer.singleShot(0, self.rescale_logo)        
        self.gui.pushButton_act_playlist.clicked.connect(self.cb_Butt_toggle_playlist)
        self.add_download_iq_controls()
        self.gui.lineEdit_IPAddress.returnPressed.connect(self.set_IP)
        #self.gui.lineEdit_IPAddress.setInputMask('000.000.000.000')
        #self.gui.lineEdit_IPAddress.setText("000.000.000.000")
        self.gui.lineEdit_IPAddress.setEnabled(False)
        self.gui.lineEdit_IPAddress.setReadOnly(True)
        #####INFO: IP address validator from Trimmal Software    
        #rx = QRegExp('^(([0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])\.){3}([0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])|rp-[0-9A-Fa-f]{6}\.local$')
        #                                                          self.addrValue.setValidator(QRegExpValidator(rx, self.addrValue))
        #pushButton->setIcon(QIcon(":/on.png"));
        self.gui.pushButton_IP.clicked.connect(self.editHostAddress) #TODO: Remove after transfer
        #self.gui.lineEdit_IPAddress.returnPressed.connect(self.set_IP) #TODO: Remove after transfer
        self.gui.listWidget_playlist.setEnabled(False)
        self.gui.listWidget_sourcelist.setEnabled(False)
        self.gui.ScrollBar_playtime.setEnabled(False)
        self.gui.Label_Recindicator.setEnabled(False)
        self.gui.comboBox_playrec_targetSR.setCurrentIndex(5)
        self.gui.comboBox_playrec_targetSR_2.setCurrentIndex(1) #TODO: rename to playrec_Bandpreset
        self.gui.comboBox_playrec_targetSR_2.currentIndexChanged.connect(self.preset_SR_LO)
        #self.gui.playrec_RECSTART_dateTimeEdit.setText
        self.gui.playrec_RECSTART_dateTimeEdit.setDateTime(datetime.now())
        self.gui.playrec_radioButton_RECAUTOSTART.clicked.connect(self.toggleRecAutostart)
        auxi.set_elided_text(self.gui.label_Filename_Player, '')

        self.gui.comboBox_stemlab.clear()
        #self.mdl["devicelist"] = os.listdir(os.path.join(os.getcwd(), "dev_drivers"))
        boxix = 0
        auxl = len(self.m["devicelist"])

        
        error,value = auxi.fetch_configyaml("last_modulator_type")
        #read modulator type from config-file, if not present or invalid (e.g. right
        #after installation), set to "band_only" and write to config-file
        modulator_types = ["band_only","band_and_audio","audio_only"]
        if not error and value in modulator_types:
            self.m["modulator_type"] = value
        else:
            self.m["modulator_type"] = "band_only"
            if hasattr(self.gui, "comboBox_modulator_type"):
                auxi.update_configyaml("last_modulator_type",self.m["modulator_type"])
        if not hasattr(self.gui, "comboBox_modulator_type"):
            # skin without modulator selection: plain IQ playback only, no hidden
            # audio mode taken over from config_wizard.yaml (not written back)
            self.m["modulator_type"] = "band_only"
        self.modulator_type_handler()


        # try:
        #     error,value = auxi.fetch_configyaml("last_modulator_type")
        #     if not error:
        #         self.m["modulator_type"] = value
        #     else:
        #         pass
        # except:
        #     pass


        #auxi.update_configyaml("last_modulator_type",self.m["modulator_type"])
        #self.gui.comboBox_stemlab.clear()
        ################TODO CHECK: new to be tested
        try:
            error,value = auxi.fetch_configyaml("last_device")
            if not error:
                self.m["currentSDRindex"] = value
            else:
                pass
            # the index depends on the modulator-type specific list; prefer the name
            error,value = auxi.fetch_configyaml("last_device_name")
            if not error and self.gui.comboBox_stemlab.findText(str(value)) >= 0:
                self.m["currentSDRindex"] = self.gui.comboBox_stemlab.findText(str(value))
            #auxi.standard_errorbox(value)
        except:
            pass
        
        #self.modulator_type_handler()
        modulator_index = modulator_types.index(self.m["modulator_type"])
        if hasattr(self.gui, "comboBox_modulator_type"):
            self.gui.comboBox_modulator_type.setCurrentIndex(modulator_index)
        self.update_mixer_enabled()
        self.restore_mixer_db()

        self.gui.comboBox_stemlab.setCurrentIndex(self.m["currentSDRindex"])

        self.gui.comboBox_stemlab.currentIndexChanged.connect(self.sdrdevice_changehandler)
        self.sdrdevice_changehandler()
        if hasattr(self.gui, "comboBox_modulator_type"):
            self.gui.comboBox_modulator_type.currentIndexChanged.connect(self.modulatortype_changehandler)
        
        self.gui.checkBox_TESTMODE.clicked.connect(self.toggleTEST)
        preset_time = QTime(00, 30, 00) 
        self.gui.playrec_RECLENGTH_timeEdit.setTime(preset_time)
        ###########TODO TODO TODO: remove after transfer to config Tab
        try:
            stream = open("config_wizard.yaml", "r")
            self.metadata = yaml.safe_load(stream)
            stream.close()
            self.ismetadata = True
            if 'STM_IP_address' in self.metadata.keys():
                self.gui.lineEdit_IPAddress.setText(self.metadata["STM_IP_address"]) #TODO: Remove after transfer of playrec
                self.m["STM_IP_address"] = self.metadata["STM_IP_address"] #TODO: Remove after transfer of playrec
            if 'AGC_targetvolume' in self.metadata.keys():
                self.m["AGC_targetvolume"] = self.metadata["AGC_targetvolume"] #TODO: Remove after transfer of playrec
            else:
                self.m["AGC_targetvolume"] = self.AGC_TARGETVOLUME_DEFAULT
                self.metadata["AGC_targetvolume"] = self.m["AGC_targetvolume"] 
                auxi.keep_dialog_keys(self.metadata)
                stream = open("config_wizard.yaml", "w")
                yaml.dump(self.metadata, stream)
                stream.close()
        except:
            self.m["STM_IP_address"] = self.gui.lineEdit_IPAddress.text()
            self.logger.error("reset_gui: cannot get metadata")
            pass

        # try:
        #     stream = open("config_wizard.yaml", "r")
        #     self.metadata = yaml.safe_load(stream)
        #     if 'STM_IP_address' in self.metadata.keys():
        #         self.gui.lineEdit_IPAddress.setText(self.metadata["STM_IP_address"]) #TODO: Remove after transfer of playrec
        #         self.gui.Conf_lineEdit_IPAddress.setText(self.metadata["STM_IP_address"]) #TODO TODO TODO: reorganize and shift to config module
        #         self.SigRelay.emit("cm_playrec",["STM_IP_address",self.metadata["STM_IP_address"]]) #TODO: Remove after transfer of playrec
        #     stream.close()
        # except:
        #     self.logger.error("reset_gui: cannot get metadata")
        # return True

    # def dynamic_import(self,devicelist):
    # # sub_module = "modules"
    # # mod_base = {'player':'playrec'}
    # # config['modules'] = {**mod_base, **config['modules']}
    # # #print(f"config file content: {config}")
    # # widget_base = {'player': 'Player'}
    # # config['module_names'] = {**widget_base, **config['module_names']}
    # # loaded_modules = dynamic_import_from_config(config,sub_module,xcore_v.logger)

    #     #self.mdl["devicelist"] = os.listdir(os.path.join(os.getcwd(), "dev_drivers"))
    #     module = dev_drivers.fl2k import cohi_playrecworker

    #     try:
    #         # create path <directory>.<module>
    #         full_module_path = f"{directory}.{module}"
    #         # Importmodule dynamically
    #         imported_module = importlib.import_module(full_module_path)
    #         imported_modules[module] = imported_module
    #         logger.debug(f"dynamic import: Successfully imported {module} from {full_module_path}.")
    #         #print(f"Successfully imported {module} from {full_module_path}.")
    #     except ModuleNotFoundError as e:
    #         print(f"dynamic import Error importing {module} from {directory}: {e}")
    #         logger.debug(f"dynamic import: Error importing {module} from {directory}: {e}")


    def modulator_type_handler(self):
        """
        handles filling of the device combobox according to the value of self.m["modulator_type"]
        The previously selected device is kept if it is also available for the
        new modulator type; otherwise the standard device (stemlab_125_14, if
        listed) or the first entry is selected. The combobox signals are blocked
        while the list is rebuilt; the caller re-identifies the device.
        """
        prev_device = self.gui.comboBox_stemlab.currentText()
        self.gui.comboBox_stemlab.blockSignals(True)
        self.gui.comboBox_stemlab.clear()
        self.m["imported_device_modules"] = []
        self.m["imported_sdr_controllers"] = []
        self.m["standardSDRindex"] = 0
        boxix = 0
        for ix, cf in enumerate(self.m["devicelist"]):

            ###TODO: test / check after 24-07-2026 after implementing modulator_listselected(self,cf) instead of repetitions of same code
            if self.m["modulator_type"] == "audio_only" and (cf.endswith("_modulator") or cf.endswith("_universal")) and not (cf.find("__") == 0 ):
                boxix = self.modulator_listselected(cf,boxix)
            if self.m["modulator_type"] == "band_and_audio" and (cf.endswith("_plus") or cf.endswith("_universal")) and not (cf.find("__") == 0 ):
                boxix = self.modulator_listselected(cf,boxix)
            if self.m["modulator_type"] == "band_only" and not (cf.endswith("_modulator") or cf.endswith("_plus") or (cf.find("__") == 0 )):
                boxix = self.modulator_listselected(cf,boxix)

        newix = self.gui.comboBox_stemlab.findText(prev_device) if prev_device else -1
        if newix < 0:
            newix = self.m["standardSDRindex"]
        self.m["currentSDRindex"] = newix
        self.gui.comboBox_stemlab.setCurrentIndex(newix)
        self.gui.comboBox_stemlab.blockSignals(False)

        # error,value = auxi.fetch_configyaml("last_device")
        
        # if not error:
        #     self.m["currentSDRindex"] = value
        # else:
        #     pass
        #     #auxi.standard_errorbox(value)

        # self.gui.comboBox_stemlab.setCurrentIndex(self.m["currentSDRindex"])

    def togglelogfilehandler(self):
        if self.gui.playrec_radioButtonpushButton_write_logfile.isChecked():  #TODO TODO: should be task of the playrec module ??
            self.logger.setLevel(logging.DEBUG)
            self.SigRelay.emit("cexex_all_",["logfilehandler",True])
        else:
            self.logger.setLevel(logging.NOTSET)
            self.SigRelay.emit("cexex_all_",["logfilehandler",False])

        self.standardpath = os.getcwd()  #TODO: this is a core variable in core model
        try:
            stream = open("config_wizard.yaml", "r")
            self.m["metadata"] = yaml.safe_load(stream)
            stream.close()
            self.ismetadata = True
        except:
            self.ismetadata = False
            return
        self.m["metadata"]["logfilehandler"] = self.gui.playrec_radioButtonpushButton_write_logfile.isChecked()
        auxi.keep_dialog_keys(self.m["metadata"])
        stream = open("config_wizard.yaml", "w")
        yaml.dump(self.m["metadata"], stream)
        stream.close()
        
    def sdrdevice_changehandler(self):
        QTimer.singleShot(0, self.process_combobox_change)

    def modulatortype_changehandler(self):
        QTimer.singleShot(0, self.process_combobox_modulator_change)

    def playgroup_activate(self,value):
        """activates or inactivates GUI elements of the Playback functions based on
        value (True,False)
        
        :param: value: True or False
        :type: bool
        ...
        :raises: none
        ...
        :return: none
        """
        self.gui.pushButton_Play.setEnabled(value)
        self.gui.pushButton_REW.setEnabled(value)
        self.gui.pushButton_FF.setEnabled(value)
        self.gui.pushButton_Loop.setEnabled(value)
        self.gui.pushButton_adv1byte.setEnabled(value)

    PLAYGROUP_KEYS = ("fileopened", "f1", "playlist_opened", "modulator_playlist")

    def update_playgroup_ready(self, force=False):
        """enables Play/REW/FF/Loop only if the files required by the MODE are loaded:
        band_only: IQ file, audio_only: station list, band_and_audio: both (pure synthesizer
        devices need no IQ file). The playlist windows and 'Activate Playlist' are only
        enabled if an IQ file is loaded and the MODE/device plays IQ files.
        Not applied while the player is running, except with force (reset_playerbuttongroup).

        :param force: also apply while playthreadActive is still True (after STOP)
        :type force: bool
        """
        if not force and (self.gui.pushButton_Play.isChecked() or self.m.get("playthreadActive", False)
                          or self.m.get("recstate", False)):
            return
        _dev = self.m.get("device_ID_dict") or {}
        _dev_name = self.gui.comboBox_stemlab.currentText()
        _mtype = self.m.get("modulator_type", "band_only")
        _iq_used = not (_dev_name.endswith("_modulator") or _mtype == "audio_only"
                        or _dev.get("modulator") == "M")
        _stations_used = _mtype != "band_only"
        _iq_loaded = self.playrec_c.iqfile_keep_loaded()
        _stations = self.m.get("modulator_playlist") or ""
        _stations_loaded = bool(_stations) and os.path.isfile(_stations)
        _ready = (bool(_dev.get("TX", True)) and (_iq_loaded or not _iq_used)
                  and (_stations_loaded or not _stations_used))
        for _b in (self.gui.pushButton_Play, self.gui.pushButton_REW,
                   self.gui.pushButton_FF, self.gui.pushButton_Loop):
            _b.setEnabled(_ready)
        _playlist_ok = _iq_used and _iq_loaded
        if not _playlist_ok and self.m.get("playlist_active", False):
            self.gui.pushButton_act_playlist.setChecked(False)
            self.m["playlist_active"] = False
        self.gui.pushButton_act_playlist.setEnabled(_playlist_ok)
        _lists_on = _playlist_ok and self.m.get("playlist_active", False)
        self.gui.listWidget_sourcelist.setEnabled(_lists_on)
        self.gui.listWidget_playlist.setEnabled(_lists_on)
        # file fields: name of the loaded file, a highlighted request if the MODE needs a
        # file which is not loaded yet, empty if the MODE does not use it
        self.show_file_field(self.gui.label_Filename_Player, _iq_used, _iq_loaded,
                             Path(self.m.get("f1", "")).name)
        if hasattr(self.gui, "label_csv_filename"):
            self.show_file_field(self.gui.label_csv_filename, _stations_used, _stations_loaded,
                                 Path(_stations).name)

    SELECT_FILE_TEXT = "Please select file from file menu"
    SELECT_FILE_SHORT = "Select file (File menu)"     # narrow fields, e.g. m3u field of skin 2
    # colours only: a font property in the style sheet would replace the font size set by
    # COHIWizard.fit_font_to_widget, the field would differ from the other labels
    SELECT_FILE_STYLE = "background-color: #fff3a0; color: #a00000;"

    def show_file_field(self, label, used, loaded, name):
        """file name field of the player: name if loaded, highlighted SELECT_FILE_TEXT if
        the MODE needs the file, else empty"""
        if used and not loaded:
            label.setStyleSheet(self.SELECT_FILE_STYLE)
            auxi.set_elided_text(label, self.SELECT_FILE_TEXT, self.SELECT_FILE_SHORT)
        else:
            label.setStyleSheet("")
            auxi.set_elided_text(label, name if (used and loaded) else "")

    def activate_samplingparameters(self,value):
        """activates or inactivates GUI elements of the Sampling parameters functions based on
        value (True,False)
        
        :param: value: True or False
        :type: bool
        ...
        :raises: none
        ...
        :return: none
        """
        #self.gui.comboBox_playrec_targetSR.setEnabled(value)
        #self.gui.lineEdit_playrec_LO.setEnabled(value)
        self.gui.comboBox_playrec_targetSR_2.setEnabled(value)
        self.gui.lineEdit_LO_bias.setEnabled(value)
        # label_LO belongs to lineEdit_playrec_LO, which is controlled by
        # recordinggroup_activate; keep the label in sync with its field
        self.gui.label_LO.setEnabled(self.gui.lineEdit_playrec_LO.isEnabled())


    def add_download_iq_controls(self):
        """'Download IQ ...': button at the end of the IQ file row (skin 5) and entry in the
        menu File (skins with menu bar); both open the archive dialog (cb_download_iq)"""
        if hasattr(self.gui, "horizontalLayout_wavfile"):
            self.gui.pushButton_download_iq = QPushButton("Download IQ ...")
            self.gui.pushButton_download_iq.setObjectName("pushButton_download_iq")
            self.gui.pushButton_download_iq.setToolTip(
                "download an IQ recording from the COHIRADIA archive into the folder IQ_files")
            self.gui.horizontalLayout_wavfile.addWidget(self.gui.pushButton_download_iq)
            self.gui.pushButton_download_iq.clicked.connect(self.cb_download_iq)
        if hasattr(self.gui, "menuFile"):
            self.gui.actionDownload_IQ = QAction("Download IQ recording from COHIRADIA archive ...",
                                                 self.gui.menuFile)
            self.gui.menuFile.addAction(self.gui.actionDownload_IQ)
            self.gui.actionDownload_IQ.triggered.connect(self.cb_download_iq)
        # 'Download m3u ...': below 'Download IQ ...' (place of label_showdate, which has moved
        # above label_showtime) and in the menu File
        if hasattr(self.gui, "horizontalLayout_wavfile") and hasattr(self.gui, "gridLayout_10"):
            self.gui.pushButton_download_m3u = QPushButton("Download m3u ...")
            self.gui.pushButton_download_m3u.setObjectName("pushButton_download_m3u")
            self.gui.pushButton_download_m3u.setToolTip(
                "download station lists (m3u) from the COHIRADIA web page into the folder m3u_lists")
            # right-aligned with the same width as 'Download IQ ...': the font fitting of
            # resize_actor then gives both buttons the same font size
            self.gui.gridLayout_10.addWidget(self.gui.pushButton_download_m3u, 20, 9, 1, 3, Qt.AlignRight)
            self.gui.pushButton_download_m3u.clicked.connect(self.cb_download_m3u)
            width = max(self.gui.pushButton_download_iq.sizeHint().width(),
                        self.gui.pushButton_download_m3u.sizeHint().width())
            self.gui.pushButton_download_iq.setMinimumWidth(width)
            self.gui.pushButton_download_m3u.setMinimumWidth(width)
        if hasattr(self.gui, "menuFile"):
            self.gui.actionDownload_m3u = QAction("Download station lists (m3u) from COHIRADIA ...",
                                                  self.gui.menuFile)
            self.gui.menuFile.addAction(self.gui.actionDownload_m3u)
            self.gui.actionDownload_m3u.triggered.connect(self.cb_download_m3u)

    def m3u_lists_folder(self):
        """folder m3u_lists next to sources/ (example station lists of the setup tool)"""
        return os.path.join(os.path.dirname(os.path.abspath(os.getcwd())), "m3u_lists")

    def cb_download_m3u(self):
        """'Download m3u ...': select station lists on the COHIRADIA web page, store them in
        m3u_lists/ and optionally open one of them as with 'Open station list'"""
        folder = self.m3u_lists_folder()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            files = m3u_download.fetch_index()
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            auxi.standard_errorbox(f"The list of station lists on the COHIRADIA web page cannot be loaded "
                                   f"({exc}). Please check the internet connection.")
            return
        QApplication.restoreOverrideCursor()
        if not files:
            auxi.standard_infobox(f"No m3u files found on {m3u_download.M3U_INDEX}")
            return
        dialog = m3u_download.M3uDialog(files, folder, self.m.get("QTMAINWINDOWparent"))
        if dialog.exec_() != QDialog.Accepted or not dialog.choice:
            return
        # local files which differ from the web page are user edits: overwrite only on request
        modified = [f for f in dialog.choice if m3u_download.local_state(f, folder) == "present, modified"]
        overwrite = True
        if modified:
            overwrite = self.ask("Download m3u",
                                 "The following local station lists differ from the version on the web page:\n\n"
                                 + "\n".join(f"- {f['name']}" for f in modified)
                                 + "\n\nOverwrite them? (No: the local versions are kept)")
        os.makedirs(folder, exist_ok=True)
        stored, kept, errors = [], [], []
        QApplication.setOverrideCursor(Qt.WaitCursor)
        for f in dialog.choice:
            dest = os.path.join(folder, f["name"])
            if f in modified and not overwrite:
                kept.append(f["name"])
                continue
            try:
                data = m3u_download.fetch_file(f["url"])
                with open(dest + ".part", "wb") as out:
                    out.write(data)
                os.replace(dest + ".part", dest)
                stored.append(f["name"])
            except Exception as exc:
                errors.append(f"{f['name']}: {exc}")
        QApplication.restoreOverrideCursor()
        if errors:
            auxi.standard_errorbox("Download error:\n\n" + "\n".join(errors))
        if not stored and not kept:
            return
        text = f"Folder: {folder}\n\n"
        if stored:
            text += "Downloaded:\n" + "\n".join(f"- {n}" for n in stored) + "\n\n"
        if kept:
            text += "Local version kept:\n" + "\n".join(f"- {n}" for n in kept) + "\n\n"
        if self.ask("Download m3u", text + "Open one of the station lists now (as with 'Open station list')?"):
            self.SigRelay.emit("cexex_xcore", ["open_station_list_in", folder])

    def iq_download_base(self):
        """folder IQ_files next to sources/ (like m3u_lists), or the yaml key iq_download_path"""
        error, value = auxi.fetch_configyaml("iq_download_path")
        if not error and value:
            return str(value)
        return os.path.join(os.path.dirname(os.path.abspath(os.getcwd())), "IQ_files")

    def ask(self, title, text):
        return QMessageBox.question(self.m.get("QTMAINWINDOWparent"), title, text,
                                    QMessageBox.Yes | QMessageBox.No) == QMessageBox.Yes

    def cb_download_iq(self):
        """'Download IQ ...': select a recording of the COHIRADIA archive, download the first
        file or all wav files of it into IQ_files/<id>_<content>/ and optionally play it.
        Switches the MODE to 'IQ band only' to prevent wrong operation."""
        if self.gui.pushButton_Play.isChecked() or self.m.get("recstate") or self.m.get("playthreadActive"):
            auxi.standard_infobox("Please stop the player (or the recording) before downloading IQ files.")
            return
        if getattr(self, "iq_download_thread", None) is not None and self.iq_download_thread.isRunning():
            auxi.standard_infobox("A download is already running.")
            return
        if hasattr(self.gui, "comboBox_modulator_type") and self.gui.comboBox_modulator_type.currentIndex() != 0:
            self.gui.comboBox_modulator_type.setCurrentIndex(0)       # 'IQ band only'
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            recordings = iq_download.fetch_recordings()
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            auxi.standard_errorbox(f"The list of recordings of the COHIRADIA archive cannot be loaded "
                                   f"({exc}). Please check the internet connection.")
            return
        QApplication.restoreOverrideCursor()
        dialog = iq_download.ArchiveDialog(recordings, self.m.get("QTMAINWINDOWparent"))
        if dialog.exec_() != QDialog.Accepted or dialog.choice is None:
            return
        rec, parts = dialog.choice
        folder = iq_download.download_folder(rec, self.iq_download_base())
        total_bytes = sum(p["size_gb"] for p in parts) * 1024**3
        QApplication.setOverrideCursor(Qt.WaitCursor)
        speed = iq_download.measure_speed(parts[0]["url"])
        QApplication.restoreOverrideCursor()
        estimate = (f"Estimated duration: about {iq_download.format_duration(total_bytes / speed)} "
                    f"(measured download rate {speed / 1e6:.1f} MB/s)." if speed
                    else "The download rate could not be measured.")
        if iq_download.free_space(folder) < total_bytes * 1.05:
            auxi.standard_errorbox(f"Not enough disk space for {total_bytes / 1e9:.1f} GB in {folder}.")
            return
        if not self.ask("Download IQ recording",
                        f"{rec.get('content', '')}\n\n{len(parts)} file(s), {total_bytes / 1e9:.1f} GB in total.\n"
                        f"{estimate}\nIQ files are very large, the download can take a long time.\n\n"
                        f"Target folder: {folder}\n\nStart the download?"):
            return
        os.makedirs(folder, exist_ok=True)
        files = [(p["url"], os.path.join(folder, p["name"])) for p in parts]
        self.iq_download_files = files
        self.iq_download_progress = QProgressDialog("Downloading ...", "Cancel", 0, 1000,
                                                    self.m.get("QTMAINWINDOWparent"))
        self.iq_download_progress.setWindowTitle("Download IQ recording")
        self.iq_download_progress.setMinimumDuration(0)
        self.iq_download_progress.setAutoClose(False)
        self.iq_download_progress.setAutoReset(False)
        self.iq_download_t0 = time.time()
        self.iq_download_worker = iq_download.DownloadWorker(files)
        self.iq_download_worker.SigProgress.connect(self.iq_download_progress_update)
        self.iq_download_worker.SigFinished.connect(self.iq_download_finished)
        self.iq_download_progress.canceled.connect(lambda: setattr(self.iq_download_worker, "cancel", True))
        self.iq_download_thread = iq_download.start_thread(self.iq_download_worker)
        self.iq_download_progress.show()

    def iq_download_progress_update(self, done, total, name):
        if not total:
            return
        dt = max(1e-3, time.time() - self.iq_download_t0)
        rate = done / dt
        rest = (total - done) / rate if rate > 0 else 0
        self.iq_download_progress.setValue(int(1000 * done / total))
        self.iq_download_progress.setLabelText(
            f"{name}\n{done / 1e9:.2f} of {total / 1e9:.2f} GB, remaining about "
            f"{iq_download.format_duration(rest)}")

    def iq_download_finished(self, ok, message):
        self.iq_download_progress.close()
        if self.iq_download_thread is not None:
            self.iq_download_thread.wait(5000)
        if not ok:
            auxi.standard_errorbox(message)
            return
        first = self.iq_download_files[0][1]
        if self.ask("Download IQ recording",
                    f"Download completed:\n{os.path.dirname(first)}\n\nStart playback of the recording now?"):
            if hasattr(self.gui, "comboBox_modulator_type") and self.gui.comboBox_modulator_type.currentIndex() != 0:
                self.gui.comboBox_modulator_type.setCurrentIndex(0)
            self.SigRelay.emit("cexex_xcore", ["open_iq_file", first])
            QTimer.singleShot(500, self.play_downloaded)

    def play_downloaded(self):
        """Play after the downloaded file has been opened (Play is enabled by update_playgroup_ready)"""
        if self.gui.pushButton_Play.isEnabled() and not self.gui.pushButton_Play.isChecked():
            self.gui.pushButton_Play.click()

    def update_bandpreset_enabled(self):
        """'Preset band' (comboBox_playrec_targetSR_2): active for modulator devices (type "M",
        as before) and for recording, i.e. devices with RX in the MODE 'IQ band only'
        (STEMLAB); inactive during a running recording or playback and for all other cases"""
        _dev = self.m.get("device_ID_dict") or {}
        _busy = (self.m.get("recstate", False) or self.gui.pushButton_Play.isChecked())
        _enabled = (_dev.get("modulator") == "M"
                    or (bool(_dev.get("RX")) and self.m.get("modulator_type") == "band_only"))
        self.gui.comboBox_playrec_targetSR_2.setEnabled(_enabled and not _busy)

    def recordinggroup_activate(self,value):
        """activates or inactivates GUI elements of the Recording functions based on
        value (True,False)
        
        :param: value: True or False
        :type: bool
        ...
        :raises: none
        ...
        :return: none
        """
        self.gui.comboBox_playrec_targetSR.setEnabled(value)
        self.gui.lineEdit_playrec_LO.setEnabled(value)
        self.gui.comboBox_playrec_targetSR_2.setEnabled(value)
        self.gui.lineEdit_LO_bias.setEnabled(value)
        self.gui.playrec_RECLENGTH_timeEdit.setEnabled(value)
        self.gui.pushButton_REC.setEnabled(value)
        self.gui.playrec_radioButton_RECAUTOSTART.setEnabled(value)
        self.gui.playrec_RECSTART_dateTimeEdit.setEnabled(value)
        self.gui.label_BW_2.setEnabled(value)
        self.gui.label_BW.setEnabled(value)
        self.gui.label_LO.setEnabled(value)
        self.gui.lineEdit_LO_bias.setEnabled(value)
        self.gui.playrec_label_RECSTART.setEnabled(value)
        self.gui.playrec_label_REC_duration.setEnabled(value)
        self.gui.label_35.setEnabled(value)

    def process_combobox_modulator_change(self):
        """handles change of modulator type in combobox
        (1) sets the modulator_type in self.m["modulator_type"]
        :param: none
        :type: none
        ...
        :raises: none
        ...
        :return: errorstate, value; in case of error, value contains error message, else device ID dict
        :rtype: bool, str
        """
        errorstate = False
        value = ""

        modulatorindex = self.gui.comboBox_modulator_type.currentIndex()
        if modulatorindex == 0:
            self.m["modulator_type"] = "band_only"
        if modulatorindex == 1:
            self.m["modulator_type"] = "band_and_audio"
        if modulatorindex == 2:
            self.m["modulator_type"] = "audio_only"
      
        auxi.update_configyaml("last_modulator_type",self.m["modulator_type"])
        self.update_mixer_enabled()
        if self.m["modulator_type"] == "band_only":
            # a modulator playlist (csv) is meaningless for pure IQ playback:
            # unload it (state, config entry and GUI label)
            self.m["modulator_playlist"] = ""
            self.m["playlist_opened"] = False
            self.SigRelay.emit("cm_all_",["modulator_playlist",""])
            self.SigRelay.emit("cm_all_",["playlist_opened",False])
            auxi.update_configyaml("audioplaylist", "")
            if isinstance(self.m.get("metadata"), dict):
                self.m["metadata"]["audioplaylist"] = ""   # keep cached copy consistent
            if hasattr(self.gui, "label_csv_filename"):
                auxi.set_elided_text(self.gui.label_csv_filename, "")
        if self.m["modulator_type"] == "audio_only" and self.m.get("f1", ""):
            # an IQ file is meaningless for the pure audio modulator: unload it
            # (state and file field; the synthesizer uses the dummy 'no_file.dat' at Play)
            self.m["f1"] = ""
            self.m["fileopened"] = False
            self.SigRelay.emit("cm_all_",["f1",""])
            self.SigRelay.emit("cm_all_",["fileopened",False])
        # rebuild the device list for the new type; keeps the current device
        # if compatible, then re-identify it (module lists were re-imported)
        self.modulator_type_handler()
        self.sdrdevice_changehandler()
        self.update_playgroup_ready()




    def process_combobox_change(self):
        """handles change of SDR device in combobox
        (1) sets currentSDRindex to the index of the selected device
        (2) instantiates the SDR control object
        (3) identifies the device
        :param: none
        :type: none
        ...
        :raises: none
        ...
        :return: errorstate, value; in case of error, value contains error message, else device ID dict
        :rtype: bool, str
        """
        errorstate = False
        value = ""
        self.logger.debug("sdrdevice_changehandler")
        self.m["currentSDRindex"] = self.gui.comboBox_stemlab.currentIndex()
        #comboBox_stemlab = self.playrec_c.instantiate_SDRcontrol(self.m["currentSDRindex"])
        if self.m["currentSDRindex"] < 0:
            return(errorstate, value)   

        try:
            print(f'SDRINDEX:{self.m["currentSDRindex"]}')
            self.playrec_c.instantiate_SDRcontrol(self.m["currentSDRindex"])
            self.m["device_ID_dict"] = self.playrec_c.stemlabcontrol.identify()
            errorstate = False
            value = self.m["device_ID_dict"]
            print(f'SDR metadata:{self.m["device_ID_dict"]}')
            if not (self.m["device_ID_dict"]["TX"]):
                self.playgroup_activate(False)
            else:
                self.playgroup_activate(True)
            self.update_playgroup_ready()     # Play etc. only with the files required by the MODE
            if not self.m["device_ID_dict"]["RX"]:
                self.recordinggroup_activate(False)
            else:
                self.recordinggroup_activate(True)
            if "modulator" in self.m["device_ID_dict"] and (self.m["device_ID_dict"]["modulator"] == "M"):
                self.activate_samplingparameters(True)
            else:
                self.activate_samplingparameters(False)
            self.update_bandpreset_enabled()

            if self.m["device_ID_dict"]["connection_type"] == "USB":
                self.gui.lineEdit_IPAddress.setEnabled(False)
                self.gui.pushButton_IP.setEnabled(False)
                #self.gui.lineEdit_IPAddress.setReadOnly(True)
            elif self.m["device_ID_dict"]["connection_type"] == "ethernet":
                self.gui.lineEdit_IPAddress.setEnabled(True)
                self.gui.pushButton_IP.setEnabled(True)
                #TODO: in later implementations write host address to device driver SDRcontrol file
                self.gui.lineEdit_IPAddress.setText(self.m["HostAddress"])
                #self.gui.lineEdit_IPAddress.setReadOnly(False)
            elif self.m["device_ID_dict"]["connection_type"] == "USB_Vethernet":
                self.gui.lineEdit_IPAddress.setEnabled(False)
                self.gui.pushButton_IP.setEnabled(False)
                self.gui.lineEdit_IPAddress.setText("127.0.0.1")
                #self.gui.lineEdit_IPAddress.setReadOnly(False)
                                       
            else:
                errorstate = True
                value = f"unknown connection type in SDR device driver: {self.m['device_ID_dict']['connection_type']}"

        except:
            self.logger.error("sdrdevice_changehandler: cannot identify SDR device")    
            errorstate = True
            value = "cannot identify SDR device"
            return(errorstate, value)
        self.m["HostAddress"] = self.gui.lineEdit_IPAddress.text()
        if self.m["device_ID_dict"]["device_name"] == "DONOTUSE":
            errorstate = True
            value = f"THIS DEVICE DRIVER IS NOT YET AVAILABLE (still under development)"
        else:
            errorstate, value = auxi.update_configyaml("last_device",self.m["currentSDRindex"] )
            if not errorstate:
                errorstate, value = auxi.update_configyaml("last_device_name", self.gui.comboBox_stemlab.currentText())
        if errorstate:
            auxi.standard_errorbox(value)
            self.gui.comboBox_stemlab.setCurrentIndex(self.m["standardSDRindex"])
            self.m["currentSDRindex"] = self.m["standardSDRindex"]
        return(errorstate, value) 


    def preset_SR_LO(self):
        text = self.gui.comboBox_playrec_targetSR_2.currentText()
        if text.find("LW") == 0:
            self.gui.lineEdit_playrec_LO.setText("220")
            self.gui.comboBox_playrec_targetSR.setCurrentIndex(3)
        if text.find("MW") == 0:
            self.gui.lineEdit_playrec_LO.setText("1125")
            self.gui.comboBox_playrec_targetSR.setCurrentIndex(5)
        if text.find("SW 49m") == 0:
            self.gui.lineEdit_playrec_LO.setText("6050")
            self.gui.comboBox_playrec_targetSR.setCurrentIndex(4)
        if text.find("SW 41m") == 0:
            self.gui.lineEdit_playrec_LO.setText("7325")
            self.gui.comboBox_playrec_targetSR.setCurrentIndex(3)
        if text.find("SW 31m") == 0:
            self.gui.lineEdit_playrec_LO.setText("9650")
            self.gui.comboBox_playrec_targetSR.setCurrentIndex(4)
        if text.find("SW 25m") == 0:
            self.gui.lineEdit_playrec_LO.setText("11850")
            self.gui.comboBox_playrec_targetSR.setCurrentIndex(4)
        if text.find("SW 19m") == 0:
            self.gui.lineEdit_playrec_LO.setText("15450")
            self.gui.comboBox_playrec_targetSR.setCurrentIndex(5)
        pass

    def toggleRecAutostart(self):
        if self.gui.playrec_radioButton_RECAUTOSTART.isChecked():
            self.m["autostart"] = True
            self.gui.playrec_label_RECSTART.setEnabled(True)
            self.gui.playrec_label_RECSTART.setStyleSheet("background-color : yellow")
            font = self.gui.playrec_label_RECSTART.font()
            font.setPointSize(12)
            self.gui.playrec_label_RECSTART.setFont(font)
            font.setBold(True)
            self.gui.playrec_label_RECSTART.setFont(font)
            self.gui.playrec_RECSTART_dateTimeEdit.setEnabled(True)
            self.gui.playrec_RECSTART_dateTimeEdit.setDateTime(datetime.now() + ndatetime.timedelta(minutes=15))
        else:
            self.m["autostart"] = False
            self.gui.playrec_label_RECSTART.setEnabled(False)
            self.gui.playrec_label_RECSTART.setStyleSheet("background-color : lightgray")
            font = self.gui.playrec_label_RECSTART.font()
            font.setPointSize(12)
            self.gui.playrec_label_RECSTART.setFont(font)
            font.setBold(False)
            self.gui.playrec_label_RECSTART.setFont(font)
            self.gui.playrec_RECSTART_dateTimeEdit.setEnabled(False)

    def countdown(self):
        """
        updates countdown in play time indicator, if playrec_radioButton_RECAUTOSTART is enabled 
        starts recording if countdown drops < 0
        :param: none
        :type: none
        ...
        :raises: none
        ...
        :return: none
        :rtype: none
        """
        if self.m["recstate"]:
            current_datetime = QDateTime.currentDateTime()    
            # Zeit aus dem QTimeEdit-Objekt
            #qtimeedit = self.gui.playrec_RECLENGTH_timeEdit
            #time_from_qtimeedit = qtimeedit.time()       
            # Zeit aus dem QTimeEdit-Objekt zu aktuellen Datum hinzufügen
            #hours = time_from_qtimeedit.hour()
            #minutes = time_from_qtimeedit.minute()
            #seconds = time_from_qtimeedit.second()
            #target_datetime = current_datetime.addSecs(hours * 3600 + minutes * 60 + seconds)
            # Differenz berechnen
            remaining_time = current_datetime.secsTo(self.target_datetime)
            self.gui.lineEditCurTime.setText(str(time.strftime("%H:%M:%S", time.gmtime(max(0, remaining_time)))))
            
            #print(f"playrec countdown residual time : {remaining_time}")
            if remaining_time <= 0:
                # <= : a timer tick may skip the second with exactly 0 (the display then ran
                # over to 23:59:59 and the recording did not stop)
                self.playrec_c.cb_Butt_STOP()
            return
        countdown =  self.gui.playrec_RECSTART_dateTimeEdit.dateTime().toPyDateTime() - datetime.now()
        if self.gui.playrec_radioButton_RECAUTOSTART.isChecked():
            print(countdown.total_seconds())
            if countdown.total_seconds() <= 0:
                self.gui.lineEditCurTime.setText("")
                self.cb_Butt_REC()
                self.gui.playrec_radioButton_RECAUTOSTART.setChecked(False)
                self.gui.playrec_label_REC_duration.setStyleSheet("background-color : yellow")
                #self.gui.playrec_label_REC_duration.setStyleSheet("background-color : lightgray")
                font = self.gui.playrec_label_REC_duration.font()
                font.setPointSize(14)
                self.gui.playrec_label_REC_duration.setFont(font)
                self.toggleRecAutostart()
            else:
                self.gui.lineEditCurTime.setText(str(countdown).split('.')[0])

            
            
    def blinkrec(self):
        if self.m["recstate"] == False:
            self.gui.Label_Recindicator.setEnabled(False)
            self.gui.Label_Recindicator.setStyleSheet(('background-color: rgb(255,255,255)'))
            return
        self.gui.Label_Recindicator.setEnabled(True)
        if self.blinkstate:
            self.blinkstate = False
            self.gui.Label_Recindicator.setStyleSheet(('background-color: rgb(255,50,50)'))
        else:
            self.blinkstate = True
            self.gui.Label_Recindicator.setStyleSheet(('background-color: rgb(0,255,255)'))

    def Buttloopmanager(self):
        if self.gui.pushButton_Loop.isChecked() == True:
            self.m["Buttloop_pressed"] = True
            self.gui.pushButton_Loop.setIcon(QIcon("./core/ressources/icons/loopactive_v4.png"))
        else:
            self.m["Buttloop_pressed"] = False
            self.gui.pushButton_Loop.setIcon(QIcon("./core/ressources/icons/loop_v4.png"))

    def updateGUIelements(self):
        """
        updates GUI elements , usually triggered by a Signal SigTabsUpdateGUIs to which 
        this method is connected in the __main__ of the core module
        :param : none
        :type : none
        :raises [ErrorType]: [ErrorDescription]
        :return: flag False or True, False on unsuccessful execution
        :rtype: Boolean
        """
        self.gui.checkBox_UTC.clicked.connect(self.toggleUTC)
        self.gui.checkBox_TESTMODE.clicked.connect(self.toggleTEST)
        self.m["HostAddress"] = self.gui.lineEdit_IPAddress.text()
        #self.gui.lineEdit_IPAddress.setText(self.m["metadata"]["STM_IP_address"])
        self.logger.debug(f"update filename in display: {self.m['my_filename']}")
        auxi.set_elided_text(self.gui.label_Filename_Player, self.m["my_filename"] + self.m["ext"])

    def reset_GUI(self):
        #self.playrec_c.cb_Butt_STOP()   ### remove after tests 28-06-2026
        #self.cb_Butt_STOP()
        self.gui.listWidget_playlist.clear()
        self.gui.listWidget_sourcelist.clear()
        self.SigRelay.emit("cexex_view_spectra",["reset_GUI",0])
        self.SigRelay.emit("cexex_resample",["reset_GUI",0])
        # an IQ file kept loaded after STOP stays displayed
        if self.m["fileopened"]:
            auxi.set_elided_text(self.gui.label_Filename_Player, self.m.get("my_filename", "") + self.m.get("ext", ""))
        else:
            auxi.set_elided_text(self.gui.label_Filename_Player, '')

        if self.m["playlist_active"] == True:
            self.gui.pushButton_act_playlist.setChecked(False)
            self.gui.listWidget_sourcelist.setEnabled(False)
            self.gui.listWidget_playlist.setEnabled(False)
            self.m["playlist_active"] = False
        # file fields: name or highlighted request; after STOP the worker thread may not have
        # finished yet (playthreadActive), the buttons are released anyway
        self.update_playgroup_ready(force=not (self.gui.pushButton_Play.isChecked()
                                               or self.m.get("recstate", False)))
  
    def addplaylistitem(self):
        item = QtWidgets.QListWidgetItem()
        self.gui.listWidget_sourcelist.addItem(item)

    def fillplaylist(self):
        playlist = []
        #resfilelist = [] #TODO: obsolete ?
        ix = 0
        for x in os.listdir(self.m["my_dirname"]):
            if x.endswith(".wav"):
                if True: #x != (self.m["my_filename"] + self.m["ext"]): #TODO: obsolete old form when automatically loading opened file to playlist
                    _item=self.gui.listWidget_sourcelist.item(ix)
                    _item.setText(x)
                    fnt = _item.font()
                    fnt.setPointSize(11)
                    _item.setFont(fnt)
                    item = QtWidgets.QListWidgetItem()
                    self.gui.listWidget_sourcelist.addItem(item)
                    ix += 1
        #erzeuge einen Eintrag in Playlist listWidget_playlist
        if self.m["f1"].endswith(".wav"):
            item = QtWidgets.QListWidgetItem()
            self.gui.listWidget_playlist.addItem(item)
            _item=self.gui.listWidget_playlist.item(0)
            _item.setText(self.m["my_filename"] + self.m["ext"])
            fnt = _item.font()
            fnt.setPointSize(11)
            _item.setFont(fnt)
            playlist.append(self.m["f1"])
            self.m["playlist"] = playlist

        self.gui.listWidget_playlist.setEnabled(False)
        self.gui.listWidget_sourcelist.setEnabled(False)



    def rxhandler(self,_key,_value):
        """
        handles remote calls from other modules via Signal SigRX(_key,_value)
        :param : _key
        :type : str
        :param : _value
        :type : object
        :raises [ErrorType]: [ErrorDescription]
        :return: none
        :rtype: none
        """
        #self.logger.debug("rxhandler playrec key: %s , value: %s", _key,_value)
        #reftime = datetime.now()
        if _key.find("cm_playrec") == 0 or _key.find("cm_all_") == 0:
            #set mdl-value
            self.m[_value[0]] = _value[1]
            if _value[0] == "f1" and _value[1] and not self.m.get("recstate", False):
                # a file opened by the core (File menu): no longer the file of the last recording
                self.m["modality"] = "play"
            if _value[0] in self.PLAYGROUP_KEYS:
                self.update_playgroup_ready()
        if _key.find("cui_playrec") == 0:
            _value[0](_value[1]) #STILL UNCLEAR
        if _key.find("cexex_playrec") == 0  or _key.find("cexex_all_") == 0:
            if  _value[0].find("updateGUIelements") == 0:
                self.updateGUIelements()
            if  _value[0].find("reset_playerbuttongroup") == 0:
                self.reset_playerbuttongroup()
            if  _value[0].find("reset_GUI") == 0:
                self.reset_GUI()
            if  _value[0].find("setplaytimedisplay") == 0:
                self.gui.lineEditCurTime.setText(_value[1])
                self.show_elapsed()
            if  _value[0].find("resetLObias") == 0:
                self.reset_LO_bias()
            if  _value[0].find("apply_station_params") == 0:
                self.apply_station_params(_value[1])
            if  _value[0].find("show_playlist_mode") == 0:
                self.show_playlist_mode()
            if  _value[0].find("relay_playstate") == 0:
                self.SigRelay.emit("cm_all_",["playthreadActive",self.m["playthreadActive"]])
                self.SigRelay.emit("cm_all_",["player_recording",
                                   self.m["playthreadActive"] and self.m["modality"] == "rec"])
            if  _value[0].find("stop_player") == 0:
                self.stop_for_fileswitch()
            if  _value[0].find("start_player") == 0:
                self.start_after_fileswitch()
            if  _value[0].find("updatecurtime") == 0:
                #self.reset_LO_bias()
                #evaltime = datetime.now() - reftime
                #print(f"reached updatecurtime call @ {evaltime}")
                self.updatecurtime(_value[1])
                #evaltime = datetime.now() - reftime
                #print(f"left updatecurtime call @ {evaltime}")
                #print(f"UPDATECURTIME: {_value[1]}")
            if  _value[0].find("showRFdata") == 0:
                if self.gui.core_checkBox_show_spectrum.isChecked():
                    self.showRFdata()
            if  _value[0].find("showFilename") == 0:
                auxi.set_elided_text(self.gui.label_Filename_Player, Path(_value[1]).name)
            if  _value[0].find("listhighlighter") == 0:
                try:
                    self.listhighlighter(_value[1])
                except:
                    pass
            if  _value[0].find("updateotherGUIelements") == 0:
                self.SigRelay.emit("cexex_all_",["updateGUIelements",0])
            if  _value[0].find("timertick") == 0:
                self.playrec_c.SigTimertick.emit() 
                if self.m["recstate"]:
                    self.blinkrec()
                self.countdown()
                if not self.m["ffmpeg_autocheck"]:
                    #print(f"timertick: value of self.m['ffmpeg_autocheck'] {self.m["ffmpeg_autocheck"]}")
                    self.m["ffmpeg_autocheck"] = True
                    self.playrec_c.checkffmpeg_install()
                    pass
            if  _value[0].find("indicate_bufoverflow") == 0:
                self.indicate_bufoverflow()
            if  _value[0].find("addplaylistitem") == 0:
                self.addplaylistitem()
            if  _value[0].find("fillplaylist") == 0:
                self.fillplaylist()            
            if  _value[0].find("logfilehandler") == 0:
                self.logfilehandler(_value[1])
            if  _value[0].find("canvasbuild") == 0 and self.m["SPECDEBUG"]:
                self.canvasbuild(_value[1])
            if  _value[0].find("setgain") == 0:
                print("cb_setgain reached")
                self.cb_setgain()
            #evaltime = datetime.now() - reftime
            #print(f"rxhandler: within function evaltime from entry to finish: {evaltime}")

    def stop_for_fileswitch(self):
        """STOP requested by core before a new file is opened during playback.
        Restart afterwards only if an IQ file was playing; the synthesizer
        modes replace f1 by the dummy 'no_file.dat' at Play.
        """
        self.restart_after_fileswitch = self.m.get("f1", "") != "no_file.dat"
        self.playrec_c.cb_Butt_STOP()

    def start_after_fileswitch(self):
        """Play requested by core once the new file has been opened"""
        if not getattr(self, "restart_after_fileswitch", False):
            return
        self.restart_after_fileswitch = False
        if self.gui.pushButton_Play.isEnabled() and not self.gui.pushButton_Play.isChecked():
            self.gui.pushButton_Play.click()

    def logfilehandler(self,_value):
        if _value is False:
            self.logger.debug("playrec: INACTIVATE LOGGING")
            self.logger.setLevel(logging.ERROR)
        else:
            self.logger.debug("playrec: REACTIVATE LOGGING")
            self.logger.setLevel(logging.DEBUG)

    def jump_to_position(self):
        """
        jump to next player file position
        :param: none
        :type: none
        ...
        :raises: none
        ...
        :return: none
        :rtype: none
        """
        self.m["playprogress"] = self.gui.ScrollBar_playtime.value()
        self.playrec_c.jump_to_position_c()

    def toggleUTC(self):
        if self.gui.checkBox_UTC.isChecked():
            self.m["UTC"] = True #TODO: check if is needed in view, otherwise make local or ebven just pass to 
        else:
            self.m["UTC"] = False
    
    def toggleTEST(self):
        if self.gui.checkBox_TESTMODE.isChecked():
            self.m["TEST"] = True 
        else:
            self.m["TEST"] = False

    def cb_Butt_toggle_playlist(self):
        if self.m["playlist_active"] == False:
            self.gui.pushButton_act_playlist.setChecked(True)
            self.gui.listWidget_sourcelist.setEnabled(True)
            self.gui.listWidget_playlist.setEnabled(True)
            self.m["playlist_active"] = True
        else:
            self.gui.pushButton_act_playlist.setChecked(False)
            self.gui.listWidget_sourcelist.setEnabled(False)
            self.gui.listWidget_playlist.setEnabled(False)
            self.m["playlist_active"] = False

    def playlist_update(self): #TODO: list is only updated up to the just before list change dragged item,
        """
        updates playlist whenever the playlist Widget is changed
        :param: none
        :type: none
        ...
        :raises: none
        ...
        :return: none
        :rtype: none
        """
        #print("playlist updated")

        self.logger.info("playlist_update: playlist updated")
        time.sleep(0.001)
        #get all items of playlist Widget and write them to system_state["playlist"]
        lw = self.gui.listWidget_playlist
        # let lw haven elements in it.
        self.m["playlist"] = []
        for x in range(lw.count()):
            item = lw.item(x)
            self.m["playlist"].append(item.text())
        self.m["playlist_len"] = self.gui.listWidget_playlist.count()

    def cb_setmixer(self):
        '''
        Mixer slider changed: passes the audio overlay level in dB to the running worker
        (relative to audio_mix_level in config_wizard.yaml)
        '''
        self.m["mixer_db"] = self.gui.verticalSlider_Mixer.value()
        self.mixer_save_timer.start()
        if self.m["playthreadActive"] is False:
            return False
        if hasattr(self.playrec_c.playrec_tworker, "set_audio_mix_db"):
            self.playrec_c.playrec_tworker.set_audio_mix_db(self.m["mixer_db"])

    def save_mixer_db(self):
        '''
        stores the Mixer slider value in config_wizard.yaml
        '''
        errorstate, value = auxi.update_configyaml("audio_mixer_db", self.m["mixer_db"])
        if errorstate:
            self.logger.error("save_mixer_db: %s", value)

    def restore_mixer_db(self):
        '''
        sets the Mixer slider to the last value stored in config_wizard.yaml
        '''
        if not hasattr(self.gui, "verticalSlider_Mixer"):   # only in skin 5
            return
        errorstate, value = auxi.fetch_configyaml("audio_mixer_db")
        if errorstate:
            return
        try:
            self.gui.verticalSlider_Mixer.blockSignals(True)
            self.gui.verticalSlider_Mixer.setValue(int(round(float(value))))
        except (TypeError, ValueError):
            self.logger.error("restore_mixer_db: invalid audio_mixer_db: %s", value)
        finally:
            self.gui.verticalSlider_Mixer.blockSignals(False)
        self.m["mixer_db"] = self.gui.verticalSlider_Mixer.value()

    def update_mixer_enabled(self):
        '''
        The Mixer slider is only active in the mixed mode IQ band and audio modulator
        '''
        if hasattr(self.gui, "frame_Mixer"):   # only in skin 5
            self.gui.frame_Mixer.setEnabled(self.m["modulator_type"] == "band_and_audio")

    def cb_setgain(self):
        '''
        Descr
        #TODO
        '''
        self.m["gain"] = 10**((self.gui.verticalSlider_Gain.value() - self.GAINOFFSET)/20)
        self.logger.debug("cb_setgain, gain: %f",self.m["gain"])
        #print(f"cab_set gain gain: {self.m['gain']}")
        if self.m["playthreadActive"] is False:
            return False
        self.playrec_c.playrec_tworker.set_gain(self.m["gain"])   #############TODO ?? what ?


    def popup(self,i):
        """    
        """
        self.yesno = i.text()

    def listhighlighter(self,_index): 
            lw = self.gui.listWidget_playlist
            item = lw.item(_index)
            item.setBackground(QtGui.QColor("lightgreen"))  #TODO: shift to resampler view ???? why ???

    def cb_Butt_toggleplay(self):
        """ 
        toggles the play button between play and pause states


        .. image:: ../../source/images/cb_Butt_toggleplay.svg

        :param: none
        :type: none
        """
        #self.st = self.et
        self.st = time.time()
        self.et = time.time()
        self.logger.debug(f"999 playrec timing segment etime: {self.et-self.st} s: playrec timing base start")
        #print(f"6C segment etime: {et-st} s: relay and updateGUIs of all modules")
        self.playlist_update()
        self.update_LO_bias()
        #TODO TODO TODO: inactivate other tabs
        self.SigActivateOtherTabs.emit("Player","inactivate",["View spectra"])

        if self.gui.pushButton_Play.isChecked():
            if not self.gui.lineEdit_IPAddress.isReadOnly():
                auxi.standard_errorbox("IP address has not been saved yet, please press 'save IP address' and hence confirm the validity of the address ! ")
                return False
            # Determine once whether this is a pure synthesiser (no IQ file needed).
            # Used both in the fileopened gate and in the wavheader section below.
            _dev_name     = self.gui.comboBox_stemlab.itemText(self.m["currentSDRindex"])
            _is_synth_only = (_dev_name.endswith("_modulator") or
                              (self.m.get("modulator_type") == "audio_only" and
                               _dev_name.endswith("_universal")))

            _no_iq_file = (_is_synth_only or ("modulator" in self.m["device_ID_dict"]
                                              and self.m["device_ID_dict"]["modulator"] == "M"))
            if _no_iq_file:
                self.m["fileopened"] = True

            if not self.m["fileopened"]:
                auxi.standard_errorbox("file must be opened before playing") #TODO TODO TODO: good errorhandling with errorstate, value; errorhandler
                self.reset_playerbuttongroup()
                return False

            # LO offset query and bounds check on every IQ-file Play (the file
            # may stay loaded across STOP, the LO offset may have changed)
            if not _no_iq_file:
                if self.gui.radioButton_LO_bias.isChecked():
                    #TODO TODO TODO: replace by query method
                    msg = QMessageBox()
                    msg.setIcon(QMessageBox.Question)
                    msg.setText("Apply LO offset")
                    msg.setInformativeText("center frequency offset is activated, the LO will be shifted by "
                        + str(int(self.m["LO_offset"]/1000)) + " kHz. Do you want to proceed ? If no, please inactivate center frequency offset")
                    msg.setWindowTitle("Apply LO offset")
                    msg.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
                    msg.buttonClicked.connect(self.popup)
                    msg.exec_()
                    if self.yesno == "&No":
                        ###RESET playgroup
                        self.reset_playerbuttongroup()
                        self.reset_LO_bias()
                        return False

                self.gui.radioButton_LO_bias.setEnabled(False)
                # LO/center-freq bounds only relevant when an IQ file defines ifreq
                if not self.playrec_c.LO_bias_checkbounds():
                    self.reset_playerbuttongroup()
                    return False
                self.gui.lineEdit_LO_bias.setEnabled(False)


            if "modulator" in self.m["device_ID_dict"]:
                self.m["modulator"] = True
                if self.m["device_ID_dict"]["modulator"] =="M":
                    #self.activate_samplingparameters(True)
                    self.m["f1"] = "no_file.dat"
                    #gerenate dummy wavheader for modulator mode
                    self.m["wavheader"]["wFormatTag"], self.m["wavheader"]['nBlockAlign'], self.m["wavheader"]['nBitsPerSample'] = 1, 2, 16

                    if self.numeraltest(self.gui.lineEdit_playrec_LO.text(),self.LO_LOW,self.LO_HIGH,"LO value in recorder tab"):
                        self.m["ifreq"] = int(1000*int(self.gui.lineEdit_playrec_LO.text()))
                        self.m["irate"] = int(1000*int(self.gui.comboBox_playrec_targetSR.currentText()))
                        self.m["wavheader"]['centerfreq'] = self.m["ifreq"]     # frequency axis of the monitor
                        self.m["wavheader"]['nSamplesPerSec'] = self.m["irate"]
                        self.m["wavheader"]['nAvgBytesPerSec'] = self.m["irate"]*self.m["wavheader"]['nBlockAlign']
                    else:
                        return False
                if self.m["device_ID_dict"]["modulator"] =="P":
                    if _is_synth_only:
                        # audio_only mode with modulator="P" device: no IQ file loaded,
                        # build dummy wavheader like type "M"
                        self.m["f1"] = "no_file.dat"
                        self.m["wavheader"]["wFormatTag"]    = 1
                        self.m["wavheader"]["nBlockAlign"]   = 2
                        self.m["wavheader"]["nBitsPerSample"] = 16
                        if self.numeraltest(self.gui.lineEdit_playrec_LO.text(), self.LO_LOW, self.LO_HIGH, "LO value in recorder tab"):
                            self.m["ifreq"] = int(1000 * int(self.gui.lineEdit_playrec_LO.text()))
                            self.m["irate"] = int(1000 * int(self.gui.comboBox_playrec_targetSR.currentText()))
                            self.m["wavheader"]["nSamplesPerSec"]  = self.m["irate"]
                            self.m["wavheader"]["nAvgBytesPerSec"] = self.m["irate"] * self.m["wavheader"]["nBlockAlign"]
                        else:
                            return False
                    else:
                        # IQ file present (with or without audio overlay): normal file
                        # playback for the player (time display, scrollbar, jumps,
                        # nextfile chain), as with the universal drivers without "modulator"
                        self.m["modulator"] = False
                        self.m["ifreq"] = self.m["wavheader"]['centerfreq'] + self.m["LO_offset"]
                        self.m["irate"] = self.m["wavheader"]['nSamplesPerSec']
                        self.m["timescaler"] = self.m["wavheader"]['nSamplesPerSec']*self.m["wavheader"]['nBlockAlign']

            elif _is_synth_only:
                # fl2k_universal in audio_only: no IQ file – same dummy setup as type "M"
                self.m["modulator"] = True
                self.m["f1"] = "no_file.dat"
                self.m["wavheader"]["wFormatTag"]    = 1
                self.m["wavheader"]["nBlockAlign"]   = 2
                self.m["wavheader"]["nBitsPerSample"] = 16
                if self.numeraltest(self.gui.lineEdit_playrec_LO.text(), self.LO_LOW, self.LO_HIGH, "LO value in recorder tab"):
                    self.m["ifreq"] = int(1000 * int(self.gui.lineEdit_playrec_LO.text()))
                    self.m["irate"] = int(1000 * int(self.gui.comboBox_playrec_targetSR.currentText()))
                    self.m["wavheader"]["centerfreq"]        = self.m["ifreq"]     # frequency axis of the monitor
                    self.m["wavheader"]["nSamplesPerSec"]    = self.m["irate"]
                    self.m["wavheader"]["nAvgBytesPerSec"]   = self.m["irate"] * self.m["wavheader"]["nBlockAlign"]
                else:
                    return False

            else:
                self.m["modulator"] = False
                self.m["ifreq"] = self.m["wavheader"]['centerfreq'] + self.m["LO_offset"]
                self.m["irate"] = self.m["wavheader"]['nSamplesPerSec']
                self.m["timescaler"] = self.m["wavheader"]['nSamplesPerSec']*self.m["wavheader"]['nBlockAlign']

            if self.m["modulator_type"] != "band_only" and not os.path.exists(self.m["modulator_playlist"]):
                auxi.standard_errorbox(f"station list ({auxi.modulator_playlist_mode()} file) must be opened before playing") #TODO TODO TODO: good errorhandling with errorstate, value; errorhandler
                # restore automatic call of fileopen in this case
                #core_v.cb_open_modulatorplaylist() TODO: relaying command
                self.reset_playerbuttongroup()
                return False
            # IQ band and audio modulator: LO and sample rate are given by the IQ file, all
            # carriers of the station list must lie in its band (the file may have been
            # opened after the station list)
            if self.m["modulator_type"] == "band_and_audio" and not _no_iq_file:
                _stations = parse_station_list(self.m["modulator_playlist"])[0]
                _msg = band_problem(_stations, float(self.m["wavheader"]["centerfreq"]),
                                    float(self.m["wavheader"]["nSamplesPerSec"]))
                if _msg:
                    auxi.standard_errorbox(_msg)
                    self.reset_playerbuttongroup()
                    return False

            errorstate, value = self.playrec_c.checkSTEMLABrates()
            self.st = self.et
            self.et = time.time()
            self.logger.debug(f"999 playrec timing segment etime: {self.et-self.st} s: Segment 2: checked STEMlab rates")

            #if not self.playrec_c.checkSTEMLABrates():
            if errorstate:
                self.playrec_c.errorhandler(value)
                #self.reset_playerbuttongroup() #TODO: probably obsolete because done by errorhandler
                self.SigRelay.emit("cexex_all_",["reset_GUI",0])
                return False
            self.gui.pushButton_Play.setIcon(QIcon("./core/ressources/icons/pause_v4.PNG"))
            self.gui.pushButton_REC.setEnabled(False)
            self.gui.lineEdit_LO_bias.setEnabled(False)
            if self.m["playthreadActive"] == True:
                #self.playrec_c.playrec_tworker.pausestate = False
                self.playrec_c.playrec_tworker.set_pause(False)
            self.st = self.et
            self.et = time.time()
            self.logger.debug(f"999 playrec timing segment etime: {self.et-self.st} s: Segment 3: call play_manager")
            errorstate, value = self.playrec_c.play_manager()
            self.st = self.et
            self.et = time.time()
            self.logger.debug(f"999 playrec timing segment etime: {self.et-self.st} s: Segment 4: play_manager call accomplished")

            if errorstate:
                self.playrec_c.errorhandler(value)
            self.m["pausestate"] = False
            self.m["stopstate"] = False
            self.gui.ScrollBar_playtime.setEnabled(True)
            self.gui.pushButton_adv1byte.setEnabled(True)
        else:
            self.gui.pushButton_Play.setIcon(QIcon("./core/ressources/icons/play_v4.PNG"))
            self.m["pausestate"] = True ##TODO CHECK: necessary ? es gibt ja self.playrec_c.playrec_tworker.pausestate
            if self.m["playthreadActive"] == True:
                #self.playrec_c.playrec_tworker.pausestate = True
                self.playrec_c.playrec_tworker.set_pause(True)
        self.st = self.et
        self.et = time.time()
        self.logger.debug(f"999 playrec timing segment etime: {self.et-self.st} s: relay and updateGUIs of all modules")

        if self.m["errorf"]:
            #auxi.standard_errorbox(self.m["errortxt"])
            return False
        else:
            return True

    def shutdown(self):
        '''
        Returns: nothing
        '''
        self.playrec_c.cb_Butt_STOP()
        self.SigRelay.emit("cexex_xcore",["stoptick",0])
        self.playrec_c.stemlabcontrol.RPShutdown(self.m["sdr_configparams"])
        #TODO TODO TODO: check if it would also be fine to instantiate the stemlabcontrol object only here in the player
        #it is certainly not used in other modules

    def recording_path_checker(self):
        """
        checks, if recording path exists in config_wizard.yaml and if the path exists
        if not: ask for target pathname and store in config.wizard.yaml
        param: none
        type: none
        :raises [none]: [none]
        :return: none
        :rtype: none
        """         
        self.standardpath = os.getcwd()  #TODO: this is a core variable in core model
        try:
            stream = open("config_wizard.yaml", "r")
            self.metadata = yaml.safe_load(stream)
            stream.close()
            self.ismetadata = True
        except:
            self.ismetadata = False
        recfail = False
        if "recording_path" not in self.metadata:
            recfail = True
        elif not os.path.isdir(self.metadata["recording_path"]):
            recfail = True
        if recfail:
            options = QFileDialog.Options()
            options |= QFileDialog.ShowDirsOnly
            self.m["recording_path"] = ""
            while len(self.m["recording_path"]) < 1:
                self.m["recording_path"] = QFileDialog.getExistingDirectory(self.m["QTMAINWINDOWparent"], "Select Recording Directory", options=options)
                if len(self.m["recording_path"]) < 1:
                    auxi.standard_errorbox("Recording path must be defined, please define it by clicking OK !")
            self.logger.debug("playrec recording path: %s", self.m["recording_path"])
            self.metadata["recording_path"] = self.m["recording_path"]
            auxi.keep_dialog_keys(self.metadata)
            stream = open("config_wizard.yaml", "w")
            yaml.dump(self.metadata, stream)
            stream.close()
        else:
            self.m["recording_path"] = self.metadata["recording_path"]
        self.logger.debug("playrec recording button recording path: %s", self.m["recording_path"])
        self.SigRelay.emit("cm_all_",["recording_path",self.m["recording_path"]])
        self.SigRelay.emit("cexex_xcore",["updateConfigElements",0])


    def numeraltest(self,_item,lo_bound,hi_bound,errortextsource):
        """
        checks, if _item is a numeral and if it obeys certain criteria
        criteria:  <lo_bound, >hi bound, 
        param: _item: text to be checked
        type: str
        param: lo_bound: lowest valid value
        type: int
        param: hi_bound: highest valid value
        type: int
        param: errortextsource: text describing the source of the _item
        type: str
        :raises [none]: [none]
        :return: True if succesful, False else
        :rtype: Boolean
        """   
        numeraltest = True
        if not _item.isnumeric():
            numeraltest = False
        _item = _item.replace(".", "")
        if not _item[1:].isdigit(): #TODO: necessary ?
            numeraltest = False
        if numeraltest == False:
            auxi.standard_errorbox(errortextsource + "invalid characters, must be numeric float value !")
            return False
        try:
            tester = float(_item)
        except TypeError:
            #print("plot_res_spectrum: wrong format of TARGET_LO")
            self.logger.error("playrec numeraltest, wrong format")
            auxi.standard_errorbox(errortextsource + "invalid characters, must be numeric float value !")
            return False
        except ValueError:
            #print("plot_res_spectrum: wrong format of TARGET_LO")
            self.logger.error("plot_res_spectrum: wrong format of TARGET_LO")
            auxi.standard_errorbox(errortextsource +"invalid characters, must be numeric float value !")
            #TARGET_LO = self.m["wavheader"]['centerfreq']
            return False
        if (tester < lo_bound) or (tester > hi_bound):
            self.logger.error("plot_res_spectrum: wrong format of TARGET_LO")
            auxi.standard_errorbox(errortextsource + "value exceeds valid bounds !")
            return False
        return True

    def cb_Butt_REC(self):
        """
        Callback function for REC Button; 
        #######################so far dummy, as not yet implemented
        :raises [none]: [none]
        :return: none
        :rtype: none
        """
        if not self.gui.lineEdit_IPAddress.isReadOnly():
            auxi.standard_errorbox("IP address has not been saved yet, please press 'save IP address' and hence confirm the validity of the address ! ")
            return False
        self.SigActivateOtherTabs.emit("Player","inactivate",["View spectra"])
        self.hide_bufoverflow()
        self.recording_path_checker()
        #   self.gui.pushButton_REC.setIcon(QIcon("pause_v4.PNG"))
        # if len(self.m["recording_path"]) == 0:
        #     print("playrec recorderbutton: no rec path defined")
        #     ##TODO TODO TODO: recording path abfragen
        #     return False
        errorstate, value = self.playrec_c.stemlabcontrol.set_rec()
        if errorstate:
            self.playrec_c.errorhandler(value)
        self.m["modality"] = "rec"
        self.gui.checkBox_UTC.setEnabled(False)
        # if self.gui.radioButton_timeract.isChecked():
            # # TODO: activate self.recordingsequence in timerupdate
            #     self.recording_wait = True
            #     return
            #else:
        if self.numeraltest(self.gui.lineEdit_playrec_LO.text(),self.LO_LOW,self.LO_HIGH,"LO value in recorder tab"):
            self.m["ifreq"] = int(1000*int(self.gui.lineEdit_playrec_LO.text()))
            self.m["irate"] = int(1000*int(self.gui.comboBox_playrec_targetSR.currentText()))
        else:
            return False

        errorstate, value = self.playrec_c.generate_recfilename()
        if errorstate:
            self.playrec_c.errorhandler(value)
        # if not self.playrec_c.generate_recfilename():
        #     return False
        else:
            self.m["f1"] = value
        self.updatecurtime(0)
        self.gui.pushButton_FF.setEnabled(False)
        self.gui.pushButton_REW.setEnabled(False)
        self.gui.pushButton_Loop.setEnabled(False)
        self.gui.pushButton_Play.setEnabled(False)
        self.gui.comboBox_playrec_targetSR_2.setEnabled(False)   # no band change during recording
        self.gui.playrec_RECLENGTH_timeEdit.setEnabled(False)    # nor of the duration
        self.gui.playrec_radioButton_RECAUTOSTART.setEnabled(False)   # nor of the autostart
        self.gui.playrec_RECSTART_dateTimeEdit.setEnabled(False)
        self.gui.verticalSlider_Gain.setEnabled(False)
        #experimental usage of Gain in Recording module, not tested ! TODO TODO TODO: text after 11-12-2025 
        if self.m["REC_AGC"]:
            self.gui.verticalSlider_Gain.setEnabled(True)



        #TODO TODO TODO warning if host not reachable
        

        current_datetime = QDateTime.currentDateTime()    
        # Zeit aus dem QTimeEdit-Objekt
        qtimeedit = self.gui.playrec_RECLENGTH_timeEdit
        time_from_qtimeedit = qtimeedit.time()       
        # Zeit aus dem QTimeEdit-Objekt zu aktuellen Datum hinzufügen
        hours = time_from_qtimeedit.hour()
        minutes = time_from_qtimeedit.minute()
        seconds = time_from_qtimeedit.second()
        expected_seconds = hours * 3600 + minutes * 60 + seconds
        self.m["expected_seconds"] = expected_seconds
        self.target_datetime = current_datetime.addSecs(expected_seconds)
        self.gui.playrec_label_REC_duration.setStyleSheet("background-color : yellow")
        font = self.gui.playrec_label_REC_duration.font()
        font.setPointSize(14)
        self.gui.playrec_label_REC_duration.setFont(font)
        errorstate, value = self.playrec_c.recordingsequence(expected_seconds)
        if errorstate:
            self.playrec_c.errorhandler(value)
        self.reftime = datetime.now()
        
        #self.m["recstate"] = True

    def reset_playerbuttongroup(self):
        """

        """
        self.gui.pushButton_Play.setIcon(QIcon("./core/ressources/icons/play_v4.PNG"))
        self.gui.pushButton_Play.setChecked(False)
        self.gui.pushButton_Loop.setChecked(False)
        self.gui.pushButton_REC.setIcon(QIcon("./core/ressources/icons/rec_v4.PNG"))
        self.gui.Label_Recindicator.setEnabled(False)
        self.gui.Label_Recindicator.setStyleSheet(('background-color: rgb(255,255,255)'))
        # playthreadActive is intentionally NOT reset here. This function
        # runs synchronously inside cb_Butt_STOP(), well before the worker
        # thread and its native device teardown have actually finished.
        # Resetting it here let a fast re-Start create a new QThread/worker
        # while the old one (and its still-pending SigFinished -> EOF_manager
        # cleanup) was still in flight, racing the old device's native
        # close and crashing. EOF_manager() now resets it once
        # self.playthread.wait() confirms the old thread is truly done.
        self.SigActivateOtherTabs.emit("Player","activate",[])
        # Keep a real IQ file loaded after STOP/EOF so Play can restart it.
        # Only the synthesizer dummy (f1 = 'no_file.dat', fileopened forced
        # True at Play for modulator/audio_only devices) is unloaded.
        _keep = self.playrec_c.iqfile_keep_loaded()
        self.m["fileopened"] = _keep
        self.SigRelay.emit("cm_all_",["fileopened",_keep])
        self.gui.radioButton_LO_bias.setEnabled(True)
        self.gui.lineEdit_LO_bias.setEnabled(True)
        self.gui.ScrollBar_playtime.setEnabled(False)
        self.gui.pushButton_adv1byte.setEnabled(False)
        self.gui.pushButton_act_playlist.setChecked(False)
        self.gui.listWidget_sourcelist.setEnabled(False)
        self.gui.listWidget_playlist.setEnabled(False)
        self.gui.pushButton_Play.setEnabled(True)
        self.gui.pushButton_FF.setEnabled(True)
        self.gui.pushButton_REW.setEnabled(True)
        self.gui.pushButton_Loop.setEnabled(True)
        self.gui.pushButton_Stop.setEnabled(True)
        self.gui.pushButton_REC.setEnabled(True)
        self.gui.verticalSlider_Gain.setEnabled(True)
        self.m["playlist_active"] = False      # Activate Playlist has been unchecked above
        self.update_playgroup_ready(force=True)
        self.update_bandpreset_enabled()       # 'Preset band' again usable after a recording
        _rx = bool((self.m.get("device_ID_dict") or {}).get("RX"))
        self.gui.playrec_RECLENGTH_timeEdit.setEnabled(_rx)          # 'REC Duration' as well
        self.gui.playrec_radioButton_RECAUTOSTART.setEnabled(_rx)    # 'AUTOSTART' and its time
        self.gui.playrec_RECSTART_dateTimeEdit.setEnabled(
            _rx and self.gui.playrec_radioButton_RECAUTOSTART.isChecked())
        self.gui.playrec_label_REC_duration.setStyleSheet("background-color : lightgray")
        font = self.gui.playrec_label_REC_duration.font()
        font.setPointSize(14)
        self.gui.playrec_label_REC_duration.setFont(font)
        self.gui.checkBox_UTC.setEnabled(True)
        self.m["playlist_active"] = False
        self.gui.lineEditCurTime.setText("")
        if hasattr(self.gui, "label_elapsed"):
            self.gui.label_elapsed.setText("")
        # the modulator playlist stays loaded after STOP (Play resumes with it),
        # so keep showing its name; empty only if no playlist is loaded
        _pl = self.m.get("modulator_playlist", "")
        if hasattr(self.gui, "label_csv_filename"):
            auxi.set_elided_text(self.gui.label_csv_filename, Path(_pl).name if _pl else "")

    def indicate_bufoverflow(self):
        """_indicate if during recording a buffer underflow occurred
        :return: none
        :rtype: none
        """        
        print("playrec RECORDING: bufferoverflow")
        self.gui.label_32.setText("BUF\nUFL")
        self.gui.label_32.setStyleSheet("background-color : red; color : white")
        self.gui.label_32.setToolTip("buffer underflow during recording: data may be missing")
        self.gui.label_32.setEnabled(True)

    def show_elapsed(self):
        """display of the time elapsed since the start of the current file (label_elapsed,
        only skin 5): playback 'Elapsed h:mm:ss / h:mm:ss' (total play time of the file),
        recording 'Elapsed h:mm:ss'; empty without playback/recording or with the modulator"""
        if not hasattr(self.gui, "label_elapsed"):
            return
        fmt = lambda sec: str(ndatetime.timedelta(seconds=int(max(0, sec))))
        if self.m["modulator"] or not self.m["fileopened"]:
            text = ""
        elif self.m["modality"] == "play":
            text = f"Elapsed  {fmt(self.m['curtime'])} / {fmt(self.m.get('playlength', 0))}"
        else:
            text = f"Elapsed  {fmt(self.m['curtime'])}"
        self.gui.label_elapsed.setText(text)

    def rescale_logo(self):
        """scales the logo to the current size of its label, keeping the aspect ratio"""
        logo = getattr(self.gui, "label_LOGO", None)
        if logo is None or getattr(self, "_logo_pixmap", None) is None:
            return
        size = logo.size()
        if size.width() < 2 or size.height() < 2:
            return
        logo.setPixmap(self._logo_pixmap.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def show_playlist_mode(self):
        """names of the station list controls after config_wizard.yaml, key
        modulator_playlist_mode: button 'csv ...'/'m3u ...' (skins 2/3), label
        'csv:'/'m3u:' (skin 5), status tip of the menu entry 'Open station list'"""
        mode = auxi.modulator_playlist_mode()
        if hasattr(self.gui, "pushButton_csvopen"):
            self.gui.pushButton_csvopen.setText(f"{mode} list ...")
        if hasattr(self.gui, "label_13"):
            self.gui.label_13.setText(f"{mode} list:")
        if hasattr(self.gui, "label_48"):
            self.gui.label_48.setText("IQ file:")
        if hasattr(self.gui, "actionPlaylist_open"):
            self.gui.actionPlaylist_open.setStatusTip(f"open modulator playlist ({mode})")

    def apply_station_params(self, params):
        """mode 'audio modulator only': LO and sample rate of the loaded m3u station list
        into the fields REC LO / REC BW (only values the fields can take)"""
        if "lo_hz" in params:
            lo_khz = int(round(params["lo_hz"] / 1000))
            if self.LO_LOW <= lo_khz <= self.LO_HIGH:
                self.gui.lineEdit_playrec_LO.setText(str(lo_khz))
        if "samplerate_hz" in params:
            sr_txt = f"{params['samplerate_hz'] / 1000:g}"
            ix = self.gui.comboBox_playrec_targetSR.findText(sr_txt)
            if ix >= 0:
                self.gui.comboBox_playrec_targetSR.setCurrentIndex(ix)
            else:
                auxi.standard_infobox(f"The sample rate {sr_txt} kHz of the station list is not available "
                                      f"for this device; {self.gui.comboBox_playrec_targetSR.currentText()} kHz "
                                      f"is kept.")

    def fit_combo_popup(self, combo):
        """popup list of the combo box at least as wide as its longest entry"""
        view = combo.view()
        view.setFont(combo.font())          # font roles change the font of the box at runtime
        width = view.sizeHintForColumn(0) + 2 * view.frameWidth()
        if combo.count() > combo.maxVisibleItems():
            width += view.verticalScrollBar().sizeHint().width()
        view.setMinimumWidth(width)

    def eventFilter(self, obj, event):
        """rescales the logo on every size change of its label and when it is shown;
        MODE/SDR combo boxes: popup width before opening, tooltip with the current entry"""
        if event.type() in (QEvent.Resize, QEvent.Show) and getattr(self, "_logo_pixmap", None) is not None \
                and obj is self.gui.label_LOGO:
            self.rescale_logo()
        elif obj in getattr(self, "_popup_combos", ()):
            if event.type() in (QEvent.MouseButtonPress, QEvent.KeyPress):
                self.fit_combo_popup(obj)
            elif event.type() == QEvent.ToolTip:
                obj.setToolTip(obj.currentText())
        return super().eventFilter(obj, event)

    def hide_bufoverflow(self):
        """the buffer underflow indicator (label_32) is only shown after an underflow
        occurred; it stays visible until the next recording is started.
        'Hidden' = empty and transparent: the label keeps its place in the layout,
        so the neighbouring widgets do not move when it appears
        :return: none
        :rtype: none
        """
        self.gui.label_32.setText("")
        self.gui.label_32.setStyleSheet("background-color : transparent")
        self.gui.label_32.setToolTip("")

    def canvasbuild(self,gui):
        """
        sets up a canvas to which the monitoring spectrum is plottet
        :param : gui
        :type : QMainWindow
        :raises [ErrorType]: [ErrorDescription]
        :return: none
        :rtype: none
        """
        # self.cref = auxi.generate_canvas(self,self.gui.gridLayout_10,[13,11,1,2],[-1,-1,-1,-1],gui)
        # self.cref["ax"].tick_params(axis='both', which='major', labelsize=6)
        self.plot_widget = pg.PlotWidget()
        #print(f'#################################### skinhandler: {self.m["skinhandler"][0].reorganize_canvas}')
        
        self.m["skinhandler"][0].reorganize_canvas(gui.gui,self.plot_widget)
       
        #TODO: remove after tests 08-05-2026
        # if self.m["metadata"]["skinindex"] == 0:
        #     self.m["skinhandler"][0].reorganize_canvas(gui.gui,self.plot_widget)
        #     #self.gui.gridLayout_10.addWidget(self.plot_widget,13,11,1,2)
        # elif self.m["metadata"]["skinindex"] == 1:
        #     self.m["skinhandler"][0].reorganize_canvas(gui.gui,self.plot_widget)
        #     #self.gui.gridLayout_10.addWidget(self.plot_widget,13,12,1,2)
        # elif self.m["metadata"]["skinindex"] == 2: 
        #     self.m["skinhandler"][0].reorganize_canvas(gui.gui,self.plot_widget)   
        #     #self.gui.gridLayout_10.addWidget(self.plot_widget,10,12,3,2)
        # elif self.m["metadata"]["skinindex"] == 3:    
        #     self.m["skinhandler"][0].reorganize_canvas(gui.gui,self.plot_widget)
        #     #self.gui.gridLayout_10.addWidget(self.plot_widget,8,13,3,2)
        # else: #default take skin 1
        #     self.m["skinhandler"][0].reorganize_canvas(gui,self.plot_widget)
        #     #self.gui.gridLayout_10.addWidget(self.plot_widget,13,12,1,2)


        self.plot_widget.setMinimumSize(QSize(200, 0))
        self.plot_widget.getAxis('left').setStyle(tickFont=pg.QtGui.QFont('Arial', 6))
        self.plot_widget.getAxis('bottom').setStyle(tickFont=pg.QtGui.QFont('Arial', 6))
        self.plot_widget.setBackground('w')
        self.xdata = np.linspace(0, 10, 100)
        self.ydata = np.sin(self.xdata)
        ymin = -120
        ymax = 0
        self.plot_widget.setYRange(ymin, ymax)
        self.curve = self.plot_widget.plot(self.xdata, self.ydata)
        #xdata = np.linspace(0, 10, 100)
        #ydata = np.sin(xdata)

        # Plot the data in the PlotWidget
        #plot_widget.plot(xdata, ydata)
        #self.gui.gridLayout_10,[13,11,1,2],[-1,-1,-1,-1]
        #layout.addWidget(plot_widget, 0, 0)

    def calc_volume(self, data, normfactor, refvol,mode):
        """_calculate the signal volume from the data segment and return it for presentation in the volume indicator
        the calculation depends on 'mode': if set to 'mean', then 1.5 * RMS value is taken. if set to 'crest' and the crest factor of the signal exceeds 3
        then 1.5 * RMS * crest_factor/3 is returned. This method turned out to be necessary for certain device drivers (like the ADALM2000) in order
        to suppress parasitic signal distortions once the crest factor is too high.
        The method is purely heuristic and may stll be suboptimal. Further tests are pending.

        :param: data: data segment from which the volume is calculated
        :type: numpy array
        :param: normfactor: normalization factor depending on the bit depth of the audio data
        :type: int
        :param: refvol: reference volume for presentation in the volume indicator           
        :type: float    
        :param: mode: mode of volume calculation, either "mean" or "crest"
        :type: str
        :raises [none]: [none]
        :return: errorstate, value; errorstate is False if calculation was successful, True else; value is the calculated volume if errorstate is False, else an error message
        :rtype: tuple (Boolean, float or str)
        """       
        errorstate = False
        value = ""
        
        if mode == "mean":
            value = 1.5*np.std(np.abs(data))/normfactor/refvol
        elif mode == "crest":
            crest_factor = np.max(np.abs(data)) / np.std(data)
            if crest_factor > 3:
                value = 1.5*np.std(np.abs(data))/normfactor/refvol*crest_factor/3
            else:
                value = 1.5*np.std(np.abs(data))/normfactor/refvol
            print(f"crest-factor: {crest_factor}")
        else:
            self.logger.error("calc_volume: invalid mode")
            errorstate = True
            value = "invalid mode for volume calculation"
            print(f"volume: {value}")
        return errorstate, value

    def showRFdata(self):
        """_take over datasegment from player loop worker and caluclate from there the signal volume and present it in the volume indicator
        read gain value and present it in the player Tab on the 'progressbar' Widget 'progressBar_volume'
        Parameters: a = length from top to 0dB tick
        b = length between -80 and 0 dB ticks
        c = length between bottom and -80dB tick
        a+b+c = total length of the indicator and hence of the progress-bar volume 
        GUI Element
        :return: _False if error, True on succes_
        :rtype: _Boolean_
        """
        AGC = 1
        scal_NEW = True #Updating, remove after tests
        if self.m["metadata"]["skinindex"] >= 1:
            scal_Rescaling = True 
        else:
            scal_Rescaling = False
        # geometry scaling; absolute numbers are not relevant, only relative lengths
        #a = #10/139.5 #7/86  
        c = 11/89 #16.5/139.5 #8/86
        b = 72/89 #(139.5 - 10 -16.5)/139.5 #(86 -7 -8)/86

        # if self.m["TEST"]:
        #     return
        self.m["gain"] = self.playrec_c.playrec_tworker.get_gain()
        #print(f"get gain in showRFdata gain: {self.m['gain']}")
        #self.logger.debug("gain from tworker gain to showRFdata: %f",self.m["gain"])
        data = self.playrec_c.playrec_tworker.get_data()
        if len(data) < 256: # skip data monitoring if len(data) < 8, coding for the need of extra fast processing
            #print(f"showRDdata: len(data) = {len(data)} < 256, no data shown")
            return
        #tracking error detector removed, appears in old main module
        s = len(data)
        #print(f"############### playrec recloop data: {data[0]}")
        nan_ix = [i for i, x in enumerate(data) if np.isnan(x)]
        if np.any(np.isnan(data)):
            self.logger.error("show RFdata: NaN found in data, length: %i ,maxval: %f , avg: %f" , len(nan_ix),  np.max(data), np.median(data))
            self.m["stopstate"] = True
            data[nan_ix] = 1e-8*np.ones(len(nan_ix))
        cv = (data[0:s-1:2].astype(np.float32) + 1j * data[1:s:2].astype(np.float32))*self.m["gain"]
        if self.m["wavheader"]['wFormatTag'] == 1:
            normfactor = int(2**int(self.m["wavheader"]['nBitsPerSample']-1))-1
        elif self.m["wavheader"]['wFormatTag']  == 3:
            normfactor = 1 #TODO:future system state
        else:
            auxi.standard_errorbox("wFormatTag is neither 1 nor 3; unsupported Format, this file cannot be processed")
            return False
        
        ####TODO: check spectrum for debugging
      
        if self.m["SPECDEBUG"]:
            if np.std(np.abs(cv)) == 0:
                print({f"************std = {np.std(cv)}, substituting by dummy signal"})
                cv = 1e-10*np.ones(len(cv))
            spr = np.abs(np.fft.fft(cv))

            N = len(spr)
            spr = np.fft.fftshift(spr)/N/normfactor
            # centre and rate of the monitor data: from the driver if it says so (e.g.
            # fl2k audio only: baseband around the carriers), else from the (dummy) header
            _band = getattr(self.playrec_c.playrec_tworker, "get_monitor_band", None)
            _band = _band() if callable(_band) else None
            fc, fs = _band if _band else (self.m["wavheader"]['centerfreq'], self.m["wavheader"]['nSamplesPerSec'])
            flo = fc - fs/2
            freq0 = np.linspace(0,fs,N)
            freq = freq0 + flo
            datax = (np.floor(freq/1000))
            datay = 20*np.log10(spr)
            self.curve.setData(datax, datay)
            #print(f"playrec in showRFdata: first 20 samples: datay : {datay[0:19]}, spr: {spr[0:19]}, freq: {freq[0:19]}, cv: {cv[0:19]}")

        # if self.m["TEST"]:
        #     return
        if scal_NEW:
            if scal_Rescaling:
                span= 103
                c = 16/span
                b = 82/span
            else:
                span =103
            refvol = 0.71
            #vol = 1.5*np.std(np.abs(cv))/normfactor/refvol
            ########## TODO TODO TODO Nickel
            #mode = "crest"
            #mode = "mean"
            if "volume_mode" in self.m["metadata"]:
                mode = self.m["metadata"]["volume_mode"] # volume mode defined in metadata of file, has priority over volume mode defined in device_ID_dict
            else:
                mode = self.m["volume_mode"] #default volume mode if defined in device_ID_dict but not in metadata, otherwise default is "mean"
            errorstate, vol = self.calc_volume(cv, normfactor, refvol, mode)
            print(f"volume-mode: {mode}")
            if errorstate:
                self.logger.error(f"showRFdata: error in calc_volume: {vol}")
                return False

            if np.std(np.abs(cv)) == 0:
                print({f"************std = {np.std(np.abs(cv))}"})
            if vol == 0:
                print({f"************ vol = {vol}"})
                vol = 1e-10
            dBvol = 20*np.log10(vol)
            rawvol = c + b + dBvol/80*b
            if dBvol > 0:
              dispvol = min(100, rawvol*100)
            elif (dBvol < 0) and (dBvol > -span):
              dispvol = rawvol*100
            elif dBvol < -span:
              dispvol = c*0.8*100
            if np.any(np.isnan(dispvol)):
                return
            #print(f"vol: {vol} dB: {dBvol} std: {np.std(cv)/normfactor} dispvol: {dispvol} rv: {np.std(cv)/normfactor}")
            self.gui.progressBar_volume.setValue(int(np.floor(dispvol*10))) 
            if dBvol > -7:
                self.gui.progressBar_volume.setStyleSheet("QProgressBar::chunk "
                        "{"
                            "background-color: red;"
                        "}")
            elif dBvol < -70:
                self.gui.progressBar_volume.setStyleSheet("QProgressBar::chunk "
                        "{"
                            "background-color: yellow;"
                        "}")           
            else:
                self.gui.progressBar_volume.setStyleSheet("QProgressBar::chunk "
                        "{"
                            "background-color: green;"
                        "}")
                
                            # AGC, very simple tracking of the target volume:
            if self.m["AGC"] and (self.m["modality"] == "play" or (self.m["REC_AGC"] and self.m["modality"] != "play")):
                cgain = self.gui.verticalSlider_Gain.value() - self.GAINOFFSET
                if self.m["Reset_AGC"]:
                    self.m["Reset_AGC"] = False
                    #print("REMOVE: showRFdata in playrec: RESET AGC")
                    autocal_factor = self.m["AGC_targetvolume"]/vol
                    cgain = cgain + 20*np.log10(autocal_factor)
                    self.gui.verticalSlider_Gain.setProperty("value", int(np.round(cgain + self.GAINOFFSET)))
                    time.sleep(0.1)
                    print(f"self.mgain: {self.m['gain']}, autocal-factor: {autocal_factor}, targetvol: {self.m['AGC_targetvolume']}, curr vol: {vol}, dBvol: {dBvol}")
                else:
                    deltagain = 3
                    #determine difference from target gain: 
                    #loss = (target_vol - np.std(abs(cv)))/target_vol # can only vary between -1 and +1
                    loss = (self.m["AGC_targetvolume"] - vol)/self.m["AGC_targetvolume"] # can only vary between -1 and +1
                    #correct gain: 
                    cgain += deltagain * loss
                    self.gui.verticalSlider_Gain.setProperty("value", int(np.round(cgain + self.GAINOFFSET)))
                    print(f"cgain: {cgain}, loss: {loss}, targetvol: {self.m['AGC_targetvolume']}, curr vol: {vol}, dBvol: {dBvol}")

        else:
            av = np.abs(cv)/normfactor  #TODO rescale according to scaler from formattag
            refvol = 0.5
            vol = np.mean(av)/refvol
            # make vol a dB value and rescale to 1000
            # 900 = 0 dB
            # 1000 = overload und mache Balken rot
            # min Anzeige = 1 entspricht -100 dB
            dBvol = 20*np.log10(vol)
            dispvol = min(dBvol + 80, 100)
            if np.any(np.isnan(dispvol)):
                return
            self.gui.progressBar_volume.setValue(int(np.floor(dispvol*10))) 
            if dispvol > 80:
                self.gui.progressBar_volume.setStyleSheet("QProgressBar::chunk "
                        "{"
                            "background-color: red;"
                        "}")
            elif dispvol < 30:
                self.gui.progressBar_volume.setStyleSheet("QProgressBar::chunk "
                        "{"
                            "background-color: yellow;"
                        "}")           
            else:
                self.gui.progressBar_volume.setStyleSheet("QProgressBar::chunk "
                        "{"
                            "background-color: green;"
                        "}")




    def updatecurtime(self,increment):             #TODO: check if can be implemented with less ressources need
        """
        _increments time indicator by value in increment, except for 0. 
        With increment == 0 the indicator is reset to 0
        if self.modality == "play":
            - update position slider
            - set file read pointer to new position, |if increment| > 1
        :param : increment
        :type : int
        '''
        :raises [ErrorType]: [ErrorDescription]
        '''
        :return: True/False on successful/unsuccesful operation
        :rtype: bool
        """ 
        if self.m["modulator"]:
            return
        if not self.m["fileopened"]:
            return
        if increment == 0:
            timestr = str(ndatetime.timedelta(seconds=0))
            self.m["curtime"] = 0
            self.gui.lineEditCurTime.setText(timestr)
            self.show_elapsed()
        delta =  datetime.now() - self.lastupdatecurtime
        #print(f"updateurtime microsec: {delta}")
        if delta.microseconds < 10000:
            return
        #print(f"updatecurtime UPDATECURTIME: {increment}")
        #self.m["timescaler"] = self.m["wavheader"]['nSamplesPerSec']*self.m["wavheader"]['nBlockAlign'] #TODO: TEST after 04-02-2025; can be shifted to the instant where the wav ehader is opened
        self.m["playprogress"] = 0 #TODO: always ?
        #time.sleep(0.00001) #TODO why so long ?
        timestr = str(self.m["wavheader"]['starttime_dt'] + ndatetime.timedelta(seconds=self.m["curtime"]))
        #print(f">>>>>>>>>>>>> updatecurtime: wavheaderstarttime: {self.m['wavheader']['starttime_dt']} curtime: {self.m['curtime']}")
        # from the true file size and the same bytes per second as the file positions;
        # stored, so that a jump with the scrollbar uses the same scale (jump_to_position_c)
        playlength = playlength_seconds(self.m)
        self.m["playlength"] = playlength
        if self.m["modality"] == 'play' and self.m["pausestate"] is False:
            if self.m["curtime"] > 0 and increment < 0:
                self.m["curtime"] += increment
            if self.m["curtime"] < playlength and increment > 0:
                self.m["curtime"] += increment
            if playlength > 0:
                self.m["playprogress"] = int(np.floor(1000*(self.m["curtime"]/playlength)))
            else:
                return False
            position_raw = self.m["curtime"]*self.m["timescaler"]
            # absolute file position: start of the data chunk + whole sample frames
            position = data_file_position(self.m, position_raw)
            if increment != -1 and increment != 1 or self.m["timechanged"] == True:
                if self.m["fileopened"] and self.m["playthreadActive"] is True:
                    try:
                        self.prfilehandle = self.playrec_c.playrec_tworker.get_fileHandle()
                        
                    except:
                         #TODO: intro standard errorhandling
                         auxi.standard_errorbox("Cannot activate background thread (tworker), maybe SDR device (STEMLAB ?) is not connected")
                         self.SigRelay.emit("cm_all_",["fileopened",False]) ###TODO: Test after 09-04-2024 !
                         self.SigRelay.emit("cexex_all_",["reset_GUI",0])
                         print("updatecurtime playrec tworker.get4() not callable")
                         return False
                    try:
                        self.prfilehandle.seek(int(position), 0) #TODO: Anpassen an andere Fileformate
                    except:
                        self.logger.error("playrec.updatecurtimer, try, not successful: seek in closed file error")
        else:
            self.m["curtime"] += increment
            timestr = str(ndatetime.timedelta(seconds=0) + ndatetime.timedelta(seconds=self.m["curtime"]))
        if not self.gui.playrec_radioButton_RECAUTOSTART.isChecked():
            self.gui.lineEditCurTime.setText(timestr)
            #TODO TODO TODO: display true time since start of recording in hours!
        self.show_elapsed()
        # not while the user holds the handle: the timer tick would pull it back to the
        # current play position; the new position is taken over on sliderReleased
        if not self.gui.ScrollBar_playtime.isSliderDown():
            self.gui.ScrollBar_playtime.setProperty("value", self.m["playprogress"])
        #self.lastupdatecurtime = datetime.now()
        #elapsed_time = datetime.now() - reftime
        #TODO: remove after tests:
        #print(f"updatecurtime elapsed time: {elapsed_time}")
        return True
    
    
    def reset_LO_bias(self):
        """ Purpose: reset LO bias setting to 0; 
        :param [ParamName]: none
        :type [ParamName]: none
        :raises none
        :return: none
        :rtype: none
        """
        self.gui.radioButton_LO_bias.setChecked(False)
        self.gui.radioButton_LO_bias.setEnabled(True)
        self.m["LO_offset"] = 0
        self.gui.lineEdit_LO_bias.setText("0")
        self.gui.lineEdit_LO_bias.setStyleSheet("background-color: white")

    def update_LO_bias(self,*args):
        """ Purpose: update LO bias setting; 
        check validity of offset value: isnumeric, integer
        *args: optional first argument "verbose": then an errormessage is displayed if LO cannot be changed
               optional second argument "change" or "unchanged": change means that the buttobgroup checkstatus is not changed in case of an error
        :param [ParamName]: args
        :type [ParamName]: str
        :raises none
        :return: True if successful, otherwise False
        :rtype: Boolean
        """

        if len(args) > 0:
            errormode = args[0]
            try:
                changemod = args[1]
            except:
                changemod = "nochange"
                pass
            if self.m["playthreadActive"]: # and (not self.norepeat):
                if errormode.find("verbose") == 0: 
                    auxi.standard_errorbox("LO bias cannot be changed while file is playing")
                if changemod.find("change") == 0:
                    #leave current buttonstate unchanged, because action was triggered by change of checkstatus
                    #self.norepeat = True
                    self.toggle_LO_bias()
                return False
            # else:
            #     self.norepeat = False   
        LObiasraw = self.gui.lineEdit_LO_bias.text().lstrip(" ")
        #print(f"#################### update_LO_bias: LObiasraw: {LObiasraw}")
        if len(LObiasraw) < 1:
            return False
        LObias_sign = 1
        if LObiasraw[0] == "-":
            LObias_sign = -1
            LObias_test = LObiasraw.lstrip("-")
            if len(LObias_test)<1:
                return False
        else:
            LObias_test = LObiasraw
        if LObias_test.isnumeric() == True: 
            i_LO_bias = LObias_sign*int(LObias_test)
        else:
            auxi.standard_errorbox("invalid numeral in center frequency offset field, please enter valid integer value (kHz)")
            self.reset_LO_bias()
            return False
        #transfer to systemstate
        if self.gui.radioButton_LO_bias.isChecked() is True:
            self.m["LO_offset"] = int(i_LO_bias*1000)
            self.m["ifreq"] = int(self.m["wavheader"]['centerfreq'] + self.m["LO_offset"])
        else:
            self.m["LO_offset"] = 0
            self.m["ifreq"] = int(self.m["wavheader"]['centerfreq'] + self.m["LO_offset"])
        return True
    
    def activate_LO_bias(self):
        """ Purpose: handle radiobutton for LO bias setting; 
        (1) highlight LO_lineEdit window
        (2) call update of offset value
        :param [ParamName]: none
        :type [ParamName]: none
        :raises none
        :return: none
        :rtype: none
        """
        #i_LO_bias = 0 ###TODO: activate ???
        self.gui.lineEdit_LO_bias.setStyleSheet("background-color: white")
        #TODO: ACTIVATE LObias check code
        if self.gui.radioButton_LO_bias.isChecked() is True:
            self.gui.lineEdit_LO_bias.setEnabled(True)
            self.gui.lineEdit_LO_bias.setStyleSheet("background-color: yellow")
        else:
            self.gui.lineEdit_LO_bias.setEnabled(False)
            self.gui.lineEdit_LO_bias.setStyleSheet("background-color: white")
        self.update_LO_bias("verbose","change")


    def activate_AGC(self):
        """ Purpose: handle radiobutton for AGC; 
        :param [ParamName]: none
        :type [ParamName]: none
        :raises none
        :return: none
        :rtype: none
        """
        try:
            if self.gui.radioButton_AGC.isChecked() is True:
                self.m["AGC"] = True
            else:
                self.m["AGC"] = False
        except:
            self.m["AGC"] = False

    def toggle_LO_bias(self):
        """ Purpose: toggle status of the radiobuttongoup for LO bias setting; 
        (1) highlight/unhighligt LO_lineEdit
        (2) check/uncheck Radiobutton
        (3) enable/disable LO_lineEdit
        :param [ParamName]: none
        :type [ParamName]: none
        :raises none
        :return: none
        :rtype: none
        """
        if self.gui.radioButton_LO_bias.isChecked() is True:
            self.gui.radioButton_LO_bias.setChecked(False)
            self.gui.lineEdit_LO_bias.setEnabled(False)
            self.gui.lineEdit_LO_bias.setStyleSheet("background-color: white")
        else:
            self.gui.radioButton_LO_bias.setChecked(True)
            self.gui.lineEdit_LO_bias.setEnabled(True)
            self.gui.lineEdit_LO_bias.setStyleSheet("background-color: yellow")


    def editHostAddress(self):     #TODO Check if this is necessary 
        ''' 
        Purpose: Callback for edidHostAddress Lineedit item
        activate Host IP address field and enable saving mode
        Returns: nothing
        '''
        self.gui.lineEdit_IPAddress.setEnabled(True)
        self.gui.lineEdit_IPAddress.setReadOnly(False)
        self.gui.pushButton_IP.clicked.connect(self.set_IP)
        self.gui.pushButton_IP.setText("save IP Address")
        self.gui.pushButton_IP.adjustSize()
        self.IP_address_set = False

    def set_IP(self):
        """ 
        set IP Address and save to config yaml
            disable IP address line
            enable Button for editing address 
        :param: none
        :type: none
        ...
        :raises warning message: Read error if config_wizard.yaml does not exist
        ...
        :return: none
        :rtype: none
        """
        self.m["HostAddress"] = self.gui.lineEdit_IPAddress.text()
        #print("IP address read")
        try:
            stream = open("config_wizard.yaml", "r")
            self.metadata = yaml.safe_load(stream)
            stream.close()
        except:
            auxi.standard_errorbox("Cannot open Config File")
            self.logger.error("cannot get metadata")
            #print("cannot get metadata")
        self.metadata["STM_IP_address"] = self.m["HostAddress"]
        auxi.keep_dialog_keys(self.metadata)
        stream = open("config_wizard.yaml", "w")
        yaml.dump(self.metadata, stream)

        self.gui.lineEdit_IPAddress.setReadOnly(True)
        self.gui.lineEdit_IPAddress.setEnabled(False)
        self.gui.pushButton_IP.clicked.connect(self.editHostAddress)
        self.gui.pushButton_IP.setText("Set IP Address")
        self.gui.pushButton_IP.adjustSize()
        self.SigRelay.emit("cm_xcore",["HostAddress",self.m["HostAddress"]])





    # def play_loop16(self):
    #     """
    #     worker loop for sending data to STEMLAB server
    #     data format i16; 2xi16 complex; FormatTag 1
    #     sends signals:     
    #         SigFinished = pyqtSignal()
    #         SigIncrementCurTime = pyqtSignal()
    #         SigBufferOverflow = pyqtSignal()

    #     :param : no regular parameters; as this is a thread worker communication occurs via
    #     class slots __slots__[i], i = 0...8
    #     __slots__[0]: filename = complete file path pathname/filename Type: str TODO TODO TODO: --> NEW: list
    #     __slots__[1]: timescaler = bytes per second  TODO: rescaling to samples per second would probably be more logical, Type int
    #     __slots__[2]: TEST = flag for test mode Type: bool
    #     __slots__[3]: pause : if True then do not send data; Boolean
    #     __slots__[4]: filehandle: returns current filehandle to main thread Type: filehandle
    #     __slots__[5]: data segment to be returned every second
    #     __slots__[6]: gain, scaling factor for playback
    #     __slots__[7]: formatlist: [formattag blockalign bitpsample]
    #     __slots__[8]: datablocksize
    #     __slots__[9]: fileclose: set to True after closing a file, info to main Thread
    #     """
    #     #print("reached playloopthread")
    #     filename = self.get_filename()
    #     timescaler = self.get_timescaler()
    #     TEST = self.get_TEST()
    #     gain = self.get_gain()
    #     #TODO: self.fmtscl = self.__slots__[7] #scaler for data format        
    #     self.stopix = False
    #     fileHandle = open(filename, 'rb')
    #     self.set_fileclose(False)
    #     #print(f"filehandle for set_4: {fileHandle} of file {filename} ")
    #     self.set_fileHandle(fileHandle)
    #     format = self.get_formattag()
    #     self.set_datablocksize(self.DATABLOCKSIZE)
    #     #print(f"Filehandle :{fileHandle}")

    #     fileHandle.seek(216, 1)  #TODO: other formats than wav SDRUno not supported !
    #     #TODO: if format[0] == 1 and format[2] == 16 
    #     #data = np.empty(self.DATABLOCKSIZE, dtype=np.int16)
    #     #TODO: if format[0] == 1 and format[2] == 32
    #     if format[2] == 16:
    #         data = np.empty(self.DATABLOCKSIZE, dtype=np.int16)
    #     else:
    #         data = np.empty(self.DATABLOCKSIZE, dtype=np.float32) #TODO: check if true for 32-bit wavs wie Gianni's

    #     #print(f"playloop: BitspSample: {format[2]}; wFormatTag: {format[0]}; Align: {format[1]}")
    #     if format[0] == 1:
    #         normfactor = int(2**int(format[2]-1))-1
    #     else:
    #         normfactor = 1
    #     #print(f"normfactor = {normfactor}")
    #     if format[2] == 16 or format[2] == 32:
    #         size = fileHandle.readinto(data)
    #     elif format[2] == 24:
    #         data = self.read24(format,data,fileHandle)
    #         size = len(data)

    #     self.set_data(data)
    #     junkspersecond = timescaler / self.JUNKSIZE
    #     count = 0
    #     # print(f"Junkspersec:{junkspersecond}")
    #     while size > 0 and not self.stopix:
    #         if not TEST:
    #             if not self.get_pause():
    #                 try:
    #                     self.stemlabcontrol.data_sock.send(
    #                                             gain*data[0:size].astype(np.float32)
    #                                             /normfactor)  # send next DATABLOCKSIZE samples
    #                 except BlockingIOError:
    #                     print("Blocking data socket error in playloop worker")
    #                     time.sleep(0.1)
    #                     self.SigError.emit("Blocking data socket error in playloop worker")
    #                     self.SigFinished.emit()
    #                     time.sleep(0.1)
    #                     return
    #                 except ConnectionResetError:
    #                     print("Diagnostic Message: Connection data socket error in playloop worker")
    #                     time.sleep(0.1)
    #                     self.SigError.emit("Diagnostic Message: Connection data socket error in playloop worker")
    #                     self.SigFinished.emit()
    #                     time.sleep(0.1)
    #                     return
    #                 except Exception as e:
    #                     print("Class e type error  data socket error in playloop worker")
    #                     print(e)
    #                     time.sleep(0.1)
    #                     self.SigError.emit(f"Diagnostic Message: Error in playloop worker: {str(e)}")
    #                     self.SigFinished.emit()
    #                     time.sleep(0.1)
    #                     return
    #                 if format[2] == 16 or format[2] == 32:
    #                     size = fileHandle.readinto(data)
    #                 elif format[2] == 24:
    #                     data = self.read24(format,data,fileHandle)
    #                     size = len(data)

    #                 #  read next 2048 samples
    #                 count += 1
    #                 if count > junkspersecond:
    #                     self.SigIncrementCurTime.emit()
    #                     count = 0
    #                     #self.mutex.lock()
    #                     gain = self.get_gain()
    #                     #print(f"diagnostic: gain in worker: {gain}")
    #                     self.set_data(data)
    #                     #self.mutex.unlock()
    #             else:
    #                 #print("Pause, do not do anything")
    #                 time.sleep(0.1)
    #                 if self.stopix is True:
    #                     break
    #         else:
    #             if not self.get_pause():
    #                 #print("test reached")
    #                 if format[2] == 16 or format[2] == 32:
    #                     size = fileHandle.readinto(data)
    #                 elif format[2] == 24:
    #                     data = self.read24(format,data,fileHandle)
    #                     size = len(data)
    #                 #print(f"size read: {size}")
    #                 #print(data[1:10])
    #                 #size = fileHandle.readinto(data)
    #                 time.sleep(0.0001)
    #                 #  read next 2048 bytes
    #                 count += 1
    #                 if count > junkspersecond and size > 0:
    #                     #print('timeincrement reached')
    #                     self.SigIncrementCurTime.emit()
    #                     gain = self.get_gain()
    #                     #print(f"diagnostic: gain in worker: {gain}")
    #                     #print(f"maximum: {np.max(data)}")
    #                     #self.set_data(gain*data)
    #                     self.set_data(data)
    #                     count = 0
    #             else:
    #                 time.sleep(1)
    #                 if self.stopix is True:
    #                     break
    #     #print('worker  thread finished')
    #     self.set_fileclose(True)
    #     self.SigFinished.emit()
    #     #print("SigFinished from playloop emitted")
