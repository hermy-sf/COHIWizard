#IMPORT WHATEVER IS NEEDED
from PyQt5.QtWidgets import *
from PyQt5.QtGui import *
from PyQt5.QtCore import *
from PyQt5 import QtGui
from PyQt5 import QtWidgets, QtGui
import numpy as np
import locale
import os
import logging
from datetime import datetime
import datetime as ndatetime
import matplotlib.pyplot as plt
#import pyfda.pyfdax
from auxiliaries import auxiliaries as auxi
from dev_drivers.playlist_paths import (read_station_m3u_raw, entry_path, parse_frequency,
                                        parse_seconds, is_url)
#from auxiliaries import ffmpeg_installtools as ffinst
import logging
import yaml
import copy
import time
import pytz
import wave
import subprocess
import shutil
import re
import pyqtgraph as pg
#import contextlib
import struct
import soundfile as sf
from scipy.signal import sosfilt, butter, resample
from pathlib import Path
import urllib
import sys
import concurrent.futures
from scipy.optimize import fsolve
import platform
import psutil
import signal


#import io
# import pydub
# from pydub import AudioSegment
#import m3u8
from auxiliaries import WAVheader_tools
from auxiliaries import ffmpeg_installtools
#BUGS:
# recognize if web not connected if htp URL import
# autodetect ffmpeg install and install
# mixed files from http and local wav/mpeg is not working properly
# allow for URL sources to be inserted interactively ??

class modulate_worker(QObject):
    """ worker class for generating modulated signals in a separate thread
    :param : no regular parameters; as this is a thread worker communication occurs via
        __slots__: Dictionary with parameters
    :return : none
    """
    __slots__ = ["carrier_frequencies", "playlists","sample_rate","block_size","cutoff_freq","modulation_depth","output_base_name","exp_num_samples","progress","logger","combined_signal_block","LO_freq","gain", "method_object","silence_duration","filesize_limit","ffmpeg_path","synthesizer_temp_path","autolevel","playlist_continuation_mode"]
    SigFinished = pyqtSignal()
    SigPupdate = pyqtSignal()
    SigMessage = pyqtSignal(str)
    SigError = pyqtSignal(str)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stopix = False #TODO: check if necessary
        self.mutex = QMutex() #TODO: check if necessary
        self.CHUNKSIZE = int(1024**2) #TODO: check if necessary, not used anywhere
        self.AUDIO_MAXAMP = 0.9 #max amplitude of the audio signal
        #self.SILENCE_DURATION = 4   #Default duration of silent periods between subsequent audio files (s)

 
    def set_carrier_frequencies(self,_value):
        self.__slots__[0] = _value
    def get_carrier_frequencies(self):
        return(self.__slots__[0])
    def set_playlists(self,_value):
        self.__slots__[1] = _value
    def get_playlists(self):
        return(self.__slots__[1])
    def set_sample_rate(self,_value):
        self.__slots__[2] = _value
    def get_sample_rate(self):
        return(self.__slots__[2])
    def set_block_size(self,_value):
        self.__slots__[3] = _value
    def get_block_size(self):
        return(self.__slots__[3])
    def set_cutoff_freq(self,_value):
        self.__slots__[4] = _value
    def get_cutoff_freq(self):
        return(self.__slots__[4])
    def set_modulation_depth(self,_value):
        self.__slots__[5] = _value
    def get_modulation_depth(self):
        return(self.__slots__[5])
    def set_output_base_name(self,_value):
        self.__slots__[6] = _value
    def get_output_base_name(self):
        return(self.__slots__[6])
    def set_exp_num_samples(self,_value):
        self.__slots__[7] = _value
    def get_exp_num_samples(self):
        return(self.__slots__[7])
    def set_progress(self,_value):
        self.__slots__[8] = _value
    def get_progress(self):
        return(self.__slots__[8])
    def set_logger(self,_value):
        self.__slots__[9] = _value
    def get_logger(self):
        return(self.__slots__[9])
    def set_combined_signal_block(self,_value):
        self.__slots__[10] = _value
    def get_combined_signal_block(self):
        return(self.__slots__[10])
    def set_LO_freq(self,_value):
        self.__slots__[11] = _value
    def get_LO_freq(self):
        return(self.__slots__[11])
    def set_gain(self,_value):
        self.__slots__[12] = _value
    def get_gain(self):
        return(self.__slots__[12])
    def set_method_object(self,_value):
        self.__slots__[13] = _value
    def get_method_object(self):
        return(self.__slots__[13])
    def set_silence_duration(self,_value):
        self.__slots__[14] = _value
    def get_silence_duration(self):
        return(self.__slots__[14])  
    def set_filesize_limit(self,_value):
        self.__slots__[15] = _value
    def get_filesize_limit(self):
        return(self.__slots__[15])
    def set_ffmpeg_path(self,_value):
        self.__slots__[16] = _value
    def get_ffmpeg_path(self):
        return(self.__slots__[16])
    def set_synthesizer_temp_path(self,_value):
        self.__slots__[17] = _value
    def get_synthesizer_temp_path(self):
        return(self.__slots__[17])
    def set_autolevel(self,_value):
        self.__slots__[18] = _value
    def get_autolevel(self):
        return(self.__slots__[18])
    def set_playlist_continuation_mode(self,_value):
        self.__slots__[19] = _value
    def get_playlist_continuation_mode(self):
        val = self.__slots__[19]
        return val if isinstance(val, int) else 0

    def modulate_terminate(self):
        print("modulate terminate received")
        self.stopix = True

    def start_modulator(self):
        """fetches several parameters from the main thread and starts process_multiple_carriers_blockwise
        emits SigFinished after comletion of the task for triggering termination of the worker thread
        """
        self.logger = self.get_logger()
        self.stopix = False
        carrier_frequencies = self.get_carrier_frequencies()
        playlists = self.get_playlists()
        sample_rate = self.get_sample_rate()
        block_size = self.get_block_size()
        cutoff_freq = self.get_cutoff_freq()
        modulation_depth = self.get_modulation_depth()
        output_base_name = self.get_output_base_name()
        exp_num_samples = self.get_exp_num_samples()
        init_phases = self.generate_multisine_phases(carrier_frequencies)
        #init_phases = init_phases%(np.pi/2)  ###TODO line added acc to fmpeg fast mode, test after 14-12-2025
        self.process_multiple_carriers_blockwise(carrier_frequencies, playlists, sample_rate, block_size, cutoff_freq, modulation_depth, output_base_name, exp_num_samples,init_phases)
        self.SigFinished.emit()

    def resample_audio(self,audio_data, original_rate, target_rate):
        """
        Resample audio data to the target sample rate.
        """
        num_samples = int(len(audio_data) * target_rate / original_rate)
        return resample(audio_data, num_samples)

    def convert_to_mono(self,audio_data, num_channels):
        """
        Convert multi-channel audio to mono by averaging channels.
        """
        if num_channels > 1:
            return np.mean(audio_data, axis=1)
        return audio_data

    def process_block(self,audio_block, sos, zi):
        """Apply the low-pass filter blockwise and maintain filter state (zi)."""
        filtered_block, zi = sosfilt(sos, audio_block, zi=zi)
        return filtered_block, zi
    
    def modulate_signal(self,filtered_signal, carrier_freq, sample_rate, sample_offset, modulation_depth, phase):
        """Modulate the filtered signal onto a carrier frequency with adjustable modulation depth."""
        # time vector based on sample_offset
        t = np.arange(sample_offset, sample_offset + len(filtered_signal)) / sample_rate
        carrier = np.exp(2 * np.pi * 1j *carrier_freq * t + phase * 1j)
        modulated_signal = (1 + modulation_depth * filtered_signal) * carrier
        #print(f"mean modulated signal: {np.mean(modulated_signal)} mean real part: {np.mean(np.real(modulated_signal))} mean imag part: {np.mean(np.imag(modulated_signal))}")
        return modulated_signal
    
    def generate_multisine_phases(self,frequencies):
        """
        Generiert Schröder-Phasen für ein Multisinus-Signal .
        
        Parameters:
        - frequencies: Liste der Frequenzkomponenten (Hz)
        - amplitudes: Liste der Amplituden (gleiche Länge wie frequencies)
        - sampling_rate: Abtastrate (Hz)
        - duration: Dauer des Signals (Sekunden)
        - optimize_phases: Bool, ob Schröder-Phasen genutzt werden sollen
        
        Returns:
        - t: Zeitvektor
        - signal: Multisinus-Signal
        """
        self.__path = os.path.dirname(os.getcwd())
        configpath = os.path.join(self.__path, "config_wizard.yaml")
        schroeder_phase_active = True
        try:
            stream = open("config_wizard.yaml", "r")
            self.metadata = yaml.safe_load(stream)
            stream.close()
            self.ismetadata = True
            if "schroeder_phase_active" in self.metadata:
                schroeder_phase_active = self.metadata["schroeder_phase_active"]
                print(f"schroeder_phase_active from config_wizard.yaml: {schroeder_phase_active}")
        except:
            self.ismetadata = False


        N = len(frequencies)  # Anzahl der Frequenzkomponenten

        phases = np.array([-np.pi * k * (k - 1) / N for k in range(1, N + 1)])
        if self.ismetadata and not schroeder_phase_active:
            print(f"schroeder_phase_active is set to False, using zero phases instead of Schroeder phases")
            phases *= 0
        phases = phases - np.ones(len(phases)) * phases[0]  # subtract first phase --> first carrier is reference with zero phase


        return phases


    def display_signal_level(self,signal):
        """
        calculate the RMS and peak values of a signal
        """

    def get_wav_maxlevel(self,wav_file, carrier_freq, threshold_percentile=95, spike_duration_ms=1):
        """determine expected max signal level of an audio file. Do not consider short spikes with a duration of less than a ms

        :param wav_file: path of the audio file
        :type wav_file: str
        :param threshold_percentile: allowable max signal in % of FSR, defaults to 95
        :type threshold_percentile: int, optional
        :param spike_duration_ms: max duration of a spike (will be ignored then), defaults to 1
        :type spike_duration_ms: int, optional
        :param carrier_freq: carrier frequency
        :type carrier_freq: float
        :return: expected max amp
        :rtype: float
        """
        print(f"file: {Path(wav_file).stem} level checking")
        LO_freq = self.get_LO_freq()
        self.SigMessage.emit(f"auto level @ f {str(np.ceil((carrier_freq + LO_freq)/1000))}: " + Path(wav_file).stem)
        #self.gui.label_audioset_name.setText(f"file: {Path(wav_file).stem} level checking")
        #TODO CHECK last change:data, sample_rate = sf.read(wav_file)
        method_object = self.get_method_object()
        print(f"calling method: {method_object.readsoundfile}, argument: {wav_file}")
                    #TODO TODO TODO LAST: catch error when returned False: Fils not foun o.ä. --> break loop

        errorstatus, a = method_object.readsoundfile(wav_file)
        #TODO CHECK: treat errorstatus correctly
        #if not a:
        if errorstatus:
            self.SigError.emit(str(a))
            self.SigFinished.emit()
            #TODO: make correct errorhandling chain with errorstatus, value and treat in uppermost level !
            return False
        data = a.read()
        sample_rate = a.samplerate
        # convert to Mono, if signal is stereo TODO: check: mean may be lower than individual channel values !
        if len(data.shape) > 1:
            data = data.mean(axis=1)
        # calc absolute amplitudes
        amplitudes = np.abs(data)   
        # calc sample duration in milliseconds
        sample_duration_ms = 1000 / sample_rate
        # calc number of samples which can be considered as 'short peaks'
        max_spike_samples = int(spike_duration_ms / sample_duration_ms)
        # Berechne den Schwellenwert für die Amplitude auf Basis des `threshold_percentile`-Perzentils
        threshold_value = np.percentile(amplitudes, threshold_percentile)
        # Erstelle eine Kopie der Amplituden und setze kurze Spitzen auf Null
        filtered_amplitudes = amplitudes.copy() 
        # Durchlaufe die Amplituden und setze kurze Spitzen unterhalb der max_spike_samples auf 0
        for i in range(1, len(amplitudes) - 1):
            # Wenn eine Amplitude den Schwellenwert überschreitet
            if amplitudes[i] >= threshold_value:
                # Prüfe, ob es eine kurze Spitze ist (alle Amplituden in diesem Bereich überschreiten den Schwellenwert)
                start = max(i - max_spike_samples // 2, 0)
                end = min(i + max_spike_samples // 2, len(amplitudes))
                if np.all(amplitudes[start:end] >= threshold_value):
                    # Setze die Spitzen im Bereich auf 0
                    filtered_amplitudes[start:end] = 0
        # Bestimme die erwartete maximale Amplitude nach Filterung der Spitzen
        expected_max_amp = filtered_amplitudes.max() if filtered_amplitudes.size > 0 else amplitudes.max()
        expected_RMS_amp = filtered_amplitudes.std() if filtered_amplitudes.size > 0 else amplitudes.std()
        #print("ready")
        self.SigMessage.emit("----")
        return expected_max_amp, expected_RMS_amp


    def read_and_process_audio_blockwise(self, file_list, carrier_freq, target_sample_rate, ref_block_size, modulation_depth, zi, sample_offset, current_file_index, file_handles, audio_gain, silence, cumulative_time,sos, phase, playlist_continuation_mode=0):
        """
        Read and process audio blockwise from the current file in the file_list, keeping the file handle open.
        Process only one block and move to the next file when the current one is finished.
        
        Args:
        - file_list: List of audio file paths for the current carrier.
        - carrier_freq: Carrier frequency for modulation.
        - target_sample_rate: Target sample rate for processing.
        - block_size: Size of the audio block to be processed.
        - cutoff_freq: Cutoff frequency for the low-pass filter.
        - modulation_depth: Depth of modulation.
        - zi: Filter state to maintain continuity across blocks.
        - sample_offset: Current sample offset for phase continuity in modulation.
        - current_file_index: Index of the current file in the file_list.
        - file_handles: Dictionary of file handles to keep files open.
        : type: dict
        - silence: flag which states whether the current block should be silent (zero audio for pauses between audio files)
        - cumulative_time: time of silence which has passed for this carrier so far

        Returns:
        - modulated_output: Modulated block of audio.
        - zi: Updated filter state.
        - sample_offset: Updated sample offset.
        - current_file_index: Updated file index (incremented if necessary).
        - silence: updated flag which states if there should remain silence at the moment
        - cumulative_time: updated time of silence which has passed for this carrier so far
        """
        #print(f"read_and_process_audio_blockwise; current_file_index: {current_file_index}, carrier_freq {carrier_freq}")
        #sos = butter(4, cutoff_freq, btype='low', fs=target_sample_rate, output='sos')
        reference_sample_rate = 44100 #56000#
        #print(f"carrier-freq: {carrier_freq}")
        threshold_percentile=95
        #define characteristics of outliers (short spikes)
        spike_duration_ms=1
        while current_file_index < len(file_list):
            file_path = file_list[current_file_index]

            # check if file open, if not: check level and power statistics, afterwards open the file and save the handles
            if (current_file_index not in file_handles) and (not silence):
                #print(f"############### index: {current_file_index} file_handles: {file_handles}, file path: {file_path}")
                print(carrier_freq)
                max_level, RMS_amp = self.get_wav_maxlevel(file_path, carrier_freq, threshold_percentile, spike_duration_ms)
                audio_gain = self.AUDIO_MAXAMP/max_level
                self.logger.debug(f"Audiofile {file_path} max_level: {max_level}, RMS_amp: {RMS_amp}, audio_gain auto: {audio_gain}")
                #file_handles[current_file_index] = sf.SoundFile(file_path, 'r')
                method_object = self.get_method_object()
               
                errorstatus, value = method_object.readsoundfile(file_path)
                file_handles[current_file_index] = value
                #TODO CHECK: read errorstatus and react
                #if not file_handles[current_file_index]:
                if errorstatus:
                    #TODO TODO TODO: connect errormessage method to SigError
                    self.SigError.emit(str(value))
                    self.SigFinished.emit()
                    return False

            if silence:
                # generate zero audio block for silence between subsequent audio files
                original_sample_rate = 44100
                block_size = int(np.floor(ref_block_size *  original_sample_rate / reference_sample_rate))
                audio_block = np.zeros(block_size)
                num_channels = 1
                cumulative_time += block_size/original_sample_rate
                #print(f"make silence block at carrier {carrier_freq} until {cumulative_time}, silence value got from caller: {silence}, block_size: {block_size}, ref_block_size : {ref_block_size },  original_sample_rate : {original_sample_rate }, ")
                self.logger.debug(f"read_and_process_audio_blockwise: make silence block at carrier {carrier_freq} until {cumulative_time}, silence flag got from caller: {silence}, duration: {self.get_silence_duration()} , block_size: {block_size} , reference_sample_rate: {reference_sample_rate}, ref_block_size : {ref_block_size },  original_sample_rate : {original_sample_rate }")
                # check if silence has already reached maximum length
                if cumulative_time >= self.get_silence_duration():
                    silence = False
                    cumulative_time = 0
            else:    
                #print(f"#####nextsegment##### index: {current_file_index} file_handles: {file_handles}, file path: {file_path}")
                # read next audio block from audio file
                f = file_handles[current_file_index]
                #print(f"#####nextsegment##### index: {current_file_index} cur file_handles: {f}")
                original_sample_rate = f.samplerate
                num_channels = f.channels
                #TODO: 
                block_size = int(np.floor(ref_block_size * original_sample_rate / reference_sample_rate))
                audio_block = f.read(block_size)

            self.logger.debug(f"read_and_process_audio_blockwise: check audio block end: : {len(audio_block) == 0 and not silence}")
            if len(audio_block) == 0 and not silence:
                # Audio file is finished, close file and open next one
                print(f"close file {file_path} with index {current_file_index}; open next in list")
                f.close()

                if file_path.find("http://")>=0 or file_path.find("https://")>=0:
                    temp_file = Path(file_path).stem + ".wav"
                    #print(f"oooooooooo>>>>> worker, jump to next file, localize temp aud file {temp_file}")
                    if os.path.isfile(temp_file):
                        os.remove(temp_file)
                        #print(f"oooooooooo>>>>> worker, jump to next file, remove temp aud file {temp_file}")

                del file_handles[current_file_index]  # remove Handle
                current_file_index += 1
                silence = True
                self.logger.debug(f"read_and_process_audio_blockwise: before continue set silence : {silence}")

                continue  # do not modulate, continue with the next audio file
            self.logger.debug(f"read_and_process_audio_blockwise: after continue track silence : {silence}")

            # Mono-conversion
            audio_block = audio_gain * self.convert_to_mono(audio_block, num_channels)
            #zero pad audio block to blocksize
            if len(audio_block) < block_size:
                delta = block_size - len(audio_block)
                aux = np.zeros(block_size)
                #print(f"zeropad audio block, pad length = {delta}, len audioblock: {len(audio_block)}" )
                aux[0 : len(audio_block)] = audio_block
                audio_block = aux
            # Resamplingif required
            ##### TODO: entry point for ffmpeg version: pass audio directly to ffmpeg
            if original_sample_rate != target_sample_rate:
                audio_block = self.resample_audio(audio_block, original_sample_rate, target_sample_rate)

            # Low-pass-filter audio signal
            filtered_block, zi = self.process_block(audio_block, sos, zi)

            # modulate to carrier
            #phase = 0
            modulated_block = self.modulate_signal(filtered_block, carrier_freq, target_sample_rate, sample_offset, modulation_depth, phase)
            # update sample_offset for next block
            sample_offset += len(modulated_block)

            #TODO: here end of ffmpeg, which returns the modulated block directly
            self.logger.debug(f"return from read_and_process_audio_blockwise: silence : {silence}")

            return modulated_block, zi, sample_offset, current_file_index, audio_gain, silence, cumulative_time
        
        if playlist_continuation_mode == 2 and len(file_list) > 0:
            # Playlist exhausted — restart from beginning (Mode 2)
            for handle in list(file_handles.values()):
                try:
                    handle.close()
                except Exception:
                    pass
            file_handles.clear()
            return self.read_and_process_audio_blockwise(
                file_list, carrier_freq, target_sample_rate, ref_block_size, modulation_depth,
                zi, sample_offset, 0, file_handles, audio_gain, False, 0, sos, phase,
                playlist_continuation_mode=0)
        return None, zi, sample_offset, current_file_index, audio_gain, silence, cumulative_time

    def process_multiple_carriers_blockwise(self, carrier_frequencies, playlists, sample_rate, block_size, cutoff_freq, modulation_depth, output_base_name, exp_num_samples, phases):
        """_summary_
        Process audio from multiple playlists blockwise, each corresponding to a different carrier frequency.
        Write the combined output to multiple WAV files if the 2 GB limit is exceeded.

        :param carrier_frequencies: list of carrier frequencise
        :type carrier_frequencies: list of float
        :param playlists: _description_
        :type playlists: _type_
        :param sample_rate: sample rate
        :type sample_rate: float
        :param block_size: size of one data block for modulation
        :type block_size: int
        :param cutoff_freq: cutoff frequency of the lowpass filter for audio before modulation
        :type cutoff_freq: float
        :param modulation_depth: _description_
        :type modulation_depth: _type_
        :param output_base_name: _description_
        :type output_base_name: _type_
        :param exp_num_samples: expected number of samples
        :type exp_num_samples: integer
        """
        print(f"#######################  carrier frequencies: {carrier_frequencies}")
        self.set_progress(0)
        self.logger.debug(f"process_multiple_carriers_blockwise; carrier_frequencies:{carrier_frequencies}")
        self.stopix = False
        playlist_continuation_mode = self.get_playlist_continuation_mode()
        self.logger.debug(f"process_multiple_carriers_blockwise: playlist_continuation_mode={playlist_continuation_mode}")
        max_file_size = self.get_filesize_limit() #2 * 1024**3  # 2 GB in bytes
        self.logger.debug(f"process_multiple_carriers_blockwise: max filesize set to: {max_file_size}")
        self.logger.debug(f"process_multiple_carriers_blockwise: expected overall filesize: {4*exp_num_samples}")
        max_samples_per_file = max_file_size // 4  # complex 16-bit PCM = 4 bytes per sample
        perc_progress_old = 0
        # Initialize filter states for each carrier
        filterorder = 12
        sos = butter(filterorder, cutoff_freq, btype='low', fs=sample_rate, output='sos')
        num_sections = sos.shape[0]  # calc number of section, corresp to order / 2
        zis = [np.zeros((num_sections, 2)) for _ in carrier_frequencies]  # Filter state buffer for each carrier (4th order filter)

        # Initialize sample_offset and current_file_index for each carrier
        sample_offsets = [0] * len(carrier_frequencies)
        current_file_indices = [0] * len(carrier_frequencies)  # Track current file index for each carrier
        self.logger.debug(f"process_multiple_carriers_blockwise: synthesizer worker carrier frequencies: {carrier_frequencies}")
        # Initialize file_handles as a list of empty dictionaries for each carrier
        file_handles = [{} for _ in carrier_frequencies] 
        total_samples_written = 0
        overall_samples_written = 0
        file_index = 0
        # Open first output file to write combined signal blockwise
        output_file_name = f"{output_base_name}_{file_index}.wav"
        out_file = self.open_iq_file(output_file_name)
        done = False
        #generate starting timestamp for wavheader
        next_starttime = datetime.now()
        next_starttime = next_starttime.astimezone(pytz.utc)
        self.logger.debug(f"process_multiple_carriers_blockwise: synthesizer worker sample rate before modulating: {sample_rate}")
        audio_gain = np.zeros(len(playlists))
        cumulative_time = np.zeros(len(playlists))
        silence = [False] * len(playlists)
        while not done:
            reftime = time.time()
            if self.stopix is True:
                break
            combined_signal_block = None  # Buffer for combined signal block
            done = True  # Assume done unless we find more data
            # Process each carrier for the current block
            for i, (carrier_freq, zi, phase) in enumerate(zip(carrier_frequencies, zis, phases)):
                #print(f"filehandles in modulate_worker, process mult carr blw: {file_handles}")
                if self.stopix is True:
                    break
                #print(f">>>>>>>>>>>>> process mult carr block, carrier_freq: {carrier_freq}, phase {phase}: silence: {silence} ")
                modulated_block, new_zi, sample_offsets[i], current_file_indices[i], audio_gain[i], silence[i], cumulative_time[i] = self.read_and_process_audio_blockwise(playlists[i], carrier_freq*1000, sample_rate, block_size, modulation_depth, zi, sample_offsets[i], current_file_indices[i], file_handles[i], audio_gain[i], silence[i], cumulative_time[i],sos, phase, playlist_continuation_mode)
                #self.logger.debug(f"slow process_multiple_carriers_blockwies: Schröder phase : {phase} @ sampling rate: {sample_rate} and and silence_duration: {silence[i]}, carrier_freq: {carrier_freq}")

                if modulated_block is None: #--> end of Playlist has been reached
                    self.logger.debug(f"process mult carr block: playlist ended at {carrier_freq}, continuation_mode={playlist_continuation_mode}")
                    if playlist_continuation_mode == 1:
                        # Mode 1: keep unmodulated carrier running
                        audio_block = np.zeros(block_size)
                        modulated_block = self.modulate_signal(audio_block, carrier_freq*1000, sample_rate, sample_offsets[i], modulation_depth, phase)
                        sample_offsets[i] += len(modulated_block)
                        zis[i] = new_zi
                        self.logger.debug(f"process mult carr block: unmodulated carrier at {carrier_freq}")
                    else:
                        # Mode 0: carrier off; Mode 2: reset handled in read_and_process_audio_blockwise, this is its fallback
                        continue
                # Dynamically adjust combined signal block size based on modulated block size

                if combined_signal_block is None or len(combined_signal_block) < len(modulated_block):
                    
                    self.logger.debug(f"process_multiple_carriers_blockwise: modulated block is None or short  @ t = {sample_offsets[i]}, carrier = {i}")
                    if combined_signal_block is None:
                        combined_signal_block = np.zeros(len(modulated_block), dtype = np.complex128)
                        pass
                    else:
                        self.logger.debug(f"process_multiple_carriers_blockwise: modulated block is None or short len = {len(combined_signal_block)}, ZEROPAD")
                        self.logger.debug(f"process_multiple_carriers_blockwise: None/shortlen: diff len combined block -len mod block: {len(combined_signal_block) - len(modulated_block)}")
                        difflen = len(modulated_block) - len(combined_signal_block)  
                        zero_padding = np.zeros(difflen, dtype=np.complex128)
                        combined_signal_block = np.concatenate((combined_signal_block, zero_padding))
                    ######combined_signal_block = np.zeros(len(modulated_block), dtype = np.complex128)
                gain = self.get_gain()
                if np.abs(len(combined_signal_block) - len(modulated_block)) > 0:
                    #print(f"modulated block std gain*mb = {np.std(gain*modulated_block)} , gain = {gain} @ t = {sample_offsets[i]}, carrier = {i}")
                    #print(f"diff len combined block -len mod block: {len(combined_signal_block) - len(modulated_block)}")
                    self.logger.debug(f"process_multiple_carriers_blockwise: modulated block std gain*mb = {np.std(gain*modulated_block)} , gain = {gain} @ t = {sample_offsets[i]}, carrier = {i}")
                    self.logger.debug(f"process_multiple_carriers_blockwise: diff len combined block -len mod block: {len(combined_signal_block) - len(modulated_block)}")
                combined_signal_block[:len(modulated_block)] += gain * modulated_block
                LO_freq = self.get_LO_freq()
                self.SigMessage.emit(f"###modulating at carrier: {str(carrier_freq + LO_freq/1000)}")
                if np.std(gain*modulated_block) < 1e-3:
                    #print(f"modulated block is zero, std gain*mb = {np.std(gain*modulated_block)} , gain = {gain} @ t = {sample_offsets[i]}")   
                    self.logger.debug(f"process_multiple_carriers_blockwise: modulated block is zero, std gain*mb = {np.std(gain*modulated_block)} , gain = {gain} @ t = {sample_offsets[i]}")   
                # If we processed any blocks, we're not done
                done = False

                # Update filter state for this carrier
                zis[i] = new_zi

            # If all files are done, break the loop
            if done:
                break
            
            if self.stopix is True:
                break

            # Write the combined block to the current output file
            samples_to_write = len(combined_signal_block)
            #TODO: not exactly closing at 2GB, this is sometimes unconvenient
            if samples_to_write + total_samples_written > max_samples_per_file:
                # If the file exceeds 2GB, close the current file, enter the wav-header and start a new one
                out_file.close()
                filesize = self.IQ_DATA_OFFSET + total_samples_written*4
                self.logger.debug(f"process_multiple_carriers_blockwise: next starttime {next_starttime}")
                output_file_name_wavheader = output_file_name
                file_index += 1
                output_file_name = f"{output_base_name}_{file_index}.wav"
                filesize_towav = min(2 * 1024**3, filesize)
                next_starttime = self.wav_header_generator(output_file_name_wavheader,filesize_towav,sample_rate,next_starttime,output_file_name)
                print("wavheader written")
                out_file = self.open_iq_file(output_file_name)
                total_samples_written = 0  # Reset the sample counter for the new file

        
            #convert complex 128 into 2 x float 64
            lend=2*len(combined_signal_block)
            #TODO check if carrier zero gap arises here
            block_to_write = np.zeros(lend)
            block_to_write[1::2] = np.imag(combined_signal_block)
            block_to_write[0::2] = np.real(combined_signal_block)
            try:
                # float -> PCM_16 like soundfile did before, but clipped instead of wrapped
                out_file.write(np.clip(np.rint(block_to_write*32767), -32768, 32767).astype('<i2').tobytes())
            except:
                print("write error")
            total_samples_written += samples_to_write
            overall_samples_written += samples_to_write
            perc_progress = 100*overall_samples_written / exp_num_samples
            if perc_progress - perc_progress_old > 0.1:
                perc_progress_old = perc_progress
                self.set_progress(perc_progress)
                self.set_combined_signal_block(combined_signal_block)
                self.SigPupdate.emit()
                if perc_progress > 100:
                    break
            deltatime = time.time() - reftime
            #print(f"block with size : {block_size} written, time: {deltatime}")            
        # Close the final output file
        out_file.close()
        filesize = self.IQ_DATA_OFFSET + total_samples_written*4
        self.logger.debug(f"synthesizer modulate: filesize last out file: {filesize}")

        output_file_name_wavheader = output_file_name
        self.wav_header_generator(output_file_name_wavheader,filesize,sample_rate,next_starttime,"")
        self.logger.debug(f"write last wavheader into {output_file_name_wavheader}")
        # file names: <base>_0.wav, <base>_1.wav, ... also for a single file (as in FAST mode)
        
        #TODO : Check if already completely o.k. ! write true SDRUno-Header into the first 216 bytes of the closed file
        for file_handle_dict in file_handles:
            for handle in file_handle_dict.values():
                handle.close()
        self.logger.debug(f"synthesizer modulate task completed")

    IQ_DATA_OFFSET = 216    # space for the auxi header, see auxiliaries.write_sdruno_header

    def open_iq_file(self, output_file_name):
        """open a raw output file whose first IQ_DATA_OFFSET bytes are reserved (zeros) for the auxi
        header written by wav_header_generator at the end; a 44 byte header as written by soundfile
        cannot be overwritten by an auxi header without shifting the samples"""
        out_file = open(output_file_name, 'wb')
        out_file.write(b'\x00' * self.IQ_DATA_OFFSET)
        return out_file

    def wav_header_generator(self, output_file_name, filesize,sample_rate, starttime, next_output_file_name):
        """generate wavheader for output_file_name:
        :param: output_file_name
        """
        LO_freq = self.get_LO_freq()
        playtime = filesize/4/sample_rate
        self.mutex.lock()
        self.logger.debug(f"wav_header_generator: playtime of file {playtime}")
        self.logger.debug(f"wav_header_generator: calculated filesize of file {filesize}")
        #generate basic SDR wavheader
        wavheader = WAVheader_tools.basic_wavheader(self,0,int(np.floor(sample_rate)),LO_freq,16,filesize,starttime)
        wavheader["starttime"] = [starttime.year, starttime.month, 0, starttime.day, starttime.hour, starttime.minute, starttime.second, int(starttime.microsecond/1000)]  
        wavheader["starttime_dt"] = starttime
        wavheader["stoptime_dt"] = wavheader["starttime_dt"] + ndatetime.timedelta(seconds = np.floor(playtime))
        spt = wavheader["stoptime_dt"] 
        wavheader["stoptime"] = [spt.year, spt.month, 0, spt.day, spt.hour, spt.minute, spt.second, int(spt.microsecond/1000)] 
        wavheader["nextfilename"] = Path(next_output_file_name).stem + Path(next_output_file_name).suffix
        self.logger.debug(f"wav_header_generator: wavheader {wavheader}")

        WAVheader_tools.write_sdruno_header(self,output_file_name,wavheader,True) ##TODO TODO TODO Linux conf: self.m["f1"],self.m["wavheader"] must be in Windows format
        self.mutex.unlock()
        return wavheader["stoptime_dt"]

class modulate_worker_ffmpeg(QObject):
    """ worker class for generating modulated signals in a separate thread with ffmpeg
    :param : no regular parameters; as this is a thread worker communication occurs via
        __slots__: Dictionary with parameters
    :return : none
    """
    __slots__ = ["carrier_frequencies", "playlists","sample_rate","block_size","cutoff_freq","modulation_depth","output_base_name","exp_num_samples","progress","logger","combined_signal_block","LO_freq","gain", "method_object","silence_duration","filesize_limit","ffmpeg_path","synthesizer_temp_path", "autolevel","playlist_continuation_mode"]
    SigFinished = pyqtSignal()
    SigPupdate = pyqtSignal()
    SigMessage = pyqtSignal(str)
    SigError = pyqtSignal(str)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stopix = False #TODO: check if necessary
        self.mutex = QMutex() #TODO: check if necessary
        self.CHUNKSIZE = int(1024**2) #TODO: check if necessary, not used anywhere
        self.AUDIO_MAXAMP = 0.9 #max amplitude of the audio signal
        #self.SILENCE_DURATION = 4   #Default duration of silent periods between subsequent audio files (s)
        self.lastround = True #init True for the case of old low-res ffmpeg (old code)
        self.HIRES = False #Test label for activating hi res ffmpeg modulation
        try:
            stream = open("config_wizard.yaml", "r")
            metadata = yaml.safe_load(stream)
            stream.close()
            self.HIRES =metadata["HIRES_ffmpeg"]
        except:
            pass

    def set_carrier_frequencies(self,_value):
        self.__slots__[0] = _value
    def get_carrier_frequencies(self):
        return(self.__slots__[0])
    def set_playlists(self,_value):
        self.__slots__[1] = _value
    def get_playlists(self):
        return(self.__slots__[1])
    def set_sample_rate(self,_value):
        self.__slots__[2] = _value
    def get_sample_rate(self):
        return(self.__slots__[2])
    def set_block_size(self,_value): #NOT NEEDED
        self.__slots__[3] = _value
    def get_block_size(self):#NOT NEEDED
        return(self.__slots__[3])
    def set_cutoff_freq(self,_value):
        self.__slots__[4] = _value
    def get_cutoff_freq(self):
        return(self.__slots__[4])
    def set_modulation_depth(self,_value):
        self.__slots__[5] = _value
    def get_modulation_depth(self):
        return(self.__slots__[5])
    def set_output_base_name(self,_value):
        self.__slots__[6] = _value
    def get_output_base_name(self):
        return(self.__slots__[6])
    def set_exp_num_samples(self,_value):
        self.__slots__[7] = _value
    def get_exp_num_samples(self):
        return(self.__slots__[7])
    def set_progress(self,_value):
        self.__slots__[8] = _value
    def get_progress(self):
        return(self.__slots__[8])
    def set_logger(self,_value):
        self.__slots__[9] = _value
    def get_logger(self):
        return(self.__slots__[9])
    def set_combined_signal_block(self,_value):
        self.__slots__[10] = _value
    def get_combined_signal_block(self):
        return(self.__slots__[10])
    def set_LO_freq(self,_value):
        self.__slots__[11] = _value
    def get_LO_freq(self):
        return(self.__slots__[11])
    def set_gain(self,_value):
        self.__slots__[12] = _value
    def get_gain(self):
        return(self.__slots__[12])
    def set_method_object(self,_value):
        self.__slots__[13] = _value
    def get_method_object(self):
        return(self.__slots__[13])
    def set_silence_duration(self,_value):
        self.__slots__[14] = _value
    def get_silence_duration(self):
        return(self.__slots__[14])  
    def set_filesize_limit(self,_value):
        self.__slots__[15] = _value
    def get_filesize_limit(self):
        return(self.__slots__[15])
    def set_ffmpeg_path(self,_value):
        self.__slots__[16] = _value
    def get_ffmpeg_path(self):
        return(self.__slots__[16])
    def set_synthesizer_temp_path(self,_value):
        self.__slots__[17] = _value
    def get_synthesizer_temp_path(self):
        return(self.__slots__[17])
    def set_autolevel(self,_value):
        self.__slots__[18] = _value
    def get_autolevel(self):
        return(self.__slots__[18])
    def set_playlist_continuation_mode(self,_value):
        self.__slots__[19] = _value
    def get_playlist_continuation_mode(self):
        val = self.__slots__[19]
        return val if isinstance(val, int) else 0

    def modulate_terminate(self):
        print("modulate terminate received")
        self.stopix = True

    def generate_multisine_delays(self,frequencies,sampling_rate,alignment=4):
        """
        Generates Schröder phases for a multisine signal and convert them to delays in Samples.
        The phases are shifted so that the first entry is zero (reference phase)
        :param: frequencies: List of frequency components (Hz) 
        :type: list
        :param: sampling_rate (S/s)
        :type: int 
        :param: alignment: block alignment: typical 4
        :type: int
        :return: delays: Array of delays in samples
        :rtype: np.ndarray
        :return: phases: Array of Schröder phases
        :rtype: np.ndarray
        """


        self.__path = os.path.dirname(os.getcwd())  # TODO: this is a core variable in core model
        configpath = os.path.join(self.__path, "config_wizard.yaml")
        schroeder_phase_active = True
        try:
            stream = open("config_wizard.yaml", "r")
            self.metadata = yaml.safe_load(stream)
            stream.close()
            self.ismetadata = True
            if "schroeder_phase_active" in self.metadata:
                schroeder_phase_active = self.metadata["schroeder_phase_active"]
                print(f"schroeder_phase_active from config_wizard.yaml: {schroeder_phase_active}")
        except:
            self.ismetadata = False
            print(f"config_wizard.yaml not found, using default settings for schroeder_phase_active: {schroeder_phase_active}")
   
        N = len(frequencies)  # Anzahl der Frequenzkomponenten
        phases = np.array([-np.pi * k * (k - 1) / N for k in range(1, N + 1)])
        phases = phases - np.ones(len(phases)) * phases[0]  # subtract first phase --> first carrier is reference with zero phase
        if self.ismetadata and not schroeder_phase_active:
            print(f"schroeder_phase_active is set to False, using zero phases instead of Schroeder phases")
            phases *= 0

        #
        #convert to delays
        delays = np.zeros(len(phases))
        for i in range(len(phases)):
            delays[i] = (phases[i] * sampling_rate * alignment) / (2 * np.pi * frequencies[i] )
            #round to nearest alignment
            delays[i] = int(np.round(delays[i] / alignment) * alignment)
        return delays, phases

# ph = w * T = w * ts * N / alignment = w/fs*N/alignment
# N = ph * fs * alignment/ (w )

    def start_modulator(self):
        """fetches several parameters from the main thread and starts process_multiple_carriers_ffmpeg
        emits SigFinished after comletion of the task for triggering termination of the worker thread
        """
        print("ffmpeg start modulator reached")
        self.logger = self.get_logger()
        self.stopix = False
        carrier_frequencies = self.get_carrier_frequencies()
        playlists = self.get_playlists()
        sample_rate = self.get_sample_rate()
        #block_size = self.get_block_size()
        cutoff_freq = self.get_cutoff_freq()
        modulation_depth = self.get_modulation_depth()
        output_base_name = self.get_output_base_name()
        exp_num_samples = self.get_exp_num_samples()
        silence_duration = self.get_silence_duration()
        #init_phases = self.generate_multisine_phases(carrier_frequencies)
        if self.HIRES:
            self.process_multiple_carriers_ffmpeg_hires(carrier_frequencies, playlists, sample_rate, cutoff_freq, modulation_depth, output_base_name, exp_num_samples, silence_duration)
        else:
            self.process_multiple_carriers_ffmpeg(carrier_frequencies, playlists, sample_rate, cutoff_freq, modulation_depth, output_base_name, exp_num_samples, silence_duration)

        self.SigFinished.emit()

    def process_and_concat_audio(self,input_files, output_path, sample_rate=44100, fc_lp=4500, silence_duration=4.0, autolevel_flag=False, max_duration_sec=None, pad_to_duration=None):
        """ concatenate multiple audio files with silence in between
        :param input_files: list of input files
        :type input_files: list
        :param output_path: path to output file
        :type output_path: str
        :param sample_rate: sample rate, defaults to 44100
        :type sample_rate: int, optional
        :param fc_lp: cutoff frequency for lowpass filter, defaults to 4500
        :type fc_lp: int, optional
        :param silence_duration: duration of silence between files, defaults to 4.0
        :type silence_duration: float, optional
        :param autolevel_flag: flag for automatic level adjustment, defaults to False
        :type autolevel_flag: bool, optional
        :return: None
        """
        
        assert len(input_files) > 0, "minimum one file is required"
        print("process_and_concat_audio reached")
        # 6x Lowpass-Filter for 12. order pseudo-Butterworth
        lp_filter_chain = ",".join([f"lowpass=f={fc_lp}"] * 6)
        inputs = []
        filters = []
        for idx, infile in enumerate(input_files):
            inputs.extend(["-i", str(infile)])
            if autolevel_flag:
                filters.append(
                    f"[{idx}:a]"
                    f"loudnorm=I=-16:TP=-1.5:LRA=11,"
                    #######TODO TODO TODO: implement normalization at this stage !
                    #"[outa]loudnorm=I=-16:TP=-1.5:LRA=11[out]"
                    f"aresample={sample_rate},"
                    f"pan=mono|c0=0.4*c0+0.4*c1," #TODO: 0.4 is a first rough idea against Clipping
                    f"{lp_filter_chain}"
                    f"[a{idx}]"
                )
            else:
                filters.append(
                    f"[{idx}:a]"
                    f"aresample={sample_rate},"
                    f"pan=mono|c0=0.4*c0+0.4*c1," #TODO: 0.4 is a first rough idea against Clipping
                    f"{lp_filter_chain}"
                    f"[a{idx}]"
                )                
        # silence parts
        num_silences = len(input_files) - 1
        for j in range(num_silences):
            inputs.extend([
                "-f", "lavfi", "-t", str(silence_duration),
                "-i", f"aevalsrc=0:d={silence_duration}:s={sample_rate}"
            ])
            filters.append(f"[{len(input_files) + j}:a]aresample={sample_rate}[s{j}]")
        # concatenation: [a0][s0][a1][s1][a2]...
        concat_parts = []
        for i in range(len(input_files) + num_silences):
            if i % 2 == 0:
                concat_parts.append(f"[a{i // 2}]")
            else:
                concat_parts.append(f"[s{i // 2}]")

        if pad_to_duration is not None:
            # Mode 1: pad audio with silence up to pad_to_duration so carrier stays alive
            filter_concat = (
                ";".join(filters) + ";" +
                "".join(concat_parts) +
                f"concat=n={len(concat_parts)}:v=0:a=1[concat_out];"
                f"[concat_out]apad=whole_dur={pad_to_duration}[out]"
            )
        else:
            filter_concat = (
                ";".join(filters) + ";" +
                "".join(concat_parts) +
                f"concat=n={len(concat_parts)}:v=0:a=1[out]"
            )



        # FFmpeg-command
        cmd = [
            os.path.join(self.get_ffmpeg_path(), "ffmpeg"), "-y", *inputs,
            "-filter_complex", filter_concat,
            "-map", "[out]"
            # "-f", "wav", "-acodec", "pcm_s16le", #for debug
            # str(output_path)
        ]
        if max_duration_sec is not None:
            cmd.extend(["-t", str(max_duration_sec)])

        cmd.extend(["-f", "wav", "-acodec", "pcm_s16le", str(output_path)])

        self.logger.debug(f"audio cat command: {cmd}")
        #print("Running FFmpeg command:\n", " ".join(cmd))
        subprocess.run(cmd, check=True)
        self.logger.debug("audio cat completed")

    def _prepare_playlist_for_concat(self, input_files, total_duration_sec, max_duration, playlist_continuation_mode):
        """Return (expanded_file_list, concat_max_duration, pad_to_duration) for process_and_concat_audio.

        Mode 0: no change.
        Mode 1: pad audio to total_duration_sec so the unmodulated carrier persists.
        Mode 2: repeat file list until total_duration_sec is covered; limit concat output.
        """
        concat_max_duration = max_duration
        pad_to_duration = None
        if playlist_continuation_mode == 2 and len(input_files) > 0:
            playlist_dur = 0
            for fp in input_files:
                if fp.find("http://") >= 0 or fp.find("https://") >= 0:
                    playlist_dur += 60
                else:
                    try:
                        info = sf.info(fp)
                        playlist_dur += info.frames / info.samplerate
                    except Exception:
                        playlist_dur += 60
            n_repeats = max(1, int(np.ceil(total_duration_sec / max(playlist_dur, 1))) + 1)
            input_files = input_files * n_repeats
            concat_max_duration = total_duration_sec if max_duration is None else min(max_duration, total_duration_sec)
        elif playlist_continuation_mode == 1:
            pad_to_duration = total_duration_sec
        return input_files, concat_max_duration, pad_to_duration

    def get_aligned_block(self, filename, block_size, alignment, safety_margin):
        """reads a block of data from the end of a file, aligned to a specified byte boundary

        :param filename: _description_
        :type filename: _type_
        :param block_size: _description_
        :type block_size: _type_
        :param alignment: _description_
        :type alignment: _type_
        :param safety_margin: _description_
        :type safety_margin: _type_
        :return: _description_
        :rtype: _type_
        """
        file_size = os.path.getsize(filename)

        # Zielposition: ein Stück vor Dateiende
        max_read_pos = file_size - safety_margin
        if max_read_pos < block_size:
            self.logger.debug("short file, no valid data, return dummy array")
            return np.ones(block_size, dtype=np.complex128)  # file too small, return dummy value

        # Starte Block so, dass Anfang < max_read_pos und ausgerichtet
        #start = max_read_pos - (block_size)
        #start -= start % alignment  # Rundung auf nächstes Vielfaches von ALIGNMENT
        # determine how many blocks N fit into interval max_read_pos - block size
        # Then start = N * block_size
        start = int(np.floor(max_read_pos / block_size)) * block_size
        #start = max_read_pos - (block_size)
        start -= start % alignment  # Rundung auf nächstes Vielfaches von ALIGNMENT
        self.logger.debug(f"start position of block: {start}")
        RED = "\033[31m"
        GREEN = "\033[32m"
        YELLOW = "\033[33m"
        BLUE = "\033[34m"
        RESET = "\033[0m"  # setzt die Farbe zurück
        if self.lastround:
            #print(f"{BLUE}>>>>>>>>>>>>>>>>>>>>>>>>> get_aligned_block; read complex data from file {filename} at start: {start}, block size: {block_size} as INT16 !!! ")
            data = np.empty(block_size, dtype=np.int16)
            with open(filename, "rb") as f:
                f.seek(start)
                f.readinto(data)
                # convert to complex
                int_data = np.frombuffer(data, dtype=np.int16)
                complex_data = (int_data[::2] + 1j * int_data[1::2]) / 32768.0
                self.logger.debug(f"get_aligned_block; return complex data of len:{len(complex_data)}")
                print(f"{RESET}")
                return complex_data
        else:
            #print(f"{GREEN}>>>>>>>>>>>>>>>>>>>>>>>>> get_aligned_block; read complex data from file {filename} at start: {start}, block size: {block_size} as FLOAT32 !!! ")
            data = np.empty(block_size, dtype=np.float32)
            with open(filename, "rb") as f:
                f.seek(start)
                f.readinto(data)
                # convert to complex
                int_data = np.frombuffer(data, dtype=np.float32)
                complex_data = (int_data[::2] + 1j * int_data[1::2])
                self.logger.debug(f"get_aligned_block; return complex data of len:{len(complex_data)}")
                #print(f"{RESET}")
                return complex_data
                

        
        
    def run_ffmpeg_with_progress(self,ffmpeg_cmd, total_duration_sec, numcarriers, percent_old, filename):
        """Start ffmpeg command with intermediate output of the progress; progress is reported in 'progress'
        :param ffmpeg_cmd: modulatingffmpeg command to be executed
        :type ffmpeg_cmd: list of str
        :param total_duration_sec: total duration of the file
        :type total_duration_sec: float
        :param numcarriers: number of carriers
        :type numcarriers: int
        :param percent_old: old progress value from previous run
        :type percent_old: float
        :param filename: name of the file to be processed
        :type filename: str
        :return: progress value after current run
        :rtype: float
        """
        errorstate = False
        value = ""
        percent = 0
        # process = subprocess.Popen(
        #     ffmpeg_cmd,
        #     stderr=subprocess.PIPE,
        #     text=True,  # entspricht universal_newlines=True
        #     encoding='utf-8',
        #     bufsize=1
        # )
        #print(f"################# run_ffmpeg_with_progress: ffmpeg command: {ffmpeg_cmd}")
        process = subprocess.Popen(
            ffmpeg_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, 
            text=True,
            encoding='utf-8',
            bufsize=1
        )

        time_re = re.compile(r'time=(\d+):(\d+):(\d+).(\d+)')

        for line in process.stdout:
            sys.stdout.write(line)  # optional: zeige FFmpeg-Ausgabe live
            match = time_re.search(line)
            if match:
                h, m, s, ms = map(int, match.groups())
                elapsed = h * 3600 + m * 60 + s + ms / 100.0
                percent = (elapsed / total_duration_sec) * 100 / numcarriers + percent_old
                #print(f"\rProgress: {percent:.1f}%", end='')
                self.set_progress(percent)
                block_size = 4096 * 256           # Oder 44100 * 2 für 1 Sekunde Audio
                alignment = 4                # Blockstart must be int multiple of  4
                safety_margin = 8192         # 8kB safety margin from file end
                combined_signal_block = self.get_aligned_block(filename, 2*block_size, alignment, safety_margin)
                #spr = np.abs(np.fft.fft(combined_signal_block[0:min(2**16,len(combined_signal_block))]))
                self.set_combined_signal_block(combined_signal_block)
                self.SigPupdate.emit()
                if self.stopix:
                    while process.poll() is None:
                        self.mutex.lock()
                        self.logger.debug("********__________ffmpeg>>>>>>>>>killing process")
                        print("********__________ffmpeg>>>>>>>>>killing process")
                        #Get the process and its children
                        parent = psutil.Process(process.pid)
                        children = parent.children(recursive=True)
                        # Terminate the process and its children
                        for child in children:
                            child.terminate()
                        parent.terminate()
                        self.mutex.unlock()
                        parent.wait(timeout=20)
                        value = "terminated"
                        errorstate = True
                        return errorstate, value
                        #print(f" poll: {self.ret.poll()}")
                    self.logger.debug("********__________ffmpeg main job: terminate process on cancel")

        #process.wait()
        print("Before ffmpeg.wait()")
        retcode = process.wait()
        print(f"ffmpeg finished with code {retcode}")

        print("\nDone.")
        value = percent
        return errorstate, value

    def allpass_coeff_for_phase_shift(self, f0, fs, target_phi_rad):
        """
        calculates the coefficient a for an allpass of 1st order which has a desired phase
        at the target frequency f0.
        
        :param f0: target frequency in Hz
        :type f0: float
        :param fs: sampling rate in Hz
        :type fs: float
        :param target_phi_rad: desired phase shift in rad
        :type target_phi_rad: float array
        :return a: coefficient for allpass of 1st order
        :rtype: float
        """
        omega = 2 * np.pi * f0 / fs  # digitale Kreisfrequenz
        numerator = np.tan(omega/2) - np.tan(target_phi_rad/2)
        denominator = np.tan(omega/2) + np.tan(target_phi_rad/2)
        a = numerator / denominator
        return a


    def process_multiple_carriers_ffmpeg_hires(self, carrier_frequencies, playlists, sample_rate, cutoff_freq, modulation_depth, output_base_name, exp_num_samples, silence_duration):
        """_summary_
        Process audio from multiple playlists blockwise, each corresponding to a different carrier frequency.
        Write the combined output to  WAV file

        :param carrier_frequencies: list of carrier frequencise
        :type carrier_frequencies: list of float
        :param playlists: _description_
        :type playlists: _type_
        :param sample_rate: sample rate
        :type sample_rate: float
        :param cutoff_freq: cutoff frequency of the lowpass filter for audio before modulation
        :type cutoff_freq: float
        :param modulation_depth: modulation depth
        :type modulation_depth: float
        :param output_base_name: filename of the SDR IQ file to be generated WITHOUT extension
        :type output_base_name: str
        :param exp_num_samples: expected number of samples #NEEDED ???
        :type exp_num_samples: int #NEEDED ???
        """
        AUTOLEVEL = self.get_autolevel() #automatic level control of concatenated audio; takes longer time;
        # carrier frequencies ist eine liste aller LO-Offsets in kHz !
        # playlists[i][j] ist eine 2-Dim liste mit den vollen Pfaden der Audio Files, [i] ist der carrierindex, [j] ist der Audioindex einer Audioserie des carriers i
        self.set_progress(0)
        self.logger.debug(f"process_multiple_carriers_ffmpeg; carrier_frequencies:{carrier_frequencies}")
        #print(f"process_multiple_carriers_ffmpeg; carrier_frequencies:{carrier_frequencies}")
        self.stopix = False
        playlist_continuation_mode = self.get_playlist_continuation_mode()
        self.logger.debug(f"process_multiple_carriers_ffmpeg_hires: playlist_continuation_mode={playlist_continuation_mode}")
        max_file_size = self.get_filesize_limit() #2 * 1024**3  # 2 GB in bytes
        self.logger.debug(f"max filesize set to: {max_file_size}")
        self.logger.debug(f"process_multiple_carriers_ffmpeg: expected overall filesize: {4*exp_num_samples}")
        #print(f"process_multiple_carriers_ffmpeg: expected overall filesize: {4*exp_num_samples}")
        abs_carrier_frequencies = carrier_frequencies * 1000 + np.ones(len(carrier_frequencies)) * self.get_LO_freq()
        self.logger.debug(f"absolute carrier frequencies: {abs_carrier_frequencies}")
        alignment = 4
        delays, phases = self.generate_multisine_delays(abs_carrier_frequencies,sample_rate,alignment)
        self.logger.debug(f"Schröder phases before %: {phases} and delays: {delays} @ sampling rate: {sample_rate} and frequencies: {abs_carrier_frequencies} and silence_duration: {silence_duration}")
        phases = phases%(np.pi/2)
        self.logger.debug(f"Schröder phases : {phases} and delays: {delays} @ sampling rate: {sample_rate} and frequencies: {abs_carrier_frequencies}")
        #TODO TODO TODO: implement delays in ffmpeg filter chain


        total_duration_sec = exp_num_samples / sample_rate
        pregain = 10 * self.get_gain()
        self.logger.debug(f"pregain: {pregain}")
        firstround = True
        self.lastround = False
        percent_old = 0
        last_index = len(carrier_frequencies) - 1
        for ix, carrierf in enumerate(carrier_frequencies):
        #TODO: for crashrecovery start list from current frequ index i:
        #for ix, carrierf in enumerate(carrier_frequencies[i:], start=i):
        # loop over all carriers in list carrier_frequencies
            if ix == last_index:
                self.lastround = True
            self.logger.debug("################################")
            self.logger.debug(f"modulation round: {ix}")
            lo_shift = - carrierf*1000
            #generate path and filenames for output and temp files
            output_IQ_filename = f"{output_base_name}.raw"   ###########TODO TODO TODO: change temp path to subdir of output path
            temp_path = self.get_synthesizer_temp_path()
            temp_wav_cat_file = os.path.join(temp_path, "audio_cat_file.wav")
            self.logger.debug(f"debug process_multiple_carriers_ffmpeg, temporary-file-path: {temp_path}")
            self.logger.debug(f"debug process_multiple_carriers_ffmpeg, output-file-name: {output_IQ_filename}")
            # generate concatenated autio file for carrier #
            audio_sample_rate = 41100 #TODO: shift definition to more central location
            self.SigMessage.emit(f"concatenate playlist @ f {str(np.ceil((carrier_frequencies[ix] + self.get_LO_freq()/1000)))}")

            if str(output_base_name).find("preview_temp_000") > 0:
                max_duration = 20
                self.logger.debug(f"max duration during concat: {max_duration} s")
            else:
                max_duration = None
            input_files_for_concat, concat_max_duration, concat_pad_duration = \
                self._prepare_playlist_for_concat(playlists[ix], total_duration_sec, max_duration, playlist_continuation_mode)
            self.process_and_concat_audio(input_files_for_concat, temp_wav_cat_file, audio_sample_rate, cutoff_freq, silence_duration, AUTOLEVEL, concat_max_duration, concat_pad_duration)
            self.logger.debug(f"proc. mult. carr. ffmpeg: carrier: {carrier_frequencies[ix]} Hz, LO_freq: {self.get_LO_freq()} Hz")
            #configure allpass for sin/cos shift
            a90 = (np.tan(np.pi * abs(lo_shift) / sample_rate) - 1) / (np.tan(np.pi * abs(lo_shift) / sample_rate) + 1)
            sinus_sign = np.sign(lo_shift)  
            #TODO: calculate allpass filter coeffs for 90° phase shift
            a = self.allpass_coeff_for_phase_shift(abs(lo_shift), sample_rate, np.pi/2)
            #TODO: calculate allpass filter coeffs for Schröder phase shift,  CHECK what really happens for negative frequencies !
            a1 = self.allpass_coeff_for_phase_shift(abs(lo_shift), sample_rate, phases[ix])
            #idea: shift sine by schröder phase with allpass(a1) --> ref sine
            # shift sine by schröder phase + pi/2 for cosine

            self.logger.debug(f"allpass a1 coeffs: {a1}")
            self.logger.debug(f"allpass a coeff for 90° {a90}")
            self.logger.debug(f"allpass a coeff for 90° from coeffanalyticfunction: {a}")
            ffmpeg_cmd = []

            # rename out file to temp file if exists
            temp_outfile_copy = os.path.join(temp_path, "temp_out.raw")

            if ix > 0:
                #move previous output file to temp_out.raw                
                try:
                    os.remove(temp_outfile_copy)  #TODO define good temp path
                except:
                    pass
                try:
                    os.rename(output_IQ_filename, temp_outfile_copy)  #TODO define good temp path
                    print(f"Renamed {output_IQ_filename} to {temp_outfile_copy}")
                except:
                    pass
            
            pregain = 10 * self.get_gain()

            #TODO TODO TODO: shift cmd generation to extra function !
            #generate cmd for ffmpeg
            ffmpeg_cmd1 = [
                os.path.join(self.get_ffmpeg_path(), "ffmpeg"), "-y", "-nostdin", #"-loglevel", "error", "-hide_banner",
                "-ss", "0", "-t", str(total_duration_sec), 
                "-i", temp_wav_cat_file
            ]

            if not firstround:
                mixterm = "[outre][outim]amerge=inputs=2[merged];[1:a]aformat=sample_fmts=dbl, highpass=f=1000[filtered_input1];[filtered_input1][merged]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0[udated_iq_out]"
                #mixterm = "[outre][outim]amerge=inputs=2[merged];[1:a][merged]amix=inputs=2:duration=shortest:dropout_transition=0:normalize=0[udated_iq_out]"
            else:
                mixterm = "[outre][outim]amerge=inputs=2[merged];[merged]pan=stereo|c0=0.5*c0|c1=0.5*c1[iq_out]"

            ffmpeg_cmd2 = [
                "-filter_complex",
                # FILTERCHAIN
                # 1. Downmix zu Mono, Resampling, Normalisierung
#                "[0:a]aformat=sample_fmts=s16:channel_layouts=stereo,aresample=osr=" + str(sample_rate) +
                "[0:a]aformat=sample_fmts=flt:channel_layouts=stereo,aresample=osr=" + str(sample_rate) +
#                "[0:a]aformat=sample_fmts=dbl:channel_layouts=stereo,aresample=osr=" + str(sample_rate) +
                ",pan=mono|c0=.5*c0+.5*c1" +
                ",volume=0.8" +
                "[mono_lp];"
                # 2. Sinus-Generator, Cosinus über Allpassfilter (biquad)
                "sine=frequency=" + str(abs(lo_shift)) + ":sample_rate=" + str(sample_rate) + ":d=" + str(total_duration_sec) + ", aformat=sample_fmts=dbl[sine_base0];"
                "[sine_base0]biquad=b0=" + str(a1) + ":b1=1:b2=0:a0=1:a1=" + str(a1) + ":a2=0[sine_base1];"
                "[sine_base1]biquad=b0=" + str(a1) + ":b1=1:b2=0:a0=1:a1=" + str(a1) + ":a2=0[sine_base];"
                "[sine_base]asplit=2[sine_for_sin][sine_for_cos];"
                "[sine_for_sin]volume=volume=" + str(sinus_sign) + "[sine_sin_raw];"
                ##DEBUG##"[sine_sin_raw]asplit=3[sine_sin][carrier_sin][carrier_sin_deb];"
                "[sine_sin_raw]asplit=2[sine_sin][carrier_sin];"
                "[sine_for_cos]biquad=b0=" + str(a) + ":b1=1:b2=0:a0=1:a1=" + str(a) + ":a2=0[sine_cos_base];"
                ##DEBUG##"[sine_cos_base]asplit=3[sine_cos][carrier_cos][carrier_cos_deb];"
                "[sine_cos_base]asplit=2[sine_cos][carrier_cos];"
                # # 3. Modulation (1 + modulation_factor * Y)
                # modulation part:
                "[mono_lp]volume=volume=" + str(modulation_depth) + "[modsig];"
                "[modsig]asplit=2[modsig1][modsig2];"
                "[modsig1][sine_cos]amultiply[mod_re_component];"
                "[modsig2][sine_sin]amultiply[mod_im_component];"
                # 4. Add carrier part = sin/cos-Anteil (1 * sin(t) bzw. 1 * cos(t))

                "[mod_re_component][carrier_cos]amix=inputs=2:duration=shortest[modre];"
                "[mod_im_component][carrier_sin]amix=inputs=2:duration=shortest[modim];"
                ##DEBUG##"[carrier_cos_deb]anullsink;"
                ##DEBUG##"[carrier_sin_deb]anullsink;"
                # 5. apply Pregain anwenden
                "[modre]volume=volume=" + str(pregain) + "[outre];"
                "[modim]volume=volume=" + str(pregain) + "[outim];" + str(mixterm)
            ]

            if self.lastround:
                ffmpeg_cmd3 = [
                    "-c:a", "pcm_s16le",
                    "-f", "s16le",   # reines RAW-PCM
                    output_IQ_filename
                    #DEBUG LINES
                    #"-map", "[mod_debug_stereo]", "-c:a", "pcm_s16le", "-f", "wav", "debug_modre_modim.wav"
                ]
            else:
                ffmpeg_cmd3 = [
                    "-c:a", "pcm_f32le",
                    "-f", "f32le",   # 32 bit intermediate file
                    output_IQ_filename
                    #DEBUG LINES
                    #"-map", "[mod_debug_stereo]", "-c:a", "pcm_s16le", "-f", "wav", "debug_modre_modim.wav"
                ]

            # move output file of previous run to temp_out.raw

            if firstround:
                ffmpeg_intb = ["-map", "[iq_out]"]
                ffmpeg_cmd = ffmpeg_cmd1 + ffmpeg_cmd2 + ffmpeg_intb + ffmpeg_cmd3
                #print(ffmpeg_cmd)
            elif self.lastround:
                ffmpeg_inta = ["-f", "f32le", "-ar",  str(sample_rate), "-ac",  "2", "-i", temp_outfile_copy] #TODO: make this line dependent on run; this is not for run 0
                #ffmpeg_intb = ["-shortest", "-map", "[udated_iq_out]"
                ffmpeg_intb = ["-map", "[udated_iq_out]"
                ]
                ffmpeg_cmd = ffmpeg_cmd1+ ffmpeg_inta + ffmpeg_cmd2 + ffmpeg_intb + ffmpeg_cmd3
            else:
                ffmpeg_inta = ["-f", "f32le", "-ar",  str(sample_rate), "-ac",  "2", "-i", temp_outfile_copy] #TODO: make this line dependent on run; this is not for run 0
                #ffmpeg_intb = ["-shortest", "-map", "[udated_iq_out]"
                ffmpeg_intb = ["-map", "[udated_iq_out]"
                ]
                ffmpeg_cmd = ffmpeg_cmd1+ ffmpeg_inta + ffmpeg_cmd2 + ffmpeg_intb + ffmpeg_cmd3

            self.logger.debug("Generierter FFmpeg-Befehl:")
            self.logger.debug(" ".join(ffmpeg_cmd))  # Zum Debuggen
            self.SigMessage.emit(f"modulate c. {str(ix+1)}/{len(carrier_frequencies)} @ f {str(np.ceil((carrier_frequencies[ix] + self.get_LO_freq()/1000)))}, SP: {np.round(phases[ix]/np.pi*180*2,1)}")                
            self.logger.debug(f"################ number of carriers: {len(carrier_frequencies)})")
            errorstate, value = self.run_ffmpeg_with_progress(ffmpeg_cmd, total_duration_sec,len(carrier_frequencies), percent_old, output_IQ_filename)
            
            firstround = False
            #print("synthesis completed, cleanup residuals")
            self.SigMessage.emit("CLEANUP")

            # Finally delete temp file
            try:
                os.remove(temp_outfile_copy)  #remove temporary out IQ file
            except OSError as e:
                print(f"Error deleting file: {e}")
            try:
                os.remove(temp_wav_cat_file)  #remove temporary audio concatenations

            except OSError as e:
                print(f"Error deleting file: {e}")

                    # generate sdr-raw file for carrier # and write to out file
                    # remove temp file if exists 
            if errorstate:
                break
            percent_old = value

        self.logger.debug(f"synthesizer worker carrier frequencies: {carrier_frequencies}")
        # Initialize file_handles as a list of empty dictionaries for each carrier
        # file_handles = [{} for _ in carrier_frequencies] 
        # total_samples_written = 0
        # overall_samples_written = 0
        # file_index = 0
        # audio_gain = np.zeros(len(playlists))

        self.finalize_iq_output(output_IQ_filename, sample_rate, max_file_size)
        # self.logger.debug(f"write last wavheader into {output_file_name_wavheader}")
        
        # #TODO : Check if already completely o.k. ! write true SDRUno-Header into the first 216 bytes of the closed file
        # for file_handle_dict in file_handles:
        #     for handle in file_handle_dict.values():
        #         handle.close()
        self.logger.debug(f"synthesizer ffmpeg modulate task completed, only raw IQ file written")
        self.SigMessage.emit("JOB COMPLETED")

    def process_multiple_carriers_ffmpeg(self, carrier_frequencies, playlists, sample_rate, cutoff_freq, modulation_depth, output_base_name, exp_num_samples, silence_duration):
        """_summary_
        Process audio from multiple playlists blockwise, each corresponding to a different carrier frequency.
        Write the combined output to  WAV file
        TODO: Schröder Phases implementation questionable. so far:
        (1) generate schröder phases acc to formula
        (2)
                phases = phases%np.pi/2
        TODO: This could be an error and which was meant was:
                phases = phases%np.pi/2

                check overall outcome !
                
        :param carrier_frequencies: list of carrier frequencise
        :type carrier_frequencies: list of float
        :param playlists: _description_
        :type playlists: _type_
        :param sample_rate: sample rate
        :type sample_rate: float
        :param cutoff_freq: cutoff frequency of the lowpass filter for audio before modulation
        :type cutoff_freq: float
        :param modulation_depth: modulation depth
        :type modulation_depth: float
        :param output_base_name: filename of the SDR IQ file to be generated WITHOUT extension
        :type output_base_name: str
        :param exp_num_samples: expected number of samples #NEEDED ???
        :type exp_num_samples: int #NEEDED ???
        """
        AUTOLEVEL = self.get_autolevel() #automatic level control of concatenated audio; takes longer time;
        # carrier frequencies ist eine liste aller LO-Offsets in kHz !
        # playlists[i][j] ist eine 2-Dim liste mit den vollen Pfaden der Audio Files, [i] ist der carrierindex, [j] ist der Audioindex einer Audioserie des carriers i
        self.set_progress(0)
        self.logger.debug(f"process_multiple_carriers_ffmpeg; carrier_frequencies:{carrier_frequencies}")
        #print(f"process_multiple_carriers_ffmpeg; carrier_frequencies:{carrier_frequencies}")
        self.stopix = False
        playlist_continuation_mode = self.get_playlist_continuation_mode()
        self.logger.debug(f"process_multiple_carriers_ffmpeg: playlist_continuation_mode={playlist_continuation_mode}")
        max_file_size = self.get_filesize_limit() #2 * 1024**3  # 2 GB in bytes
        self.logger.debug(f"max filesize set to: {max_file_size}")
        self.logger.debug(f"process_multiple_carriers_ffmpeg: expected overall filesize: {4*exp_num_samples}")
        #print(f"process_multiple_carriers_ffmpeg >>: expected overall filesize: {4*exp_num_samples}")
        abs_carrier_frequencies = carrier_frequencies * 1000 + np.ones(len(carrier_frequencies)) * self.get_LO_freq()
        self.logger.debug(f"absolute carrier frequencies: {abs_carrier_frequencies}")
        alignment = 4
        delays, phases = self.generate_multisine_delays(abs_carrier_frequencies,sample_rate,alignment)
        self.logger.debug(f"Schröder phases before %: {phases} and delays: {delays} @ sampling rate: {sample_rate} and frequencies: {abs_carrier_frequencies} and silence_duration: {silence_duration}")
        phases = phases%(np.pi/2)
        self.logger.debug(f"Schröder phases : {phases} and delays: {delays} @ sampling rate: {sample_rate} and frequencies: {abs_carrier_frequencies} and silence_duration: {silence_duration}")
        #TODO TODO TODO: implement delays in ffmpeg filter chain


        total_duration_sec = exp_num_samples / sample_rate
        pregain = 10 * self.get_gain()
        self.logger.debug(f"pregain: {pregain}")
        firstround = True
        percent_old = 0
        for ix, carrierf in enumerate(carrier_frequencies):
        #TODO: for crashrecovery start list from current frequ index i:
        #for ix, carrierf in enumerate(carrier_frequencies[i:], start=i):
        # loop over all carriers in list carrier_frequencies
            self.logger.debug("################################")
            self.logger.debug(f"modulation round: {ix}")
            lo_shift = - carrierf*1000
            #generate path and filenames for output and temp files
            output_IQ_filename = f"{output_base_name}.raw"   ###########TODO TODO TODO: change temp path to subdir of output path
            temp_path = self.get_synthesizer_temp_path()
            temp_wav_cat_file = os.path.join(temp_path, "audio_cat_file.wav")
            self.logger.debug(f"debug process_multiple_carriers_ffmpeg, temporary-file-path: {temp_path}")
            self.logger.debug(f"debug process_multiple_carriers_ffmpeg, output-file-name: {output_IQ_filename}")
            # generate concatenated autio file for carrier #
            audio_sample_rate = 41100 #TODO: shift definition to more central location
            self.SigMessage.emit(f"concatenate playlist @ f {str(np.ceil((carrier_frequencies[ix] + self.get_LO_freq()/1000)))}")

            if str(output_base_name).find("preview_temp_000") > 0:
                max_duration = 20
                self.logger.debug(f"max duration during concat: {max_duration} s")
            else:
                max_duration = None
            input_files_for_concat, concat_max_duration, concat_pad_duration = \
                self._prepare_playlist_for_concat(playlists[ix], total_duration_sec, max_duration, playlist_continuation_mode)
            self.process_and_concat_audio(input_files_for_concat, temp_wav_cat_file, audio_sample_rate, cutoff_freq, silence_duration, AUTOLEVEL, concat_max_duration, concat_pad_duration)
            self.logger.debug(f"proc. mult. carr. ffmpeg: carrier: {carrier_frequencies[ix]} Hz, LO_freq: {self.get_LO_freq()} Hz")
            #configure allpass for sin/cos shift
            a90 = (np.tan(np.pi * abs(lo_shift) / sample_rate) - 1) / (np.tan(np.pi * abs(lo_shift) / sample_rate) + 1)
            sinus_sign = np.sign(lo_shift)  
            #TODO: calculate allpass filter coeffs for 90° phase shift
            a = self.allpass_coeff_for_phase_shift(abs(lo_shift), sample_rate, np.pi/2)
            #TODO: calculate allpass filter coeffs for Schröder phase shift,  CHECK what really happens for negative frequencies !
            a1 = self.allpass_coeff_for_phase_shift(abs(lo_shift), sample_rate, phases[ix])
            #idea: shift sine by schröder phase with allpass(a1) --> ref sine
            # shift sine by schröder phase + pi/2 for cosine

            self.logger.debug(f"allpass a1 coeffs: {a1}")
            self.logger.debug(f"allpass a coeff for 90° {a90}")
            self.logger.debug(f"allpass a coeff for 90° from coeffanalyticfunction: {a}")
            ffmpeg_cmd = []

            # rename out file to temp file if exists
            temp_outfile_copy = os.path.join(temp_path, "temp_out.raw")

            if ix > 0:
                #move previous output file to temp_out.raw                
                try:
                    os.remove(temp_outfile_copy)  #TODO define good temp path
                except:
                    pass
                try:
                    os.rename(output_IQ_filename, temp_outfile_copy)  #TODO define good temp path
                    print(f"Renamed {output_IQ_filename} to {temp_outfile_copy}")
                except:
                    pass
            
            pregain = 10 * self.get_gain()

            #TODO TODO TODO: shift cmd generation to extra function !
            #generate cmd for ffmpeg
            ffmpeg_cmd1 = [
                os.path.join(self.get_ffmpeg_path(), "ffmpeg"), "-y", "-nostdin", #"-loglevel", "error", "-hide_banner",
                "-ss", "0", "-t", str(total_duration_sec), 
                "-i", temp_wav_cat_file
            ]

            if not firstround:
                mixterm = "[outre][outim]amerge=inputs=2[merged];[1:a]highpass=f=1000[filtered_input1];[filtered_input1][merged]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0[udated_iq_out]"
                #mixterm = "[outre][outim]amerge=inputs=2[merged];[1:a][merged]amix=inputs=2:duration=shortest:dropout_transition=0:normalize=0[udated_iq_out]"
            else:
                mixterm = "[outre][outim]amerge=inputs=2[merged];[merged]pan=stereo|c0=0.5*c0|c1=0.5*c1[iq_out]"

            ffmpeg_cmd2 = [
                "-filter_complex",
                # FILTERCHAIN
                # 1. Downmix zu Mono, Resampling, Normalisierung
                "[0:a]aformat=sample_fmts=s16:channel_layouts=stereo,aresample=osr=" + str(sample_rate) +
                ",pan=mono|c0=.5*c0+.5*c1" +
                ",volume=1.0" +
                # ",lowpass=f=" + str(cutoff_freq) +
                # ",lowpass=f=" + str(cutoff_freq) +
                # ",lowpass=f=" + str(cutoff_freq) +
                # ",lowpass=f=" + str(cutoff_freq) +
                "[mono_lp];"
                # 2. Sinus-Generator, Cosinus über Allpassfilter (biquad)
                "sine=frequency=" + str(abs(lo_shift)) + ":sample_rate=" + str(sample_rate) + ":d=" + str(total_duration_sec) + "[sine_base0];"
                "[sine_base0]biquad=b0=" + str(a1) + ":b1=1:b2=0:a0=1:a1=" + str(a1) + ":a2=0[sine_base1];"
                "[sine_base1]biquad=b0=" + str(a1) + ":b1=1:b2=0:a0=1:a1=" + str(a1) + ":a2=0[sine_base];"
                "[sine_base]asplit=2[sine_for_sin][sine_for_cos];"
                "[sine_for_sin]volume=volume=" + str(sinus_sign) + "[sine_sin_raw];"
                ##DEBUG##"[sine_sin_raw]asplit=3[sine_sin][carrier_sin][carrier_sin_deb];"
                "[sine_sin_raw]asplit=2[sine_sin][carrier_sin];"
                "[sine_for_cos]biquad=b0=" + str(a) + ":b1=1:b2=0:a0=1:a1=" + str(a) + ":a2=0[sine_cos_base];"
                ##DEBUG##"[sine_cos_base]asplit=3[sine_cos][carrier_cos][carrier_cos_deb];"
                "[sine_cos_base]asplit=2[sine_cos][carrier_cos];"
                # # 3. Modulation (1 + modulation_factor * Y)
                # modulation part:
                "[mono_lp]volume=volume=" + str(modulation_depth) + "[modsig];"
                "[modsig]asplit=2[modsig1][modsig2];"
                "[modsig1][sine_cos]amultiply[mod_re_component];"
                "[modsig2][sine_sin]amultiply[mod_im_component];"
                # 4. Add carrier part = sin/cos-Anteil (1 * sin(t) bzw. 1 * cos(t))

                "[mod_re_component][carrier_cos]amix=inputs=2:duration=shortest[modre];"
                "[mod_im_component][carrier_sin]amix=inputs=2:duration=shortest[modim];"
                ##DEBUG##"[carrier_cos_deb]anullsink;"
                ##DEBUG##"[carrier_sin_deb]anullsink;"
                # 5. apply Pregain anwenden
                "[modre]volume=volume=" + str(pregain) + "[outre];"
                "[modim]volume=volume=" + str(pregain) + "[outim];" + str(mixterm)
            ]

            ffmpeg_cmd3 = [
                
                "-c:a", "pcm_s16le",
                "-f", "s16le",   # reines RAW-PCM
                output_IQ_filename
                #DEBUG LINES
                #"-map", "[mod_debug_stereo]", "-c:a", "pcm_s16le", "-f", "wav", "debug_modre_modim.wav"
            ]

            # move output file of previous run to temp_out.raw

            if firstround:
                ffmpeg_intb = ["-map", "[iq_out]"]
                ffmpeg_cmd = ffmpeg_cmd1 + ffmpeg_cmd2 + ffmpeg_intb + ffmpeg_cmd3
                #print(ffmpeg_cmd)
            else:
                ffmpeg_inta = ["-f", "s16le", "-ar",  str(sample_rate), "-ac",  "2", "-i", temp_outfile_copy] #TODO: make this line dependent on run; this is not for run 0
                #ffmpeg_intb = ["-shortest", "-map", "[udated_iq_out]"
                ffmpeg_intb = ["-map", "[udated_iq_out]"
                ]
                ffmpeg_cmd = ffmpeg_cmd1+ ffmpeg_inta + ffmpeg_cmd2 + ffmpeg_intb + ffmpeg_cmd3

            self.logger.debug("Generierter FFmpeg-Befehl:")
            self.logger.debug(" ".join(ffmpeg_cmd))  # Zum Debuggen
            self.SigMessage.emit(f"modulate c. {str(ix+1)}/{len(carrier_frequencies)} @ f {str(np.ceil((carrier_frequencies[ix] + self.get_LO_freq()/1000)))}, SP: {np.round(phases[ix]/np.pi*180*2,1)}")                
            self.logger.debug(f"################ number of carriers: {len(carrier_frequencies)})")
            errorstate, value = self.run_ffmpeg_with_progress(ffmpeg_cmd, total_duration_sec,len(carrier_frequencies), percent_old, output_IQ_filename)
            
            firstround = False
            #print("synthesis completed, cleanup residuals")
            self.SigMessage.emit("CLEANUP")

            # Finally delete temp file
            try:
                os.remove(temp_outfile_copy)  #remove temporary out IQ file
            except OSError as e:
                print(f"Error deleting file: {e}")
            try:
                os.remove(temp_wav_cat_file)  #remove temporary audio concatenations

            except OSError as e:
                print(f"Error deleting file: {e}")

                    # generate sdr-raw file for carrier # and write to out file
                    # remove temp file if exists 
            if errorstate:
                break
            percent_old = value

        self.logger.debug(f"synthesizer worker carrier frequencies: {carrier_frequencies}")
        # Initialize file_handles as a list of empty dictionaries for each carrier
        # file_handles = [{} for _ in carrier_frequencies] 
        # total_samples_written = 0
        # overall_samples_written = 0
        # file_index = 0
        # audio_gain = np.zeros(len(playlists))

        self.finalize_iq_output(output_IQ_filename, sample_rate, max_file_size)
        # self.logger.debug(f"write last wavheader into {output_file_name_wavheader}")
        
        # #TODO : Check if already completely o.k. ! write true SDRUno-Header into the first 216 bytes of the closed file
        # for file_handle_dict in file_handles:
        #     for handle in file_handle_dict.values():
        #         handle.close()
        self.logger.debug(f"synthesizer ffmpeg modulate task completed, only raw IQ file written")
        self.SigMessage.emit("JOB COMPLETED")





    IQ_HEADER_BYTES = 216      # auxi header, see auxiliaries.write_sdruno_header
    SPLIT_COPY_BLOCK = 16 * 1024**2

    def finalize_iq_output(self, output_IQ_filename, sample_rate, max_file_size):
        """turn the raw IQ file written by ffmpeg into <base>_0.wav, <base>_1.wav, ... with
        auxi headers, each file at most max_file_size bytes (2 GB splitting as in the normal
        mode; one file if 'no 2GB splitting' is set).
        <base>_0.wav is the beginning of the raw file itself, its header overwrites the first
        216 bytes as before. The following parts get 216 reserved bytes plus their data; they
        are copied from the end of the raw file backwards and the raw file is truncated after
        each part, so that at most one part needs additional disk space.

        :param output_IQ_filename: raw s16le IQ file <base>.raw
        :param sample_rate: sample rate in S/s
        :param max_file_size: maximum size of one output file in bytes
        """
        filesize = os.stat(output_IQ_filename).st_size
        base = os.path.join(os.path.dirname(output_IQ_filename), Path(output_IQ_filename).stem)
        data_per_part = (max(max_file_size, 2 * self.IQ_HEADER_BYTES) - self.IQ_HEADER_BYTES) // 4 * 4
        first_size = data_per_part + self.IQ_HEADER_BYTES
        bounds = [(0, min(filesize, first_size))]
        pos = first_size
        while pos < filesize:
            bounds.append((pos, min(filesize, pos + data_per_part)))
            pos += data_per_part
        names = [f"{base}_{k}.wav" for k in range(len(bounds))]
        for name in names:
            # also an older file with the same name (overwrite has been confirmed)
            try:
                os.remove(name)
            except OSError:
                pass
        if len(bounds) > 1:
            self.SigMessage.emit(f"splitting into {len(bounds)} files of max. {max_file_size/1024**3:.0f} GB")
            self.logger.debug(f"finalize_iq_output: {filesize} bytes split into {len(bounds)} files")
        with open(output_IQ_filename, "r+b") as raw:
            for k in range(len(bounds) - 1, 0, -1):
                start, stop = bounds[k]
                raw.seek(start)
                with open(names[k], "wb") as out:
                    out.write(b"\x00" * self.IQ_HEADER_BYTES)
                    remaining = stop - start
                    while remaining > 0:
                        block = raw.read(min(self.SPLIT_COPY_BLOCK, remaining))
                        if not block:
                            break
                        out.write(block)
                        remaining -= len(block)
                raw.truncate(start)
        os.rename(output_IQ_filename, names[0])
        starttime = datetime.now().astimezone(pytz.utc)
        for k, name in enumerate(names):
            nextname = names[k + 1] if k + 1 < len(names) else ""
            self.logger.debug(f"finalize_iq_output: generate wavheader, filename: {name}")
            starttime = self.wav_header_generator(name, os.stat(name).st_size, sample_rate, starttime, nextname)

    def wav_header_generator(self, output_file_name, filesize,sample_rate, starttime, next_output_file_name):
        """generate wavheader for output_file_name:
        :param: output_file_name
        """
        LO_freq = self.get_LO_freq()

        playtime = filesize/4/sample_rate
        self.mutex.lock()
        self.logger.debug(f"wav_header_generator: playtime of file {playtime}")
        self.logger.debug(f"wav_header_generator: calculated filesize of file {filesize}")
        #generate basic SDR wavheader
        wavheader = WAVheader_tools.basic_wavheader(self,0,int(np.floor(sample_rate)),LO_freq,16,filesize,starttime)
        wavheader["starttime"] = [starttime.year, starttime.month, 0, starttime.day, starttime.hour, starttime.minute, starttime.second, int(starttime.microsecond/1000)]  
        wavheader["starttime_dt"] = starttime
        wavheader["stoptime_dt"] = wavheader["starttime_dt"] + ndatetime.timedelta(seconds = np.floor(playtime))
        spt = wavheader["stoptime_dt"] 
        wavheader["stoptime"] = [spt.year, spt.month, 0, spt.day, spt.hour, spt.minute, spt.second, int(spt.microsecond/1000)] 
        wavheader["nextfilename"] = Path(next_output_file_name).stem + Path(next_output_file_name).suffix
        self.logger.debug(f"wav_header_generator: wavheader {wavheader}")

        WAVheader_tools.write_sdruno_header(self,output_file_name,wavheader,True) ##TODO TODO TODO Linux conf: self.m["f1"],self.m["wavheader"] must be in Windows format
        self.mutex.unlock()
        return wavheader["stoptime_dt"]


class synthesizer_m(QObject):
    SigModelXXX = pyqtSignal()

    def __init__(self):
        super().__init__()
        # Constants
        self.CONST_SAMPLE = 0 # sample constant
        self.mdl = {}
        self.mdl["sample"] = 0
        self.mdl["_log"] = False
        self.mdl["fileopened"] = False
        self.mdl["playlist_active"] = False
        self.mdl["sample"] = 0
        self.mdl["TEST"] = False
        self.mdl["Buttloop_pressed"] = False
        self.mdl["errorf"] = False
        self.mdl["icorr"] = 0
        self.mdl["gain"] = 1
        self.mdl["audioBW"] = 4.5
        self.mdl["carrier_distance"] = 9
        self.mdl["carrier_ix"] = 0
        self.mdl["carrierarray"] = np.arange(0, 1, 1)
        self.mdl["cancelflag"] = True
        self.mdl["sample_rate"] = 0
        self.mdl["LO"] = 0
        self.mdl["SR_currindex"] = 0
        self.mdl["modfactor"] = 0.8
        self.mdl["ffmpeg_autocheck"] = True
        self.mdl["preview"] = False
        # try:
        #     subprocess.run("ffmpeg -version", stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        #     #self.logger.debug(f"__init_ m check for ffmpeg , installation found")
        #     self.mdl["ffmpeg_path"] = ""
        # except FileNotFoundError:
        #     pass
        #     #self.mdl["ffmpeg_path"] = os.path.join(os.getcwd(), "ffmpeg-master-latest-win64-gpl", "bin")
        #     #self.logger.debug(f"__init_ m check for ffmpeg_path: {self.mdl["ffmpeg_path"]}, file not found")
        self.mdl["user_agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
        self.mdl["proj_loaded"] = False
        # Create a custom logger
        logging.getLogger().setLevel(logging.DEBUG)
        # Erstelle einen Logger mit dem Modul- oder Skriptnamen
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

        self.logger.debug('Init logger in abstract method reached')

class synthesizer_c(QObject):
    """_view method
    """
    SigAny = pyqtSignal()
    SigRelay = pyqtSignal(str,object)
    SigActivateOtherTabs = pyqtSignal(str,str,object)

    def __init__(self, synthesizer_m): #TODO: remove gui
        super().__init__()

        self.m = synthesizer_m.mdl
        self.logger = synthesizer_m.logger
        standardpath = os.getcwd()  #TODO TODO: take from core module via rxh; on file open core sets that to:
        #self.m["project_path"] = os.path.dirname(standardpath) + "\\sources\\.synthesizer_projects"
        #self.m["project_path"] = standardpath + "\\.synthesizer_projects"
        self.m["project_path"] = os.path.join(standardpath,".synthesizer_projects")
        if not os.path.exists(self.m["project_path"]):
            # Verzeichnis erstellen
            os.makedirs(self.m["project_path"])
        #self.m["temp_path"] = os.path.dirname(standardpath) + "\\sources\\.synthesizer_temp"
        self.m["temp_path"] = os.path.join(standardpath, ".synthesizer_temp")
        #self.m["temp_path"] = standardpath + "\\.synthesizer_temp"
        if not os.path.exists(self.m["temp_path"]):
            # Verzeichnis erstellen
            os.makedirs(self.m["temp_path"])



    def dummy(self):
        #print("hello from superclass")
        pass

    def checkdiskspace(self,expected_filesize, _dir):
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
        total, used, free = shutil.disk_usage(_dir)
        if free < expected_filesize:
            errorstatus = True
            value = f"not enough diskspace for this process (including temporary files), please free at least {expected_filesize - free} bytes"
        else:
            errorstatus = False
            value = ""
        return(errorstatus, value)

        
    def readsoundfile(self,file_path,*argv):
        """read sound stream either from file or URL; 
        for URL the stream must be written to a local temp file before
        then open the file with Soundfile and return soundfile object
        for file check if the format is wav or other format (mp3). 
        If the file has another format --> first convert to wav (as for URL)

        :param file_path: file path, either a local path or a http(s) URL
        :type file_path: str
        :param *argv: variable number of args; argv[1]: checkflag, if set "c" then write only a short temp file for URL sources in order to save time and memory
        :type argv[1]: str
        :return: errorstatus: True or False, True if error, value: errorstring or soundfile object
        :rtype: Boolean, soundfile object (sf.Soundfile) or str (on error)
        """
        checkflag = False
        errorstatus = False
        value = None
        if len(argv) > 0:
            c = argv[0]
            #print(f"argv in read_soundfile: {argv}")
            if c.find("c") == 0:
                checkflag = True

        parsed = urllib.parse.urlparse(file_path)
        #true_tempfile = self.m["temp_path"] + "\\" + Path(file_path).stem + ".wav"
        true_tempfile = os.path.join(self.m["temp_path"], Path(file_path).stem + ".wav")
        #print(f">>>>>>>>>>>>>>>>>>>>>>>>>>>>>>> true tempfile path: {true_tempfile}, basispath: {self.m["temp_path"]}")
        if parsed.scheme == "http" or parsed.scheme == "https":
            try:
                
                ffmpeg_command = [
                    os.path.join(self.m["ffmpeg_path"], "ffmpeg"),
                    "-user_agent", self.m["user_agent"],
                    "-y", "-i", file_path,
                    "-c:a", "pcm_s16le",      # Audiocodec
                    "-qscale:a", "2",   # Audio quality for MP3 (ignored for WAV)
                    true_tempfile
                ]
                #print(f">>>>>>>>>ooooooooooooooo############. ffmpeg_command: {ffmpeg_command}")
                #print("\nstart subprocess")
                subprocess.run(ffmpeg_command, check=True)
                #print("\nsubprocess terminated")
            ############ ALTERNATIVE SOUNDFILE TREATMENT see appendix SFBUF

            except subprocess.CalledProcessError as e:
                # Fehlercode und ffmpeg-Fehlermeldungen ausgeben
                print(f"ffmpeg-Fehler: Rückgabecode {str(e.returncode)}")
                print("Fehlermeldung:", str(e.stderr))
                print("stdout output: ", str(e.stdout))
                try:
                    if "404 Not Found" in e.stderr:
                        print("Fehler: URL nicht gefunden (404).")
                        value = f" Error 404: URL {file_path} cannot be found ffmpeg returncode {str(e.returncode)}."
                    elif "Connection refused" in e.stderr or "Connection timed out" in e.stderr:
                        print("Fehler: Verbindung zur URL fehlgeschlagen.")
                        value = f" Connection to URL {file_path} refused or timed out ffmpeg returncode {str(e.returncode)}."
                    else:
                        print("Unbekannter Fehler beim Zugriff auf die URL.")
                        value = f"Unknown error when trying to connect to URL {file_path}. RTROPT"
                except:
                    print("error with no return values")
                    value = "Unknown error when trying to connect to URL {file_path}. RTROPT"
                errorstatus = True
                return(errorstatus, value)
            value = sf.SoundFile(true_tempfile, 'r')
        else:
            if os.path.exists(file_path):
                value = sf.SoundFile(file_path, 'r')
            else:
                value = f"Error: Cannot find file {file_path}"
                errorstatus = True
                return(errorstatus, value)
            if value.format.find("WAV") == 0:
                pass
            else:
                #convert to wav to be on the safe side to prevent improper mp3 encodings
                errorstatus, value = self.convert_to_wav_stereo(file_path, true_tempfile, 44100)
                if not errorstatus:
                    value = sf.SoundFile(true_tempfile, 'r')
        return(errorstatus, value)

    def convert_to_wav_stereo(self, input_file, output_file, target_sampling_rate=44100):
        """convert MP3 to WAV with target samplingrate and force stereo output

        :param input_file: path/filename of audiofile to be converted 
        :type input_file: str
        :param output_file: path/filename of target wav audiofile 
        :type output_file: str

        :return: errorstatus: True or False, True if error
        :rtype: Boolean      
        :return: value: if no error: ###############
                        if error: errorstring
        :rtype: ##### or str           
        """
        errorstatus = False
        try:
            # get sampling rate and number of channels of input file
            errorstatus, value = self.get_audio_properties(input_file)
            if errorstatus == False:
                current_sampling_rate, current_channels = value[0], value[1]
            else:
                return(errorstatus, value)
            # initialize ffmpeg command
            ffmpeg_cmd = [os.path.join(self.m["ffmpeg_path"], 'ffmpeg'), '-y', '-i', input_file]
            # force to target sampling rate
            if current_sampling_rate != target_sampling_rate:
                ffmpeg_cmd += ['-ar', str(target_sampling_rate)]
            # force to stereo
            if current_channels == 1:
                ffmpeg_cmd += ['-ac', '2']
            # append output file path
            ffmpeg_cmd.append(output_file)
            # execute ffmpeg
            subprocess.run(ffmpeg_cmd, check=True)
            print(f"conversion accomplished: {output_file}")
        except subprocess.CalledProcessError as e:
            errorstatus = True
            if str(e) == None:
                value = f"Unknown Error when converting {output_file} to wav-format"
            else:
                value = f"Error when converting {output_file} to wav-format, Errormessage: {str(e)}"
        except Exception as e:
            errorstatus = True
            if str(e) == None:
                value = f"Unknown Error when converting {output_file} to wav-format"
            else:
                value = f"Error when converting {output_file} to wav-format, Errormessage: {str(e)}"
        return(errorstatus, value)


    def get_audio_properties(self, input_file):
        """checking sampling rate and number of channels in audio file

        :param input file: path/filename of audiofile to be checked 
        :type input file: str
        :return: errorstatus: True or False, True if error
        :rtype: Boolean      
        :return: value: if no error: list of the form [samplingrate, channels]
                        if error: errorstring
        :rtype: list or str           
        """
        errorstatus = False
        try:
            # check sampling rate
            sampling_rate = subprocess.run(
                [os.path.join(self.m["ffmpeg_path"], 'ffprobe'), '-v', 'error', '-select_streams', 'a:0', '-show_entries', 'stream=sample_rate',
                '-of', 'default=noprint_wrappers=1:nokey=1', input_file],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            ).stdout.strip()
            
            # Abfrage der Kanalanzahl
            channels = subprocess.run(
                [os.path.join(self.m["ffmpeg_path"], 'ffprobe'), '-v', 'error', '-select_streams', 'a:0', '-show_entries', 'stream=channels',
                '-of', 'default=noprint_wrappers=1:nokey=1', input_file],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            ).stdout.strip()
            errorstatus = False
            value = [int(sampling_rate), int(channels)]
            
            #return int(sampling_rate), int(channels)
        except Exception as e:
            #print(f"Fehler beim Abrufen der Audioeigenschaften: {e}")
            errorstatus = True
            if str(e) == None:
                value = f"Error when checking: {input_file}: unknown type of exception."
            else:
                value = f"Error when checking: {input_file}: exception type: {str(e)}"
        return(errorstatus, value)


class synthesizer_v(QObject):
    """_view methods for resampling module
    TODO: gui.wavheader --> something less general ?
    """

    SigAny = pyqtSignal()
    SigCancel = pyqtSignal()
    SigUpdateGUI = pyqtSignal(object)
    SigSyncGUIUpdatelist = pyqtSignal(object)
    SigRelay = pyqtSignal(str,object)
    SigActivateOtherTabs = pyqtSignal(str,str,object)

    def __init__(self, gui, synthesizer_c, synthesizer_m):
        super().__init__()

        self.m = synthesizer_m.mdl
        self.synthesizer_c = synthesizer_c
        self.headerlength = 44 #read audio wav after first 44bytes of header info; could be generalized by searching the next data chunk
        self.SORTCRITERION = 'name' #Sorting criterion for filelist: 'date': sort caa to date in ascending order, 'name': alphabetical 
        self.FILTER_OVERLAP = 800  #overlap samples due to filter delay
        self.READ_BIAS = -100     # pre-read audio samples to enable filter delay compensation
        #self.CANVAS == False    # allow for building monitor canvas. Flag is set True once built, then no new build should occur on call for canvas initialization
        self.SILENCE_DURATION = 4
        self.AUTOSCALE_RF = 0     # Set to 1 to select autoscale mode causing exact RF levelling to max, otherwise set to 0 for fixed RF levelling  
        self.FIXSCALE_FAKTOR_RF = 0.8 # guard factor for fixed RF levelling: assumed max. RF level: #carriers * (1+C_m) * C_FIXSCALE_FAKTOR_RF. RF overload may occur if C_FIXSCALE_FAKTOR_RF < 1 
        self.NO2GBSPLITTING = False # if True suppress 2 GB splitting of outputfiles
        self.NOPLAYLISTUPDATE = False
        self.duration_cache = {}    # path/URL -> playing time in s; ffmpeg queries of URLs take seconds each
        self.DATABLOCKSIZE = 1024*32
        self.STD_AUDIOBW = "4.5"
        self.STD_CARRIERDISTANCE = "9"
        self.STD_fclow = "783"
        self.STD_LO = "1125"
        self.DEF_NUMCARRIERS = 2
        self.cf_HI = int(self.STD_fclow) + int(self.STD_CARRIERDISTANCE) * self.DEF_NUMCARRIERS
        self.GAINOFFSET = 80
        self.FIRSTPREVIEW = True #label for marking the first run of a creation task (incl previews)  
        self.gui = gui
        self.synthesizer_c = synthesizer_c
        #self.norepeat = False
        self.m["carrier_distance"] = float(self.STD_CARRIERDISTANCE)
        self.m["fc_low"] = int(self.STD_fclow)
        self.m["audioBW"] = float(self.STD_AUDIOBW)
        self.m["TEST"] = False
        self.m["wavheader"] = {}
        self.m["wavheader"]['centerfreq'] = 0
        self.m["icorr"] = 0
        self.m["cancelflag"] = False
        self.m["LO"] = 1125 
        
        self.rule_viol = False
        self.blinkstate = False         
        self.logger = synthesizer_m.logger
        self.synthesizer_c.SigRelay.connect(self.rxhandler)
        self.synthesizer_c.SigRelay.connect(self.SigRelay.emit)

        #self.DATABLOCKSIZE = 1024*32
        self.gui = gui #gui_state["gui_reference"]#system_state["gui_reference"]
        self.logger = synthesizer_m.logger
        self.syntesisrunning = False
        self.load_index = False
        self.m["numcarriers"] = self.gui.spinBox_numcarriers.value()
        self.m["carrier_ix"] = 0
        self.init_synthesizer_ui()
        self.canvasbuild()
        self.readFileList = []
        self.oldFileList = []
        self.readFilePath = []
        self.autosave = False
        self.m3uflag = False
        self.toggle = False
        #datetime.now()
        self.oldtime = datetime.now()

        #difftime = (ctime - self.oldtime).seconds

        for self.m["carrier_ix"] in range(0,2):
            self.readFileList.append([])
            self.readFileList[self.m["carrier_ix"]] = []
            self.oldFileList.append([])
            self.oldFileList[self.m["carrier_ix"]] = []
            self.readFilePath.append([])
            self.readFilePath[self.m["carrier_ix"]] = []
        self.m["carrier_ix"] = 0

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
        try:
            self.m["ffmpeg_path"] = self.m["metadata"]["ffmpeg_path"]
        except:
            self.m["ffmpeg_path"] = ""


        self.m["carrierarray"] = []
        #self.m["carrierarray"] = np.arange(0, 1, 1)
        self.m["carrierarray"] = np.arange(783, 801, 9)
        self.remove_temp_audiofiles()
        self.m["ffmpeg_autocheck"] = False

    def init_synthesizer_ui(self):
        self.m["SR_currindex"] = 5
        self.gui.comboBox_targetSR.setCurrentIndex(self.m["SR_currindex"])
        self.gui.lineEdit_LO.setText("1125")
        preset_time = QTime(00, 30, 00)
        self.create_duration = preset_time
        self.gui.timeEdit_reclength.setTime(preset_time)
        self.gui.lineEdit_fc_low.setText("783")

        #self.gui.listWidget_sourcelist.setHeaderLabel("Directory tree")
        #self.gui.listWidget_sourcelist.itemClicked.connect(self.on_tree_item_clicked)
        #self.gui.listWidget_sourcelist.itemDoubleClicked.connect(self.on_tree_item_double_clicked)
        self.gui.pushButton_select_source.clicked.connect(self.select_tree)
        self.gui.listWidget_playlist.clear()
        item = QtWidgets.QListWidgetItem()
        self.gui.listWidget_sourcelist.addItem(item)
        self.gui.lineEdit_audiocutoff_freq.setText(self.STD_AUDIOBW)
        self.gui.lineEdit_carrierdistance.setText(self.STD_CARRIERDISTANCE)
        self.gui.spinBox_pauseseconds.setProperty("value", self.SILENCE_DURATION)

        #self.gui.spinBox_numcarriers.editingFinished.connect(self.freq_carriers_update)
        #react to arrows press
        self.gui.spinBox_numcarriers.valueChanged.connect(self.on_value_changed)
        self.gui.spinBox_numcarriers.setProperty("value", self.DEF_NUMCARRIERS)
        # react only to key input
        self.gui.spinBox_numcarriers.editingFinished.connect(self.on_editing_finished)
        self.gui.pushButton_CustomCarriers.setEnabled(False)
        self.gui.lineEdit_carrierdistance.editingFinished.connect(self.carrierdistance_update)
        self.gui.lineEdit_audiocutoff_freq.editingFinished.connect(self.audioBW_update)
        self.gui.lineEdit_fc_low.editingFinished.connect(self.fc_low_update)
        self.gui.lineEdit_LO.editingFinished.connect(self.LO_update)
        self.gui.lineEdit_modfactor.editingFinished.connect(self.modfactor_update)
        self.gui.comboBox_targetSR_2.setCurrentIndex(1)
        self.gui.comboBox_targetSR_2.currentIndexChanged.connect(self.preset_SR_LO)
        self.gui.comboBox_targetSR.currentIndexChanged.connect(self.RecBW_update)
        self.gui.listWidget_playlist.model().rowsInserted.connect(self.playlist_update_delayed)
        self.gui.listWidget_playlist.model().rowsRemoved.connect(self.playlist_update_delayed) 
        self.gui.listWidget_playlist.setSelectionMode(QListWidget.ExtendedSelection)
        self.gui.listWidget_playlist.setContextMenuPolicy(Qt.CustomContextMenu)
        self.gui.listWidget_playlist.customContextMenuRequested.connect(self.show_context_menu)
        self.gui.listWidget_playlist.model().rowsMoved.connect(self.on_rows_moved)
        self.gui.comboBox_cur_carrierfreq.currentIndexChanged.connect(self.carrier_ix_changed)
        self.gui.pushButton_saveproject.clicked.connect(self.save_project)
        self.gui.pushButton_loadproject.clicked.connect(self.load_project)
        self.gui.pushButton_clearproject.clicked.connect(self.clear_project)
        self.gui.synthesizer_pushbutton_create.clicked.connect(self.create_slot)
        self.gui.synthesizer_pushbutton_preview.clicked.connect(self.preview)
        #self.gui.synthesizer_pushbutton_create.clicked.connect(self.create_band)
        self.gui.timeEdit_reclength.timeChanged.connect(self.carrier_ix_changed)
        self.gui.synthesizer_pushbutton_cancel.clicked.connect(self.cancel_modulate)
        self.gui.verticalSlider_Gain.setProperty("value", 76) #percent
        self.gui.pushButton_CustomCarriers.clicked.connect(self.open_table_dialog)
        self.gui.radiobutton_CustomCarriers.toggled.connect(self.customcarrier_handler)  
        self.gui.pushButton_importProject.clicked.connect(self.import_m3u)    
        self. gui.synthesizer_radioBut_no2GBsplitting.toggled.connect(self.setno2GBsplitting)
        self. gui.synthesizer_radioBut_SuppressPlaylistinfo.toggled.connect(self.setsuppressplaylistinfo)
        if hasattr(self.gui, "synthesizer_radioBut_ShowPlaytimes"):    # not in skins 2, 3
            self.gui.synthesizer_radioBut_ShowPlaytimes.toggled.connect(self.show_playtime_overview)
        self.gui.verticalSlider_Gain.valueChanged.connect(self.setgain)
        self.previous_value = self.gui.spinBox_numcarriers.value()
        self.RecBW_update()
        standardpath = os.getcwd()
        self.logger.debug(f"synthesizer_v.__init__ path infos: standardpath: {standardpath}, project path: {self.m['project_path']}")
        #self.gui.lineEdit_carrierdistance.textEdited.connect(self.carriedistance_update)

    def reinitialize_gui(self):
        self.cf_HI = int(self.STD_fclow) + int(self.STD_CARRIERDISTANCE) * self.DEF_NUMCARRIERS
        self.m["carrier_distance"] = float(self.STD_CARRIERDISTANCE)
        self.m["fc_low"] = int(self.STD_fclow)
        self.m["audioBW"] = float(self.STD_AUDIOBW)
        self.m["TEST"] = False
        self.m["wavheader"] = {}
        self.m["wavheader"]['centerfreq'] = 0
        self.m["icorr"] = 0
        self.m["cancelflag"] = False
        self.m["LO"] = 1125 
        self.toggle = False
        self.rule_viol = False
        self.blinkstate = False         
        self.syntesisrunning = False
        self.load_index = False
        self.m["carrier_ix"] = 0
        self.readFileList = []
        self.oldFileList = []
        self.readFilePath = []
        self.autosave = False
        self.m3uflag = False
        for self.m["carrier_ix"] in range(0,2):
            self.readFileList.append([])
            self.readFileList[self.m["carrier_ix"]] = []
            self.oldFileList.append([])
            self.oldFileList[self.m["carrier_ix"]] = []
            self.readFilePath.append([])
            self.readFilePath[self.m["carrier_ix"]] = []
        self.m["carrier_ix"] = 0
        #self.m["carrierarray"] = []
        #self.m["carrierarray"] = np.arange(0, 1, 1)
        self.m["carrierarray"] = np.arange(783, 801, 9)


        self.m["SR_currindex"] = 5
        self.gui.comboBox_targetSR.setCurrentIndex(self.m["SR_currindex"])
        self.gui.lineEdit_LO.setText("1125")
        preset_time = QTime(00, 30, 00)
        self.create_duration = preset_time
        self.gui.timeEdit_reclength.setTime(preset_time)
        self.gui.lineEdit_fc_low.setText("783")
        self.gui.listWidget_playlist.clear()
        # item = QtWidgets.QListWidgetItem()
        # self.gui.listWidget_sourcelist.addItem(item)
        #newline
        #newline
        self.gui.lineEdit_audiocutoff_freq.setText(self.STD_AUDIOBW)
        self.gui.lineEdit_carrierdistance.setText(self.STD_CARRIERDISTANCE)
        self.gui.spinBox_numcarriers.setProperty("value", self.DEF_NUMCARRIERS)
        self.gui.pushButton_CustomCarriers.setEnabled(False)
        self.gui.comboBox_targetSR_2.setCurrentIndex(1)
        self.gui.verticalSlider_Gain.setProperty("value", 76) #percent
        self.previous_value = self.gui.spinBox_numcarriers.value()        
        self.m["numcarriers"] = self.gui.spinBox_numcarriers.value()
        self.gui.synthesizer_pushbutton_create.setStyleSheet("background-color: lightgray; color: black;")
        self.gui.synthesizer_radioBut_no2GBsplitting.setEnabled(True)
        self.gui.synthesizer_radioBut_no2GBsplitting.setChecked(False)
        try:
            self.gui.synthesizer_pushbutton_create.clicked.connect(self.create_slot)
            self.gui.synthesizer_pushbutton_preview.clicked.connect(self.preview)
        except:
            pass

    def setno2GBsplitting(self):
        """suppress splitting of recordings into 2GB tranches, generate one big file; 
        This is accomplished by setting a flag variable self.NO2GBSPLITTING. When False then 
        max filesize is set to 1000 GB in self.create_band_thread()
        """
        if self.gui.synthesizer_radioBut_no2GBsplitting.isChecked():
            self.gui.synthesizer_radioBut_no2GBsplitting.setEnabled(True)
            self.NO2GBSPLITTING = True
        else:
            self.gui.synthesizer_radioBut_no2GBsplitting.setEnabled(True)
            self.NO2GBSPLITTING = False

    def setsuppressplaylistinfo(self):
        """suppress update of playlist and playlength info during project import
        """
        if self.gui.synthesizer_radioBut_SuppressPlaylistinfo.isChecked():
            self.gui.synthesizer_radioBut_SuppressPlaylistinfo.setEnabled(True)
            self.NOPLAYLISTUPDATE = True
        else:
            self.gui.synthesizer_radioBut_SuppressPlaylistinfo.setEnabled(True)
            self.NOPLAYLISTUPDATE = False

    def show_playtime_overview(self):
        """Show a popup with progress bars for playtime of all active carriers.
        Each bar is scaled in minutes and colour-coded against the target recording length.
        generated 07-07 by Claude Cowork
        """
        if not self.gui.synthesizer_radioBut_ShowPlaytimes.isChecked():
            return

        self.gui.label_audioset_name.setText("Calculating playtimes, please wait ...")
        self.gui.label_audioset_name.setStyleSheet("background-color: #ADD8E6; color: black;")
        QApplication.processEvents()

        total_reclength_s = self.get_reclength()
        if total_reclength_s <= 0:
            total_reclength_s = 1
        total_reclength_min = total_reclength_s / 60.0

        num_carriers = len(self.readFileList)

        dialog = QDialog()
        dialog.setWindowTitle("Playtime overview")
        dialog.setMinimumWidth(500)
        outer = QVBoxLayout(dialog)

        for c_ix in range(num_carriers):
            duration = 0.0
            ix = 0
            for fname in self.readFileList[c_ix]:
                try:
                    file_path = self.readFilePath[c_ix][ix] + "/" + fname
                except Exception:
                    ix += 1
                    continue
                if file_path.find("http://") >= 0 or file_path.find("https://") >= 0:
                    err, aux = self.get_stream_duration(file_path)
                    if not err:
                        duration += aux
                else:
                    try:
                        info = sf.info(file_path)
                        duration += info.frames / info.samplerate
                    except Exception:
                        pass
                ix += 1

            duration_min = duration / 60.0
            fill_pct = (duration_min / total_reclength_min) * 100.0 if total_reclength_min > 0 else 0.0

            try:
                freq_label = f"{self.m['carrierarray'][c_ix]:.3f} kHz"
            except Exception:
                freq_label = f"Carrier {c_ix}"

            row = QHBoxLayout()
            lbl = QLabel(f"{freq_label}  ({duration_min:.1f} min)")
            lbl.setMinimumWidth(180)
            bar = QProgressBar()
            bar.setOrientation(Qt.Horizontal)
            bar.setMinimum(0)
            bar.setMaximum(int(total_reclength_min * 10))
            bar.setValue(min(int(duration_min * 10), int(total_reclength_min * 10)))
            bar.setFormat(f"{duration_min:.1f} / {total_reclength_min:.1f} min")
            if fill_pct > 100:
                bar.setStyleSheet("QProgressBar::chunk { background-color: red; }")
            elif fill_pct > 90:
                bar.setStyleSheet("QProgressBar::chunk { background-color: yellow; }")
            else:
                bar.setStyleSheet("QProgressBar::chunk { background-color: green; }")
            row.addWidget(lbl)
            row.addWidget(bar)
            outer.addLayout(row)

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dialog.accept)
        outer.addWidget(close_btn)

        self.gui.label_audioset_name.setText("")
        self.gui.label_audioset_name.setStyleSheet("background-color: #FFFFFF; color: black;")
        self.gui.synthesizer_radioBut_ShowPlaytimes.setChecked(False)
        dialog.exec_()

    def customcarrier_handler(self):
        """handles further settings when custom table
        """
        if self.gui.radiobutton_CustomCarriers.isChecked():
            self.gui.pushButton_CustomCarriers.setEnabled(True)
            #self.gui.lineEdit_carrierdistance.setEnabled(False)
            self.gui.lineEdit_fc_low.setEnabled(False)
            self.gui.spinBox_numcarriers.setEnabled(False)
            
        else:
            msg = QMessageBox()
            msg.setIcon(QMessageBox.Question)
            msg.setText("Warning")
            msg.setInformativeText(f"you are about to delete the custom carrier playlists; Status will be reset to default values and lists will be removed. Do you want to proceed ?")
            msg.setWindowTitle("Delete carriers")
            msg.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
            msg.buttonClicked.connect(self.popup)
            msg.exec_()

            if self.yesno == "&Yes":
                self.gui.pushButton_CustomCarriers.setEnabled(False)
                #self.gui.lineEdit_carrierdistance.setEnabled(True)
                self.gui.lineEdit_fc_low.setEnabled(True)
                self.gui.spinBox_numcarriers.setEnabled(True)
                self.m["carrierarray"] = [] # TODO: check if appropriate: if  custom carriers is unchecked, the table of custom defined carrier freqs is deleted
                self.clear_project()
                self.freq_carriers_update()
            else:
                if self.gui.radiobutton_CustomCarriers.isChecked():
                    self.gui.pushButton_CustomCarriers.setChecked(True)
                else:
                    self.gui.pushButton_CustomCarriers.setChecked(False)
                return


    def output_dir(self):
        """folder of the synthesized files: that of #EXTPARAM_OUTPUTFILE of an imported m3u
        (created if necessary), else the recording path of the player"""
        out = self.m.get("m3u_outputfile", "")
        if out:
            folder = out if (out.endswith(("/", "\\")) or os.path.isdir(out)) else os.path.dirname(out)
            try:
                os.makedirs(folder, exist_ok=True)
                return folder
            except OSError:
                pass
        return self.m["recording_path"]

    def clear_project(self):
        self.m["m3u_outputfile"] = ""      # output file given by an imported m3u (#EXTPARAM_OUTPUTFILE)
        #errorstatus, value = self.checkffmpeg_install()
        # if errorstatus:
        #     self.errorhandler("NOCLEAR" + value)
        #     return
        self.m3uflag = False
        self.duration_cache = {}    # files may have been changed in the meantime
        #self.init_synthesizer_ui()
        self.reinitialize_gui()
        self.gui.listWidget_sourcelist.clear()
        self.readFileList = []
        self.oldFileList = []
        self.readFilePath = []
        self.m["carrierarray"] = []
        self.autosave = False
        self.m["proj_loaded"] = False
        self.gui.progressBar_fillPlaylist.setValue(0)
        #self.m["carrierarray"] = []
        #self.m["carrierarray"] = np.arange(783, 801, 2)
        self.m["carrierarray"] = np.arange(783, 801, 9)
        
        for self.m["carrier_ix"] in range(0,2):
            self.readFileList.append([])
            self.readFileList[self.m["carrier_ix"]] = []
            self.oldFileList.append([])
            self.oldFileList[self.m["carrier_ix"]] = []
            self.readFilePath.append([])
            self.readFilePath[self.m["carrier_ix"]] = []
        self.m["carrier_ix"] = 0
        self.SigActivateOtherTabs.emit("synthesizer","activate",["Synthesizer"])
        self.gui.progressBar_synth.setValue(0)

        self.activate_control_elements(True)
        self.display_worker_message('')

    def setgain(self):
        """set gain which is set by the gain slider and pass it to the modulator worker
        """
        gain = 10**((self.gui.verticalSlider_Gain.value()/100*90 - self.GAINOFFSET)/20)
        #print(f"synthesizer gain: {gain}, slidervalue: {self.gui.verticalSlider_Gain.value()}")
        self.logger.debug("cb_setgain, gain: %f %i",gain,self.gui.verticalSlider_Gain.value())
        try:
            self.modulate_worker.set_gain(gain)
        except:
            pass
        #print(f"synthesizer, set gain: {gain}")


    def showRFdata(self):
        """_take over datasegment from player loop worker and caluclate from there the signal volume and present it in the volume indicator
        read gain value and present it in the player Tab on the 'progressbar' Widget 'progressBar_volume'
        Parameters: a = length form top to 0dB tick
        b = length between -80 and 0 dB ticks
        c = length between bottom and -80dB tick
        a+b+c = total length of the indicator and hence of the progress-bar volume 
        GUI Element
        :return: _False if error, True on succes_
        :rtype: _Boolean_
        """
        # geometry scaling; absolute numbers are not relevant, only relative lengths
        #a = #10/139.5 #7/86  
        scal_Rescaling = True
        c = 11/89 #16.5/139.5 #8/86
        b = 72/89 #(139.5 - 10 -16.5)/139.5 #(86 -7 -8)/86
        data = self.modulate_worker.get_combined_signal_block()
        #use RMS value as indicator for signal strength 
        if scal_Rescaling:
            span = 100
            b = 80/100
            c = 15/100
        else:
            span = 80

        refvol = 0.71 #could be used for rescaling to amplitude values
        volume = np.linalg.norm(data)/refvol/np.sqrt(len(data))
        #self.logger.debug(f"synthesizer showRFdata volume: {volume} ")
        #span = 80
        #vol = 1.5*np.std(volume)/scl/refvol
        dBvol = 20*np.log10(volume)
        rawvol = c + b + dBvol/span*b
        if dBvol > 0:
            dispvol = min(100, rawvol*100)
        elif (dBvol < 0) and (dBvol > -span):
            dispvol = rawvol*100
        elif dBvol < -span:
            dispvol = c*0.8*100
        if np.any(np.isnan(dispvol)):
            return
        #print(f"vol: {vol} dB: {dBvol} std: {np.std(cv)/scl} dispvol: {dispvol} rv: {np.std(cv)/scl}")
        self.gui.progressBar_volume.setValue(int(np.floor(dispvol*10))) 
        if dBvol > -3:
            self.gui.progressBar_volume.setStyleSheet("QProgressBar::chunk "
                    "{"
                        "background-color: red;"
                    "}")
        elif dBvol < -40:
            self.gui.progressBar_volume.setStyleSheet("QProgressBar::chunk "
                    "{"
                        "background-color: yellow;"
                    "}")           
        else:
            self.gui.progressBar_volume.setStyleSheet("QProgressBar::chunk "
                    "{"
                        "background-color: green;"
                    "}")

    def cancel_modulate(self):
        """Cancel synthesis job by terminating the modulate_worker thread
        """
        #TODO check how to handle and delete after change to model
        #schedule_objdict = self.m["schedule_objdict"]
        #TODO: look why that was used self.SigDisconnectExternalMethods.emit("cancel_resampling")
        self.gui.synthesizer_pushbutton_cancel.clicked.disconnect(self.cancel_modulate)
        if self.m["cancelflag"]:
            self.logger.debug("cancel_modulation: **** suppressed because cancelflag ___cancel_resamp reached")
            self.gui.synthesizer_pushbutton_cancel.clicked.connect(self.cancel_modulate)
            return
        self.m["cancelflag"] = True
        time.sleep(0.001)
        for i in range(5):
            self.logger.debug("**** 5 x BLOCK *****___cancel_synthesizer reached")
        try:
            self.modulate_worker.modulate_terminate()
        except:
            self.logger.debug("cancel synthesizer modulation: modulate worker could not be terminated")
            pass
        #TODO TODO TODO: delete out files produced so far ? or leave them ?
        self.gui.synthesizer_pushbutton_cancel.clicked.connect(self.cancel_modulate)
        self.remove_temp_audiofiles()
        #self.cleanup()

    def canvasbuild(self):
        """
        sets up a pyQTgraph canvas to which curves can be plotted
        """
        #if self.CANVAS == False:
        self.plot_widget = pg.PlotWidget()
        self.gui.gridLayout_synthesizer.addWidget(self.plot_widget,0,7,3,3)
        self.plot_widget.getAxis('left').setStyle(tickFont=pg.QtGui.QFont('Arial', 6))
        self.plot_widget.getAxis('bottom').setStyle(tickFont=pg.QtGui.QFont('Arial', 6))
        self.plot_widget.setBackground('w')
            #self.CANVAS = True

    def preset_gain(self):
        """determine optimal gain and set gain slider accordingly
        """
        numcar = self.gui.spinBox_numcarriers.value()
        wanted_gain = 0.568 / np.sqrt(numcar)*0.5  # TODO: value changed tes: 14-12-2025   0.568 is the product of a safety margin 0.8 and the RMS of 1 Vp, i.e. 0.71
        #wanted_gain = 0.568 /2/numcar  # 0.568 is the product of a safety margin 0.8 and the RMS of 1 Vp, i.e. 0.71; sqrt ( nucar) is obviously not valid, there are correlations due to phase synchrony
        #improvement: phase scrambling for multisinus approach
        slider = (20*np.log10(wanted_gain) + self.GAINOFFSET)*10/9
        self.gui.verticalSlider_Gain.setProperty("value", float(slider))

    def preview(self):
        """
        generate short preview of the SDR file                               
        """
        self.gui.synthesizer_pushbutton_preview.clicked.disconnect(self.preview)
        preset_time = QTime(0,0,20) 
        self.create_duration = self.gui.timeEdit_reclength.time()
        self.gui.timeEdit_reclength.setTime(preset_time)
        #self.preset_gain()
        if self.FIRSTPREVIEW:

            self.preset_gain()  #gain is set indirectly by setting the gain slider position
            self.FIRSTPREVIEW = False
        self.m["preview"] = True
        self.create_band_thread()
        
        
        #self.m["preview"] = False

    def create_slot(self):
        """slot function for the CREATE button
        pre-set gain, check some conditions. 
        Then configure and start worker thread 'modulate_worker' for synthesis

        """
        self.gui.synthesizer_pushbutton_create.clicked.disconnect(self.create_slot)
        time.sleep(0.5)
        self.activate_control_elements(False)
        # if self.m["preview"]:
        #     self.gui.timeEdit_reclength.setTime(self.create_duration)
        #     self.m["preview"] = False

        
        palette = self.gui.synthesizer_pushbutton_create.palette()
        self.cancel_background_color = palette.color(self.gui.synthesizer_pushbutton_create.backgroundRole())
        if self.FIRSTPREVIEW:
            self.preset_gain()  #gain is set indirectly by setting the gain slider position
            self.FIRSTPREVIEW = True
        self.m["preview"] = False
        self.create_band_thread()
        #self.gui.synthesizer_pushbutton_create.clicked.connect(self.create_slot)

    def create_band_thread(self):
        """slot function for the CREATE button
        pre-set gain, check some conditions. 
        Then configure and start worker thread 'modulate_worker' for synthesis

        """
        errorstatus = False
        value = ""

        # if not ffmpeg_installtools.is_ffmpeg_installed():  
        #     errorstatus = True
        #     value = "NOCLEAR"
        #     self.errorhandler(value)
        #     return(errorstatus,value)        
        
        try:
            self.gui.synthesizer_pushbutton_create.clicked.disconnect(self.create_slot)
        except:
            pass
        try:
            self.gui.synthesizer_pushbutton_preview.clicked.disconnect(self.preview)
        except:
            pass
        time.sleep(0.1)
        self.activate_control_elements(False)
        palette = self.gui.synthesizer_pushbutton_create.palette()
        self.cancel_background_color = palette.color(self.gui.synthesizer_pushbutton_create.backgroundRole())
        self.syntesisrunning = False
        #self.gui.label_audioset_name.setText("Create Job")
        self.display_worker_message("Create Job")
        self.gui.label_audioset_name.setStyleSheet("background-color: #FFFFFF; color: black;")  # weiss

        # save settings to temp project
         #re-load the same project (patch bug with direct create)
        total_reclength = self.get_reclength()
        exp_num_samples = total_reclength * self.m["sample_rate"]*1000 
        expected_filesize = (exp_num_samples * 4)*1.5 #1.5 is safety margin, may still be insufficient in extreme cases
        if self.gui.synthesizer_radioBut_FAST_mode.isChecked():
            HIRES = False
            expected_filesize *= 2 # double space needed because of intermediate temp files with full recording length

            try:
                HIRES = self.m["metadata"]["HIRES_ffmpeg"]
            except:
                pass
            if HIRES:
                expected_filesize *= 4 # double space needed because of intermediate temp files with full recording lengthand float32 intermediate type
            YELLOW = "\033[33m"
            RESET = "\033[0m" 
            #print(f"{YELLOW} expected filesize: {expected_filesize}, HIRES: {HIRES}")
            #print(f"{RESET}") 
        # the disk space is checked for the folder chosen in the save dialog below; on failure the
        # project is kept so that one can free space or choose another folder and press Create again

        if not self.m["proj_loaded"]:
            self.autosave = True
            # necessary only if no project has been loaded previously 
            self.save_project()
            #print("save temporary project file")
            time.sleep(0.5)
            errorstatus, value = self.load_project()
            if errorstatus:
                self.FIRSTPREVIEW = True
                self.gui.synthesizer_pushbutton_create.clicked.connect(self.create_slot)
                self.gui.synthesizer_pushbutton_preview.clicked.connect(self.preview)
                self.errorhandler(value)
                return
            self.autosave = False
        

        #if self.gui.radiobutton_AGC.isChecked():
        #TODO TODO TODO: implement AGC method and AUTO clipping repair or clipping warning
            #gain = 10**((self.gui.verticalSlider_Gain.value()/100*90 - self.GAINOFFSET)/20)

        #TODO TODO TODO: exit if no project defined
        #print("recording path received")
        #print(self.m["recording_path"])
        playlists = [[f"{path.rstrip('/')}/{file}" for file, path in zip(files, paths)] for files, paths in zip(self.readFileList, self.readFilePath)]
        cumlen = 0
        for elem in playlists:
            cumlen = cumlen + len(elem)
        if cumlen == 0:
            auxi.standard_errorbox("no playlists defined yet, cannot create anything")
            self.FIRSTPREVIEW = True
            self.gui.synthesizer_pushbutton_create.clicked.connect(self.create_slot)
            self.gui.synthesizer_pushbutton_preview.clicked.connect(self.preview)
            return
        self.SigActivateOtherTabs.emit("synthesizer","inactivate",["Synthesizer"])
        self.gui.progressBar_synth.setValue(0)
        #self.activate_control_elements(False)
        self.logger.debug("modulate: configure modulate_worker thread et al")
        self.m["cancelflag"] = False
        modulation_depth = float(self.gui.lineEdit_modfactor.text())  # Modulation depth
        playlists = [[f"{path.rstrip('/')}/{file}" for file, path in zip(files, paths)] for files, paths in zip(self.readFileList, self.readFilePath)]
        LO_frequency = int(np.round(self.m["LO"]*1000))
        fclow_frequency = int(np.round(float(self.gui.lineEdit_fc_low.text()))*1000)
        self.m["fclow"] = fclow_frequency
        #TODO TODO TODO: maybe correct for no carrier at frequency 0, make that correct ! subtract BW/2
        carrier_frequencies = self.m["carrierarray"] - self.m["LO"]
        existcheck = True
        if not self.m["preview"]:
            while existcheck:
                options = QFileDialog.Options()
                #options |= QFileDialog.DontUseNativeDialog
                #TODO: why does it take so long to display the existing file list ?
                output_base_name, _ = QFileDialog.getSaveFileName(self.m["QTMAINWINDOWparent"], 
                                                        "Save File", 
                                                        # output file of the imported m3u, else the recording path of the player
                                                        self.m.get("m3u_outputfile") or self.m["recording_path"],
                                                        "wav Files (*.wav)",  # Filter for data type wav
                                                        options=options)
                if output_base_name:
                    if (os.path.exists(output_base_name) or os.path.exists(str(Path(output_base_name).with_suffix("")) + "_0.wav")):
                        msg = QMessageBox()
                        msg.setIcon(QMessageBox.Question)
                        msg.setText("overwrite file")
                        msg.setInformativeText("you are about to overwrite an existing file. Do you really want to proceed ?")
                        msg.setWindowTitle("overwrite")
                        msg.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
                        msg.buttonClicked.connect(self.popup)
                        msg.exec_()
                        if self.yesno == "&Yes":
                            existcheck = False
                    else:
                        existcheck = False
                    if not existcheck:
                        errorstatus, value = self.check_output_diskspace(expected_filesize, output_base_name)
                        if errorstatus:
                            # the save dialog opens again: other folder/drive, or cancel keeps the project
                            auxi.standard_errorbox(value)
                            existcheck = True
                else:
                    existcheck = False
                    self.logger.debug("create_band_thread: no output file name given, cancel creation")
                    self.abort_create()
                    return(False)
        else:
            output_base_name = os.path.join(self.m["recording_path"],"preview_temp_000.wav")
            errorstatus, value = self.check_output_diskspace(expected_filesize, output_base_name)
            if errorstatus:
                auxi.standard_errorbox(value)
                self.abort_create()
                return(False)

        #TODO TODO: modify output base name so that it doesn't contain any extension and no _# at the end


        block_size = 2**16   # Maximum block length
        #total_reclength = self.get_reclength()
        #exp_num_samples = total_reclength * self.m["sample_rate"]*1000
        synthesizer_temp_path = os.path.join(os.path.dirname(Path(output_base_name)),"temp")
        if not os.path.exists(synthesizer_temp_path):
            os.makedirs(synthesizer_temp_path)
        
        self.toggle = False
        self.modulate_thread = QThread(parent = self)
        if self.gui.synthesizer_radioBut_FAST_mode.isChecked():
            self.modulate_worker = modulate_worker_ffmpeg() #TODO TODO TODO: test new worker
        else:
            self.modulate_worker = modulate_worker()
        if self.gui.synthesizer_radioBut_FAST_autolevel.isChecked():
            self.modulate_worker.set_autolevel(True)
        else:
            self.modulate_worker.set_autolevel(False)       

        self.modulate_worker.moveToThread(self.modulate_thread)
        self.modulate_worker.set_carrier_frequencies(carrier_frequencies)
        self.modulate_worker.set_synthesizer_temp_path(synthesizer_temp_path)
        self.modulate_worker.set_ffmpeg_path(self.m["ffmpeg_path"])
        self.modulate_worker.set_playlists(playlists)
        self.modulate_worker.set_sample_rate(int(self.m["sample_rate"]*1000))
        self.modulate_worker.set_block_size(block_size)
        self.modulate_worker.set_cutoff_freq(self.m["audioBW"]*1000)
        self.modulate_worker.set_modulation_depth(modulation_depth)
        self.modulate_worker.set_output_base_name(Path(output_base_name).with_suffix(""))
        self.modulate_worker.set_exp_num_samples(exp_num_samples)
        self.modulate_worker.set_logger(self.logger)
        self.modulate_worker.set_LO_freq(LO_frequency)
        self.modulate_worker.set_method_object(self.synthesizer_c)
        self.modulate_worker.set_silence_duration(self.gui.spinBox_pauseseconds.value())
        print(f"set SILENCEPAUSE: {self.gui.spinBox_pauseseconds.value()}")
        self.logger.debug(f"set SILENCEPAUSE: {self.gui.spinBox_pauseseconds.value()}")
        try:
            playlist_continuation_mode = int(self.m["metadata"]["playlist_continuation_mode"])
        except Exception:
            playlist_continuation_mode = 0
        self.modulate_worker.set_playlist_continuation_mode(playlist_continuation_mode)
        self.logger.debug(f"set playlist_continuation_mode: {playlist_continuation_mode}")
        if self.NO2GBSPLITTING:
            self.modulate_worker.set_filesize_limit(2**10 * 1024**3)  # 1024 GB in bytes
        else:
            self.modulate_worker.set_filesize_limit(2 * 1024**3)  # 2 GB in bytes
        #print(f"createbandthread: method_object {self.synthesizer_c}")
        self.setgain()
        self.modulate_thread.started.connect(self.modulate_worker.start_modulator)
        self.modulate_worker.SigPupdate.connect(self.PupdateSignalHandler)
        self.modulate_worker.SigMessage.connect(self.display_worker_message)
        self.modulate_worker.SigError.connect(self.errorhandler)
        self.modulate_worker.SigFinished.connect(self.modulate_thread.quit)
        #self.modulate_worker.SigFinished.connect(lambda: print("#####>>>>>>>>>>>>>>>>>modulateworker SigFinished_arrived"))
        self.modulate_worker.SigFinished.connect(self.cleanup)
        self.modulate_worker.SigFinished.connect(self.modulate_worker.deleteLater)
        self.modulate_thread.finished.connect(self.modulate_thread.deleteLater)

        self.m["progress"] = 0
        self.m["blinkstate"] = True #TODO: not yet used
        self.m["actionlabelbg"] ="cyan" #TODO: not yet used
        self.m["blinking"] = False #TODO: not yet used

        time.sleep(0.0001)
        self.modulate_thread.start()
        if self.modulate_thread.isRunning():
            self.logger.debug("modulate: modulate_ thread started")
            self.syntesisrunning = True
        time.sleep(0.5) # wait state for worker to start up
        self.gui.synthesizer_pushbutton_create.clicked.connect(self.create_slot)
        self.gui.synthesizer_pushbutton_preview.clicked.connect(self.preview)
        
        return(True)

    def check_output_diskspace(self, expected_filesize, output_file_name):
        """check the free disk space in the folder of output_file_name
        :return: errorstatus (True if insufficient or not checkable), errortext"""
        folder = os.path.dirname(os.path.abspath(output_file_name))
        try:
            free = shutil.disk_usage(folder).free
        except OSError as e:
            return(True, f"Cannot check the disk space of {folder}: {e}")
        if free < expected_filesize:
            return(True, f"Not enough disk space in {folder} for this synthesis (including temporary files): "
                         f"needed about {expected_filesize/1e9:.1f} GB, free {free/1e9:.1f} GB. "
                         "Please free at least {:.1f} GB or choose another folder. "
                         "The project is kept.".format((expected_filesize - free)/1e9))
        return(False, "")

    def abort_create(self):
        """Create/Preview not started: restore buttons, controls and the other tabs; the project is kept"""
        self.FIRSTPREVIEW = True
        self.gui.synthesizer_pushbutton_create.clicked.connect(self.create_slot)
        self.gui.synthesizer_pushbutton_preview.clicked.connect(self.preview)
        self.activate_control_elements(True)
        self.SigActivateOtherTabs.emit("synthesizer","activate",[])
        self.display_worker_message("")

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

    def ffmpeg_install_handler(self):
        #self.m["ffmpeg_path"]
        #root_dir = os.path.dirname(os.path.abspath(__file__))
        errorstatus = False
        value = ""
        ffmpeg_dir = os.getcwd()        
        system = platform.system().lower()
        if system == "linux":
            errorstatus, value = ffmpeg_installtools.install_ffmpeg_linux(ffmpeg_installtools,ffmpeg_dir)
        elif system == "windows":
            errorstatus, value = ffmpeg_installtools.install_ffmpeg_windows(ffmpeg_installtools,ffmpeg_dir)
        else:
            print("This OS is not being supported")
            errorstatus = True
            value = "This OS is not being supported"
            return(errorstatus, value)
        
        print("Installation has been completed.")
        return(errorstatus, value)
    
    def checkffmpeg_install(self):
        errorstatus = False
        value = None
        errorstatus, value = ffmpeg_installtools.is_ffmpeg_installed(self.m["ffmpeg_path"]) 
        if not errorstatus:
            self.m["ffmpeg_path"] = value
            errorstatus = False
            value = ""
            return(errorstatus,value)
        querystr = "ffmpeg is not installed on this computer. \n This 3rd party software is required for running the synthesizer module. \n \n Would you like it to be installed now by COHIWizard ?"
        if self.query(querystr):
            self.logger.debug("try to install ffmpeg")
            errorstatus, value = self.ffmpeg_install_handler()
            if errorstatus:
                self.activate_control_elements(False)
                self.errorhandler("NOCLEAR \n" + value)
            else:
                ffmpeg_exepath = value[0]
                self.m["ffmpeg_path"] = value[1]
            self.m["metadata"]["ffmpeg_path"] = self.m["ffmpeg_path"]
            auxi.keep_dialog_keys(self.m["metadata"])
            stream = open("config_wizard.yaml", "w")
            yaml.dump(self.m["metadata"], stream)
            stream.close()
        else:
            ffmpeg_link = "https://www.ffmpeg.org/download.html"
            #ffmpeg_link = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
            #TODO TODO TODO: place this URL in a more general place like config_wizard.yaml for easy exchange
            pathinfo = os.path.join(os.getcwd(), "ffmpeg-master-latest-win64-gpl")
            infotext = "<font size = 8> Synthesizer requires ffmpeg to be installed on your computer; <br> Please install ffmpeg manually in folder  <br> ~rootpath/Xffmpeg-master-latest-win64-gpl-shared/ <br> Download from: <a href='%s'>ffmpeg </a> <br> <br> Synthesizer will be inactivated until ffmpeg is available. Please be sure to install a version which supports soxR (compiled with libsoxr) </font>" % ffmpeg_link
            self.logger.error(infotext)
            self.logger.error(pathinfo)
            auxi.standard_errorbox(infotext)
            self.activate_control_elements(False)
            errorstatus = True
            value = infotext
        return(errorstatus,value)


    def errorhandler(self,value):
        """handles errors when methods return errormessages on errorstate == True
        (1) displays errormessage conveyed in 'value', clears GUI and writes error to logfile
        (2) if 'value' contains the keyword 'NOCLEAR' at the initial position, the GUI is not cleared. This is important for calls from functions
        which themselves call errorhandler; otherwise an endless loop would emerge.

        :param value: error description which is to be displayed in the errormessage
        :type value: str
        """
        self.logger.error(str(value))
        #self.m["metadata"]["rootpath"]    
        #do other stuff on more detailed evaluation of value
        
        #preliminary handling of the lack of ffmpeg

        #TODO: future versions: autoinstall with routines in Autoinstall_ffmpeg_import os.py
        try: 
            self.activate_control_elements(False)
            # the prefix NOCLEAR is removed; other messages were cut by 7 characters before
            auxi.standard_errorbox(value[7:] if value.startswith("NOCLEAR") else value)
        except:
            if str(value) == "None":
                value = "unknown error, maybe the internet connection was required and could not be established. Please check."
            auxi.standard_errorbox(str(value))
            self.clear_project()

    def display_worker_message(self,s):
        """display messages from the worker in the message window of the GUI"""
        self.gui.label_audioset_name.setText(s)
        self.gui.label_audioset_name.setFont(QFont("Arial", 12))
        if s.find("----") == 0:
            self.gui.label_audioset_name.setText('modulating')
            self.gui.label_audioset_name.setStyleSheet("background-color: #FFFFFF; color: black;")
        ctime = datetime.now()
        difftime = (ctime - self.oldtime).seconds

        if s.find("###m") == 0 and difftime >= 1:
            self.gui.label_audioset_name.setText(s)
            self.gui.label_audioset_name.setStyleSheet("background-color: #FFFFFF; color: black;")
        if self.toggle: 
            self.gui.label_audioset_name.setStyleSheet("background-color: #ADD8E6; color: black;")  # Blassblau (#ADD8E6)
        else:
           self.gui.label_audioset_name.setStyleSheet("background-color: #FFDAB9; color: black;")  # Blassorange (#FFDAB9)
        QApplication.processEvents()
        self.toggle = not self.toggle
        self.oldtime = ctime

    def cleanup(self):
        self.syntesisrunning = False
        self.activate_control_elements(True)
        self.SigActivateOtherTabs.emit("synthesizer","activate",[])
        auxi.standard_infobox("synthesis has been completed, files can be found in the recording path defined on the Player tab")
        self.gui.progressBar_synth.setValue(0)
        self.gui.synthesizer_pushbutton_create.setStyleSheet("background-color: lightgray; color: black;")
        self.remove_temp_audiofiles()
        self.display_worker_message('Job finished, ready for new job')
        self.gui.timeEdit_reclength.setTime(self.create_duration)

    def remove_temp_audiofiles(self):
        """delete all temporary *.wav files
        """
        time.sleep(0.5)
        for filename in os.listdir(self.m["temp_path"]):
            if filename.endswith('.wav'):
                file_path = os.path.join(self.m["temp_path"], filename)
                try:
                    os.remove(file_path)
                    #print(f"temp file deleted: {file_path}")
                except Exception as e:
                    print(f"Error when deleting temporary file: {file_path}: {str(e)}")

    def preset_SR_LO(self):
        """auto-define LO frequency and Rec bandwidth (= sampling rate) for pre-defined broadcasting bands on LW, MW and SW
        """
        text = self.gui.comboBox_targetSR_2.currentText()
        if text.find("LW") == 0:
            self.gui.lineEdit_LO.setText("220")
            self.gui.comboBox_targetSR.setCurrentIndex(3)
        if text.find("MW") == 0:
            self.gui.lineEdit_LO.setText("1125")
            self.gui.comboBox_targetSR.setCurrentIndex(5)
        if text.find("SW 49m") == 0:
            self.gui.lineEdit_LO.setText("6050")
            self.gui.comboBox_targetSR.setCurrentIndex(4)
        if text.find("SW 41m") == 0:
            self.gui.lineEdit_LO.setText("7325")
            self.gui.comboBox_targetSR.setCurrentIndex(3)
        if text.find("SW 31m") == 0:
            self.gui.lineEdit_LO.setText("9650")
            self.gui.comboBox_targetSR.setCurrentIndex(4)
        if text.find("SW 25m") == 0:
            self.gui.lineEdit_LO.setText("11850")
            self.gui.comboBox_targetSR.setCurrentIndex(4)
        if text.find("SW 22m") == 0:
            self.gui.lineEdit_LO.setText("13720")
            self.gui.comboBox_targetSR.setCurrentIndex(4)
        if text.find("SW 19m") == 0:
            self.gui.lineEdit_LO.setText("15450")
            self.gui.comboBox_targetSR.setCurrentIndex(5)
        self.LO_update()



    def activate_control_elements(self,value):
        """enable or disable all control elements of the tab via value
        value = True: enable
        value = False: disable
        :param: value
        :type: Boolean
        """  
        #self.gui.verticalSlider_Gain.setEnabled(value)
        self.gui.synthesizer_pushbutton_create.setEnabled(value)
        self.gui.synthesizer_pushbutton_preview.setEnabled(value)
        self.gui.comboBox_cur_carrierfreq.setEnabled(value)
        self.gui.pushButton_saveproject.setEnabled(value)
        self.gui.pushButton_loadproject.setEnabled(value)
        self.gui.pushButton_select_source.setEnabled(value)
        self.gui.comboBox_targetSR.setEnabled(value)
        self.gui.lineEdit_LO.setEnabled(value)
        self.gui.pushButton_importProject.setEnabled(value)

        self.gui.comboBox_targetSR_2.setEnabled(value)
        self.gui.lineEdit_fc_low.setEnabled(value)
        self.gui.lineEdit_carrierdistance.setEnabled(value)
        self.gui.lineEdit_modfactor.setEnabled(value)
        self.gui.spinBox_numcarriers.setEnabled(value)
        self.gui.lineEdit_audiocutoff_freq.setEnabled(value)
        self.gui.timeEdit_reclength.setEnabled(value)
        #self.gui.synthesizer_radioBut_Spectrum.setEnabled(value)
        #self.gui.radiobutton_AGC.setEnabled(value)
        self.gui.synthesizer_radioBut_no2GBsplitting.setEnabled(value)
        

    def PupdateSignalHandler(self):
        """
        update progress bar and handle other state display elements
        """
        progress = self.modulate_worker.get_progress()
        #print(f"progress: {progress}")
        combined_signal_block = self.modulate_worker.get_combined_signal_block()
        self.gui.progressBar_synth.setValue(min(100,int(np.floor(progress))))
        ts = 1/self.m["sample_rate"]/1000
        # clipping limits festlegen (Y-Werte)
        upper_limit = 0.7
        lower_limit = -0.7
        self.plot_widget.clear()
        if self.gui.synthesizer_radioBut_Spectrum.isChecked():
            self.logger.debug(f"percentage completed: {str(progress)}")
            spr = np.abs(np.fft.fft(combined_signal_block[0:min(2**16,len(combined_signal_block))]))
            N = len(spr)
            spr = np.fft.fftshift(spr)/N
            flo = self.m["LO"] - self.m["sample_rate"]/2 #+ #self.m["fclow"] - self.m["sample_rate"]*1000/2
            freq0  = np.linspace(0,self.m["sample_rate"],N)
            freq = freq0 + flo
            datax = (freq)
            self.plot_widget.setXRange(flo, freq[-1])
            self.plot_widget.setYRange(-120, 0)
            datay = 20*np.log10(spr)
            self.plot_widget.plot(datax, datay, pen=pg.mkPen('k'))

        else:
            datay = np.real(combined_signal_block[0:min(2**16,len(combined_signal_block))])
            datay = datay - np.mean(datay)
            tax = np.linspace(0,1,len(datay))
            datax = tax * ts
            self.plot_widget.setXRange(0, datax[-1])
            self.plot_widget.setYRange(-1,1)
            # clipping limits
            region = pg.LinearRegionItem(values=(lower_limit, upper_limit), orientation='horizontal')
            region.setBrush(pg.mkBrush(0, 255, 0, 30))  # pale green rectangle (RGBA: (0, 255, 0, 30) for transparency)
            self.plot_widget.addItem(region)
            upper_line = pg.InfiniteLine(pos=upper_limit, angle=0, pen=pg.mkPen('r', width=2))
            lower_line = pg.InfiniteLine(pos=lower_limit, angle=0, pen=pg.mkPen('r', width=2))
            self.plot_widget.addItem(upper_line)
            self.plot_widget.addItem(lower_line)
            self.plot_widget.plot(datax, datay, pen=pg.mkPen('k'))
            #print(f"mean value: {np.mean(datay)}")

        self.showRFdata()

    def save_project(self):
        """_save current settings and all playlists to a project file (*.proj) via intermediate dictionary pr
        *.proj files are have yaml format

        :param: none
        :returns: none
        : raises: none

        """
        pr = {}
        pr["projectdata"] = {}
        pr["projectdata"]["readFilePath"] = self.readFilePath
        pr["projectdata"]["readFileList"] = self.readFileList
        pr["projectdata"]["numcarriers"] = self.m["numcarriers"]
        pr["projectdata"]["carrier_distance"] = self.m["carrier_distance"]
        pr["projectdata"]["carrier_f_low"] = self.m["fc_low"]
        pr["projectdata"]["LO"] = self.m["LO"]
        pr["projectdata"]["audio_BW"] = self.m["audioBW"]
        #pr["projectdata"]["sample_rate"] = self.m["sample_rate"]
        if not self.m3uflag:
            try:
                pr["projectdata"]["current_listdir"] = self.current_listdir
            except:
                auxi.standard_errorbox("no playlist specified, project file will not be written")
                return
        else:
            pr["projectdata"]["current_listdir"] = ""
        pr["projectdata"]["targetSR_index"] = self.gui.comboBox_targetSR.currentIndex()
        pr["projectdata"]["presetband_index"] = self.gui.comboBox_targetSR_2.currentIndex()
        #pr["projectdata"]["preset_time"] = 
        #TODO TODO TODO: add all settings to be saved:
        #self.comboBox_targetSR_2.setCurrentIndex(###)
        pr["projectdata"]["modfactor"] = self.gui.lineEdit_modfactor.text()
        pr["projectdata"]["m3u_outputfile"] = self.m.get("m3u_outputfile", "")
        #pr["projectdata"]["carrier_low"] = self.gui.lineEdit_fc_low.text()
        #Target filename
        qtimeedit = self.gui.timeEdit_reclength
        time_from_qtimeedit = qtimeedit.time()
        pr["projectdata"]["preset_time"] = [time_from_qtimeedit.hour(), time_from_qtimeedit.minute(), time_from_qtimeedit.second()]
        if not self.autosave:
            filename = self.save_file_dialog()
        else:
            filename = "temp.proj"
        pr["projectdata"]["carrier_array"] = self.m["carrierarray"].tolist()
        if self.gui.radiobutton_CustomCarriers.isChecked():
            pr["projectdata"]["custom_carriers_active"] = "True"
        else:
            pr["projectdata"]["custom_carriers_active"] = "False"

        stream = open(filename, "w") ###replace project.yaml with filename
        yaml.dump(pr["projectdata"], stream)
        stream.close()

    def load_project(self):
        """_load project file (*.proj) and read the settings of that project to dictionary pr
        fill playlists and re-initialize all settings according to loaded project.
        *.proj files are have yaml format

        :param: none
        :returns: none
        : raises: none

        """
        errorstatus = False
        value = None
        self.m3uflag = False
        self.gui.listWidget_sourcelist.clear()
        self.gui.pushButton_loadproject.clicked.disconnect(self.load_project)
        pr = {}
        pr["projectdata"] = {}
        self.activate_control_elements(False)
        if not self.autosave:
            filename = self.load_file_dialog()
        else:
            filename = "temp.proj"
        try:
            stream = open(filename, "r")
            pr["projectdata"] = yaml.safe_load(stream)
            stream.close()
            #self.m["sample_rate"] = pr["projectdata"]["sample_rate"]
            self.readFileList = pr["projectdata"]["readFileList"]
            self.readFilePath = pr["projectdata"]["readFilePath"]
            self.m["LO"] = pr["projectdata"]["LO"]
            #self.oldFileList = pr["projectdata"]["readFileList"]
            self.oldFileList = copy.deepcopy(pr["projectdata"]["readFileList"])
            self.gui.lineEdit_fc_low.setText(str(pr["projectdata"]["carrier_f_low"]))
            self.gui.lineEdit_LO.setText(str(pr["projectdata"]["LO"]))
            self.m["audioBW"]= pr["projectdata"]["audio_BW"]
            self.gui.lineEdit_audiocutoff_freq.setText(str(pr["projectdata"]["audio_BW"]))
            self.gui.lineEdit_carrierdistance.setText(str(pr["projectdata"]["carrier_distance"]))
            self.m["carrier_distance"] = pr["projectdata"]["carrier_distance"]
            self.m["numcarriers"] = pr["projectdata"]["numcarriers"]
            
            #self.gui.spinBox_numcarriers.valueChanged.disconnect(self.freq_carriers_update)
            self.gui.spinBox_numcarriers.valueChanged.disconnect(self.on_value_changed)
            self.gui.spinBox_numcarriers.editingFinished.disconnect(self.on_editing_finished)
            self.gui.spinBox_numcarriers.setProperty("value", self.m["numcarriers"])
            #self.gui.spinBox_numcarriers.valueChanged.connect(self.freq_carriers_update)
            self.gui.spinBox_numcarriers.valueChanged.connect(self.on_value_changed)
            self.gui.spinBox_numcarriers.editingFinished.connect(self.on_editing_finished)            
            self.m["carrier_ix"] = 0
            self.gui.comboBox_cur_carrierfreq.setCurrentIndex(self.m["carrier_ix"])
            #######preset_time = QTime(00, 30, 00) 
            aux_preset_time = pr["projectdata"]["preset_time"]
            preset_time = QTime(aux_preset_time[0],aux_preset_time[1],aux_preset_time[2]) 
            self.gui.timeEdit_reclength.setTime(preset_time)
            self.m["fc_low"] = pr["projectdata"]["carrier_f_low"]
            self.gui.comboBox_targetSR.setCurrentIndex(pr["projectdata"]["targetSR_index"])
            self.gui.comboBox_targetSR_2.setCurrentIndex(pr["projectdata"]["presetband_index"])
            self.gui.lineEdit_modfactor.setText(str(pr["projectdata"]["modfactor"])) 
            self.m["m3u_outputfile"] = pr["projectdata"].get("m3u_outputfile", "")
            self.load_index = True
            try:
                self.gui.radiobutton_CustomCarriers.toggled.disconnect(self.customcarrier_handler)
            except:
                pass 
            if pr["projectdata"]["custom_carriers_active"] == "True":
                #self.custom_carriers = self.m["carrierarray"]
                self.m["carrierarray"] =  np.array(pr["projectdata"]["carrier_array"])
                self.gui.radiobutton_CustomCarriers.setChecked(True)
            else:
                self.m["carrierarray"] = []
                self.gui.radiobutton_CustomCarriers.setChecked(False)
            self.gui.radiobutton_CustomCarriers.toggled.connect(self.customcarrier_handler)  
            errorstatus, value = self.fillplaylist()
            if errorstatus:
                auxi.standard_errorbox(value + ".\n\nPlaylist is inconsistent with other settings, project file invalid, check project file")
                self.gui.pushButton_loadproject.clicked.connect(self.load_project)
                errorstatus = True
                self.errorhandler(value)
                return(errorstatus, value)
            self.current_listdir = pr["projectdata"]["current_listdir"]
            #########TODO TODO TODO: listdir = "" in case of URL --> fillsourcelist cannot be carried out
            if len(self.current_listdir) > 0: 
                self.fillsourcelist(self.current_listdir)
            #call GUI apdaters withoud calling playlist updates (option "nup")

            # self.m3uflag = False
            # self.m["numcarriers"] = len(self.readFileList)
            # self.freq_carriers_update(self,custom_carriers)
            # self.fc_low_update()
            if pr["projectdata"]["custom_carriers_active"] == 'True':
                custom_carriers = list(map(str, self.m["carrierarray"]))
                self.freq_carriers_update(self,custom_carriers)
            else:
                self.freq_carriers_update()
            self.RecBW_update("nup")
            self.LO_update("nup")
            self.carrierdistance_update("nup")
            self.audioBW_update("nup")
            self.fc_low_update("nup")
            self.carrierselect_update("nup")
            self.load_index = False

            #TODO TODO TODO copy custom carriers to custom table
            #import custom carriers correctly
            #self.comboBox_targetSR_2.setCurrentIndex(###) Preset menu
            #modulation factor

            #Target filename

        except Exception as e:
            errormessage = f"Error when loading project file. Please check the consistency of {filename}. Offending command: "
            self.errorhandler(errormessage + str(e))
        try:
            self.gui.pushButton_loadproject.clicked.disconnect(self.load_project)
        except:
            pass
        time.sleep(0.1)
        self.gui.pushButton_loadproject.clicked.connect(self.load_project)
        #print("##")
        self.activate_control_elements(True)
        self.m["proj_loaded"] = True
        return(errorstatus, value)


    def save_file_dialog(self):
        # Erstellen des Datei-Speicher-Dialogs
        filters = "project files (*.proj);;all files (*)"
        selected_filter = "project files (*.proj)"
        options = QFileDialog.Options()
        #options |= QFileDialog.DontUseNativeDialog  # Verwende das Qt-eigene Dialogfenster
        file_name, _ = QFileDialog.getSaveFileName(self.m["QTMAINWINDOWparent"], 
                                                   "Save File",
                                                   os.path.join(self.m["project_path"], "*.proj"),
                                                   #self.m["project_path"] + "\\*.proj",  # Standardmäßig kein voreingestellter Dateiname
                                                   "proj Files (*.proj);;All Files (*)",  # Filter für Dateitypen
                                                   options=options)
        if file_name:
            return file_name
        else:
            return None

    def load_file_dialog(self):
        # self.standardpath = os.getcwd()  #TODO TODO: take from core module via rxh; on file open core sets that to:
        # self.project_path = os.path.dirname(self.standardpath) + "\\projects"
        # if not os.path.exists(self.project_path):
        #     # Verzeichnis erstellen
        #     os.makedirs(self.project_path)

        #        self.SigRelay.emit("cm_all_",["standardpath",self.standardpath]); 
        ########### SET DEDICATED PROJECT FOLDER !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!

        filters = "project files (*.proj);;all files (*)"
        selected_filter = "project files (*.proj)"
        options = QFileDialog.Options()
        #options |= QFileDialog.DontUseNativeDialog  # Verwende das Qt-eigene Dialogfenster
        file_name, _ = QFileDialog.getOpenFileName(self.m["QTMAINWINDOWparent"], 
                                                "Open project File", 
                                                self.m["project_path"],
                                                filters,  # Filter für Dateitypen
                                                selected_filter,
                                                #"all files (*)",
                                                options=options)
        if file_name:
            return file_name
        else:
            return None


    def get_wav_info(self,wav_file):
        """opens wav header of the sepcified file and reads out important information
        returns a dict with the keys:
         {
                'duration_seconds': duration,
                'n_channels': n_channels,
                'framerate': framerate,
                'sampwidth_bytes': sampwidth,
                'data_format': data_format
        }
        Example:
        file_path = 'your_audio_file.wav'
        wav_info = get_wav_info(file_path)

        print(f"playtime: {wav_info['duration_seconds']} Sekunden")
        print(f"sampling rate: {wav_info['framerate']} Hz")
        print(f"Data format: {wav_info['data_format']}")
        
        :param: wav_file
        :type: str
        :returns: dictionary with the information
        :rtype: dict
        """
        # open WAV-file
        with open(wav_file, 'rb') as file:
            # Lese den RIFF-Header (die ersten 12 Bytes)
            riff_header = file.read(12)
            
            # Lese den fmt-Chunk-Header (die nächsten 8 Bytes)
            fmt_chunk_header = file.read(8)
            
            # Extrahiere die Subchunk-ID und die Größe des fmt-Chunks
            subchunk_id = fmt_chunk_header[:4].decode('ascii')
            subchunk_size = struct.unpack('<I', fmt_chunk_header[4:])[0]
            
            # Lese den fmt-Chunk basierend auf der Größe
            fmt_chunk = file.read(subchunk_size)
            
            # Entpacke das Audioformat aus dem fmt-Chunk
            audio_format = struct.unpack('<H', fmt_chunk[:2])[0]

            # Mapping des Audioformats zu einer menschlich lesbaren Bezeichnung
            if audio_format == 1:
                data_format = f"PCM{8 * struct.unpack('<H', fmt_chunk[2:4])[0]}"
            elif audio_format == 3:
                sampwidth = struct.unpack('<H', fmt_chunk[2:4])[0] // 8
                if sampwidth == 4:
                    data_format = "Float32"
                elif sampwidth == 8:
                    data_format = "Float64"
                else:
                    data_format = "Unknown Float Format"
            else:
                data_format = f"Unknown Format Code: {audio_format}"

            # Anzahl der Kanäle, Abtastrate und weitere Informationen
            n_channels = struct.unpack('<H', fmt_chunk[2:4])[0]
            framerate = struct.unpack('<I', fmt_chunk[4:8])[0]
            sampwidth = struct.unpack('<H', fmt_chunk[2:4])[0] // 8

        # Nutze die `wave`-Bibliothek, um weitere Informationen zu extrahieren
        with wave.open(wav_file, 'rb') as wav:
            n_frames = wav.getnframes()
            duration = n_frames / float(framerate)            # return info
            
            return {
                'duration_seconds': duration,
                'n_channels': n_channels,
                'framerate': framerate,
                'sampwidth_bytes': sampwidth,
                'data_format': data_format
            }

    def get_reclength(self):
        qtimeedit = self.gui.timeEdit_reclength
        time_from_qtimeedit = qtimeedit.time()       
        # Zeit aus dem QTimeEdit-Objekt zu aktuellen Datum hinzufügen
        hours = time_from_qtimeedit.hour()
        minutes = time_from_qtimeedit.minute()
        seconds = time_from_qtimeedit.second()
        total_reclength = hours*3600 + minutes * 60 + seconds
        return total_reclength

    def show_fillprogress(self,duration):
        """show completion percentage of the current carrier track

        """
        total_reclength = self.get_reclength()
        print(f"show_fillprogress: duration: {duration}, total_reclength: {total_reclength}")
        if duration == None or total_reclength == 0:
            progfract = 0
        else:
            progfract = duration/total_reclength * 100

        self.gui.progressBar_fillPlaylist.setValue(min(100,int(np.floor(progfract))))
        if progfract > 100:
            self.gui.progressBar_fillPlaylist.setStyleSheet("QProgressBar::chunk "
                    "{"
                        "background-color: red;"
                    "}")
        elif progfract > 90:
            self.gui.progressBar_fillPlaylist.setStyleSheet("QProgressBar::chunk "
                    "{"
                        "background-color: yellow;"
                    "}")           
        else:
            self.gui.progressBar_fillPlaylist.setStyleSheet("QProgressBar::chunk "
                    "{"
                        "background-color: green;"
                    "}")

    def carrier_ix_changed(self):
        """_slot function of comboBox_cur_carrierfreq
        get corresponding carrier index and call playlist update
        """
        self.m["carrier_ix"] = self.gui.comboBox_cur_carrierfreq.currentIndex()
        if not self.NOPLAYLISTUPDATE:
            errorstatus, value = self.fillplaylist()
        else:
            errorstatus = False
            value = ""
        if errorstatus:
            self.errorhandler(value)
            return

        
        #print(f"carrier index changed to: {self.m['carrier_ix']}")


    def fillplaylist(self):
        """update playlist of carrier with index self.m['carrier_ix']; clear old list and write new one

         :param: none

         :returns: none 
         """
        errorstatus = False
        value = None
        try:
            self.gui.listWidget_playlist.model().rowsInserted.disconnect(self.playlist_update_delayed)
        except:
            pass

        self.gui.listWidget_playlist.clear()
        #ix = 0
        try:
            for ix, x in enumerate(self.readFileList[self.m["carrier_ix"]]):
                #testpath = self.readFilePath[self.m["carrier_ix"]][ix] + "/" + x #TODO: prepared for testing existence of paths, but not valid for URLs
                item = QtWidgets.QListWidgetItem()
                self.gui.listWidget_playlist.addItem(item)
                _item = self.gui.listWidget_playlist.item(ix)
                _item.setText(x)
                fnt = _item.font()
                fnt.setPointSize(11)
                _item.setFont(fnt)
                #ix += 1
                #self.current_listdir = self.readFileList[self.m["carrier_ix"]]
        except:
            print("dummy")

        if self.m["carrier_ix"] >= len(self.readFileList) or len(self.readFileList[self.m["carrier_ix"]]) < 1:
            # also after clear_project, when the carrier list still shows more carriers
            value = "read File List empty"
            self.gui.listWidget_playlist.model().rowsInserted.connect(self.playlist_update_delayed)
            return(errorstatus,value)
        errorstatus, value = self.show_playlength()
        if errorstatus:
            self.errorhandler(value)
            self.gui.listWidget_playlist.model().rowsInserted.connect(self.playlist_update_delayed)
            return(errorstatus,value)
        duration = value
        #self.display_worker_message('')
        time.sleep(0.2)
        QApplication.processEvents()
        # if not duration:
        #     return False
        self.show_fillprogress(duration)
        self.gui.listWidget_playlist.model().rowsInserted.connect(self.playlist_update_delayed)
        return(errorstatus,value)

    def show_context_menu(self, position):
        context_menu = QMenu(self.gui.listWidget_playlist)
        delete_action = context_menu.addAction("Delete")
        delete_action.triggered.connect(self.delete_selected_items)
        context_menu.exec_(self.gui.listWidget_playlist.viewport().mapToGlobal(position))

    def delete_selected_items(self):
        for item in self.gui.listWidget_playlist.selectedItems():
            self.gui.listWidget_playlist.takeItem(self.gui.listWidget_playlist.row(item))


    def on_rows_moved(self, parent, start, end, destinationParent, destinationRow):
        # calculate new position of the shifted items
        for i in range(start, end + 1):
            if destinationRow > start:
                new_index = destinationRow + (i - start) - 1
            else:
                new_index = destinationRow + (i - start)

            element = self.gui.listWidget_playlist.item(new_index).text()
            #print(f"Element '{element}' shifted from {i} to {new_index}")

        

    def show_playlength(self):
        """_update progress bar for total playlength for carrier with index [self.m['carrier_ix']


        :return errorstatus : False if o.k., True if error
        :rtype: Boolean
        :value :
        :rtype : any
        """
        errorstatus = False
        value = None
        # if not ffmpeg_installtools.is_ffmpeg_installed():
        #     errorstatus = True
        #     value = "NOCLEAR"
        #     return(errorstatus,value)
        ix = 0
        duration = 0
        self.toggle = True
        self.display_worker_message(f'loading playlist items, please wait, this can take a while')
        QApplication.processEvents()
        for x in self.readFileList[self.m["carrier_ix"]]:
            try:
                file_path =  self.readFilePath[self.m["carrier_ix"]][ix] + "/" + x
            except Exception as e:
                #print(f"show readFilePath index out of range at index: {self.m['carrier_ix']} [{ix}]")
                print(e)
                errorstatus = True
                errorstring = f"Error when calculating playlength. Exception: {str(e)}"
                return(errorstatus, errorstring)
            if not len(file_path) < 1:
                #wav_info = self.get_wav_info(file_path)
                #duration += wav_info['duration_seconds']
                #if duration Blödsinn, das kann passieren !
                #a = self.synthesizer_c.readsoundfile(file_path,"c")
                time.sleep(0.02)
                self.toggle = True

                if file_path.find("http://")>=0 or file_path.find("https://")>=0:
                    # if not ffmpeg_installtools.is_ffmpeg_installed():
                    #     errorstatus = True
                    #     value = "NOCLEAR"
                    #     break

                #TODO TODO TODO: Anzeige, dass nun ein länger dauernder Prozess startet (Read from URL)
                    ctime = datetime.now()
                    #print(f"start read URL list @ {ctime}")
                    #TODO TODO TODO: Ermitteln, of ffmpeg installiert ist. Wenn nein:autoinstall
                    errorstatus, aux = self.get_stream_duration(file_path)
                    if errorstatus:
                        #auxi.standard_errorbox(f"Error when determining duration of {file_path}. Giving up")
                        self.clear_project()
                        return(errorstatus, aux)    # the message of get_stream_duration (value was None here)
                    duration += aux
                    value = duration
                    #print(f"end read URL list @ {ctime}, duration: {duration}")
                #self.gui.label_audioset_name.setText("")
                #self.gui.label_audioset_name.setStyleSheet("background-color: #FFFFFF; color: black;")  # weiss
                else:
                    # only the duration is needed: no conversion to a temp wav as in readsoundfile
                    errorstatus, a = self.file_duration(file_path)
                    if errorstatus:
                        value = a
                        print("show_playlength, return error and break")
                        break
                    duration += a
                    value = duration
                #self.display_worker_message('')
                #QApplication.processEvents()
                #self.display_worker_message('')
                #QApplication.processEvents()
                self.toggle = False
            else: #TODO: check and replace by more meaningfull actions
                print("NNNNNNNNNN")
                # errorstatus = True
                # value = " length of reaffilelist < 1"
            ix += 1

        # print(f"Spieldauer: {wav_info['duration_seconds']} Sekunden")
        # print(f"Anzahl der Kanäle: {wav_info['n_channels']}")
        # print(f"Abtastrate: {wav_info['framerate']} Hz")
        # print(f"Sample-Breite: {wav_info['sampwidth_bytes']} Bytes")
        # print(f"Datenformat: {wav_info['data_format']}")
        #print(f"full duration of this carrier track: {duration}")
        return(errorstatus, value)

    def get_stream_duration(self,url):
        """_summary_

        :param url: URL of the streamed audiofile
        :type url: str
        :return: _description_
        :rtype: _type_
        """
        errorstatus = False
        if url in self.duration_cache:
            return(errorstatus, self.duration_cache[url])
        ffmpeg_command = [
            os.path.join(self.m["ffmpeg_path"], "ffmpeg"),
            "-user_agent", self.m["user_agent"],
            "-i", url,
            "-hide_banner"  # hide unnecessary info outputs
        ]        
        process = subprocess.Popen(ffmpeg_command, stderr=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            stdout, stderr = process.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            return(True, f"no answer from {url} within 30 s. Aborting procedure ")

        match1 = re.search(r"Failed to resolve", stderr.decode())
        match2 = re.search(r"Error opening input file", stderr.decode())
        if match1 or match2:
            errortext_suffix = f"Error when trying to connect to URL {url}. Aborting procedure"
            #auxi.standard_errorbox(errortext_suffix + " Aborting procedure ")
            value = errortext_suffix + " Aborting procedure "
            errorstatus = True
            return(errorstatus, value)
        # Dauer aus der ffmpeg-Ausgabe extrahieren
        match = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", stderr.decode())
        if match:
            hours, minutes, seconds = map(float, match.groups())
            value = hours * 3600 + minutes * 60 + seconds  # Dauer in Sekunden
            self.duration_cache[url] = value
        else:
            value = f"Error when trying to get duration of stream {url}. Aborting procedure "
            errorstatus = True
            return(errorstatus, value)
        return(errorstatus, value)

    def file_duration(self, file_path):
        """playing time of a local audio file in s, cached; soundfile reads wav, mp3, flac, ogg
        directly, otherwise ffprobe
        :return: errorstatus, duration in s or errorstring"""
        if file_path in self.duration_cache:
            return(False, self.duration_cache[file_path])
        if not os.path.isfile(file_path):
            return(True, f"Error: Cannot find file {file_path}")
        try:
            info = sf.info(file_path)
            value = info.frames / info.samplerate
        except Exception:
            cmd = [os.path.join(self.m["ffmpeg_path"], "ffprobe"), "-v", "error", "-show_entries",
                   "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", file_path]
            try:
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                value = float(res.stdout.strip())
            except (OSError, ValueError, subprocess.TimeoutExpired):
                return(True, f"Error when determining the duration of {file_path}")
        self.duration_cache[file_path] = value
        return(False, value)

    # # Beispielaufruf
    # stream_url = "https://example.com/audio.mp3"
    # duration = get_stream_duration(stream_url)
    # if duration:
    #     print(f"Die Gesamtdauer beträgt: {duration:.2f} Sekunden")
    # else:
    #     print("Dauer konnte nicht ermittelt werden.")


    def carrierselect_update(self,*argv):
        """updates ccarrier selector combobox with new carrier frequencies
        if argv[0] is passed and contains the vale 'custom_carriers', the carrier frequencies are taken from the custom carrier table

        """
        #generate combobox entry list
        if len(self.m["carrierarray"]) > 0 and len(argv) > 0:
            #carrier_array = np.array(self.m["carrierarray"])
            if argv[0] == "nup":
                carrier_array = np.array(self.m["carrierarray"])
                pass
            else:
                carrier_array = np.array(argv[0])
            #carrierselector = carrier_array.tolist()
        else:
            carrier_array = np.arange(self.m["fc_low"], self.cf_HI+1, self.m["carrier_distance"])
        #carrier_array = TODO: entrypoint for individual carrierfrequencies, read array from editor
        # flex_carrier_table
        carrierselector = carrier_array.tolist()
        self.gui.comboBox_cur_carrierfreq.clear()
        for cf in carrierselector:
            self.gui.comboBox_cur_carrierfreq.addItem(str(cf))
        self.m["carrierarray"] = carrier_array

    def on_value_changed(self, value):
        # Reagiere sofort, wenn der Wert geändert wird und die Spinbox nicht den Fokus hat
        #print(f"###########Focus unclear")
        if self.gui.spinBox_numcarriers.value() != self.previous_value:
            #print(f"Wert durch Pfeiltasten geändert: {value}")
            # Aktualisiere den vorherigen Wert
            self.previous_value = value
            self.freq_carriers_update()

    def on_editing_finished(self):
        """slot function of spinbox self.gui.spinBox_numcarriers
        initiates updating of the number of carriers
        """
        self.freq_carriers_update()
        #print("on editing finished")

    def freq_carriers_update(self,*argv):
        """
        append or remove i elements to/from carrier list, i being the difference between the old number and
        the new number either selected with Spinbox or taken from custom carrier table

        (1) gets number of carriers from Spinbox or custom carrier table

        (2) validates the number

        (3) initializes or removes i new elements in self.readFileList

        (4) transfers new number to model variable self.m["numcarriers"]  

        (5) sets lowest and highest carrier frequencies 

        (6) calls self.carrierselect_update()

        :parameters : *argv, variable number of args
        : 1st arg: custom_carriers: list of custom carrier frequencies in kHz
        :type : list
        :return: False on failure
        :rtype: Boolean
        """
        # TODO test what happens if empty ? check if not empty; if populated, re-read values into current table
        # (1) check if empty  >>>>DONE
        # (2) check if deviates from old list >>>>DONE
        # (3) import of URL playlists: same files on all carriers, check ; also interruptions possible
        # (4) clear sourcelists when importing m3u playlists >>>>> DONE
        # (5) emit info message on slowness when reading from URLs because of temp files
        #TODO TODO TODO: good errorhandling einbauen
        custom_flag = False
        self.numcarriers_old = self.m["numcarriers"]
        custom_carriers = []
        if len(argv) > 1:
            custom_flag = True
            for x in argv[1]:
                if len(x) > 0:
                    if self.isnumeric(x)[0]: ###########TODO: chars are a problem
                        custom_carriers.append(float(x))
                        self.m["carrierarray"] = custom_carriers
                    elif len(x) > 0:
                        auxi.standard_errorbox("custom carrier table contains non-numeric values, please correct !")
                        return False
            numcar = len(custom_carriers)
            if numcar > 0:
                self.adapt_spacing_to_custom_carriers(custom_carriers)
            self.gui.spinBox_numcarriers.valueChanged.disconnect(self.on_value_changed)
            self.gui.spinBox_numcarriers.setProperty("value", numcar)
            self.gui.spinBox_numcarriers.valueChanged.connect(self.on_value_changed)
            if len(self.m["carrierarray"]) > 0: #TODO: check what happens if only 1 carrier is selected --> catch in validator
                fc_low = float(self.m["carrierarray"][0])
                self.cf_HI = float(self.m["carrierarray"][-1])
                self.gui.lineEdit_fc_low.setText(str(fc_low))

        else:
            numcar = self.gui.spinBox_numcarriers.value()
        #TODO: make dependent on whether customcarriers or not ! >>>> DONE ?

        valid, errortext = self.validate_params()
        if not valid:
            self.gui.spinBox_numcarriers.valueChanged.disconnect(self.on_value_changed)
            self.gui.spinBox_numcarriers.editingFinished.disconnect(self.on_editing_finished)
            auxi.standard_errorbox(errortext)
            self.gui.spinBox_numcarriers.setProperty("value", self.numcarriers_old)
            time.sleep(0.1)
            self.gui.spinBox_numcarriers.valueChanged.connect(self.on_value_changed)
            self.gui.spinBox_numcarriers.editingFinished.connect(self.on_editing_finished)
            if len(argv) > 1:
                self.open_table_dialog()
            return False

        if numcar > self.numcarriers_old:
            #extend list
            curlen = self.numcarriers_old
            delta = numcar - self.numcarriers_old
            #TODO: Filelist wird hier aus m3u um 1 Zeile gekürzt
            for i in range(delta):
                self.readFileList.append([])
                self.readFileList[curlen + i] = [] #TODO TODO TODO: CHECK: voher hatte ich -1 , hier wird eine m3u Liste gekürzt
                self.oldFileList.append([])
                self.oldFileList[curlen + i] = []
                self.readFilePath.append([])
                self.readFilePath[curlen + i] = []
        elif numcar < self.numcarriers_old:
            delta = self.numcarriers_old - numcar
            if not self.load_index:
                msg = QMessageBox()
                msg.setIcon(QMessageBox.Question)
                msg.setText("Warning")
                msg.setInformativeText(f"you are about to delete the last {delta} carriers. The corresponding playlists will be removed. Do you want to proceed")
                msg.setWindowTitle("Delete carriers")
                msg.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
                msg.buttonClicked.connect(self.popup)
                msg.exec_()

                if self.yesno == "&Yes":
                    for i in range(delta):
                        try:
                            del self.readFileList[self.numcarriers_old - 1 - i]
                        except:
                            pass
                        try:
                            del self.oldFileList[self.numcarriers_old - 1 - i]
                        except:
                            pass
                        try:
                            del self.readFilePath[self.numcarriers_old - 1 - i]
                        except:
                            pass
                else:
                    #self.gui.spinBox_numcarriers.editingFinished.disconnect(self.freq_carriers_update)
                    self.gui.spinBox_numcarriers.valueChanged.disconnect(self.on_value_changed)
                    self.gui.spinBox_numcarriers.editingFinished.disconnect(self.on_editing_finished)
                    self.gui.spinBox_numcarriers.setProperty("value", self.numcarriers_old)
                    time.sleep(0.1)
                    #self.gui.spinBox_numcarriers.editingFinished.connect(self.freq_carriers_update)
                    self.gui.spinBox_numcarriers.valueChanged.connect(self.on_value_changed)
                    self.gui.spinBox_numcarriers.editingFinished.connect(self.on_editing_finished)
                    return False
            else:
                for i in range(delta):
                    del self.readFileList[self.numcarriers_old - 1 - i]
                    del self.oldFileList[self.numcarriers_old - 1 - i]
                    del self.readFilePath[self.numcarriers_old - 1 - i]

        self.m["numcarriers"] = numcar
        #### TODO TODO TODO if custom table --> custom_flag needs to be True
        if len(self.m["carrierarray"]) > 0 and custom_flag: #TODO: simplify
            pass
        else:
            fc_low = float(self.gui.lineEdit_fc_low.text())#TODO make this visible to validator
            self.cf_HI = fc_low + (self.m["numcarriers"] - 1) * self.m["carrier_distance"]
        if custom_flag:
            self.carrierselect_update(custom_carriers)
        else:
            self.carrierselect_update()
        return True
    
    def adapt_spacing_to_custom_carriers(self, custom_carriers):
        """set the carrier distance field to the smallest spacing of the custom carriers for the
        validation (carrier spacing >= 2*audio bandwidth); the frequencies themselves are fixed:
        - one carrier: the spacing is meaningless, it is raised to 2*audio bandwidth if necessary
        - carriers closer than 2*audio bandwidth: the audio bandwidth is reduced (down to 2.5 kHz)
        with an infobox, otherwise validate_params reports the conflict as before
        """
        audioBW = float(self.gui.lineEdit_audiocutoff_freq.text())
        if len(custom_carriers) > 1:
            # minimum difference between two carrier frequencies in a non-equally spaced list
            spacing = float(np.min(np.diff(np.sort(custom_carriers))))
            if spacing < 2*audioBW:
                newBW = np.floor(spacing/2*10)/10
                if newBW >= 2.5:
                    auxi.standard_infobox(f"The smallest carrier spacing is {spacing:g} kHz, the audio bandwidth "
                                          f"({audioBW:g} kHz) must be at most half of it. The audio bandwidth has "
                                          f"been reduced to {newBW:g} kHz.")
                    self.gui.lineEdit_audiocutoff_freq.setText(f"{newBW:g}")
                    self.m["audioBW"] = newBW
        else:
            current = float(self.gui.lineEdit_carrierdistance.text())
            spacing = max(current, 2*audioBW)
            if spacing > current:
                auxi.standard_infobox(f"Only one carrier: the carrier spacing has been set from {current:g} kHz "
                                      f"to {spacing:g} kHz (2 x audio bandwidth {audioBW:g} kHz). "
                                      "It has no effect with a single carrier.")
        self.gui.lineEdit_carrierdistance.setText(f"{spacing:g}")
        self.m["carrier_distance"] = spacing

    def popup(self,i):
        """
        """
        self.yesno = i.text()

    def isfloat(self,num):
        try:
            float(num)
            return True
        except ValueError:
            auxi.standard_errorbox("invalid characters, must be numeric float value !")
            return False

    def isint(self,num):
        try:
            int(num)
            return True
        except ValueError:
            auxi.standard_errorbox("invalid characters, must be numeric integer value !")
            return False

    def isnumeric(self,s):
        # Versuche, das deutsche Locale zu verwenden (Komma als Dezimaltrennzeichen)
        locale.setlocale(locale.LC_NUMERIC, 'de_DE.UTF-8')  # Für deutsches Format
        try:
            a = locale.atof(s)  # Parst eine Zahl mit deutschem Format
            return True, ""
        except ValueError:
            pass  # Wenn es nicht im deutschen Format ist, versuche es im englischen Format

        # Zurück zum englischen Locale für das Standardformat (Punkt als Dezimaltrennzeichen)
        locale.setlocale(locale.LC_NUMERIC, 'en_US.UTF-8')
        try:
            a = locale.atof(s)  # Parst eine Zahl mit englischem Format
            return True, ""
        except ValueError:
            errortext = "value is not numeric"
            return False, errortext

    def validate_params(self,*argv):
        """_validates certain parameter conditions which must be fulfilled for meaningful settings,
        e.g. carrier distance > 2* Audio-BW_
        :return: valid: True if all conditions met, else False
        :rtype: boolean
        :return: errortext: string specifying the type of violation
        :rtype: str
        """
        cc_LABEL = False
        if len(argv) > 1: #TODO DUMMY so far
            if argv[2].find("custom_carrier") == 0:
               cc_LABEL = True
               pass
            pass
        audioBW = float(self.gui.lineEdit_audiocutoff_freq.text())
        carrier_distance = float(self.gui.lineEdit_carrierdistance.text())
        sample_rate = int(self.gui.comboBox_targetSR.currentText())
        f_LO = float(self.gui.lineEdit_LO.text())
        fc_low = float(self.gui.lineEdit_fc_low.text())
        numcarriers = self.gui.spinBox_numcarriers.value()
        modfactor = float(self.gui.lineEdit_modfactor.text())
        if (carrier_distance < 2*audioBW):# and not self.load_index: ????
            self.rule_viol = True
            errortext = "carrier spacing is less than 2*audio bandwidth, this is not allowed, please either increase carrier spacing or reduce audio bandwidth"
            #self.gui.lineEdit_carrierdistance.setText(str(self.m["carrier_distance"]))
            #self.gui.lineEdit_audiocutoff_freq.setText(str(self.m["audioBW"]))
            print("return false from validate")
            return False, errortext
        #Fclow + numcarriers * DeltaC <  LO + BW/2 - AudioBW
        highlimit = f_LO + sample_rate/2 - audioBW
        lowlimit = f_LO - sample_rate/2 + audioBW
        violate_low = fc_low < lowlimit
        #violate_high = fc_low + carrier_distance * numcarriers > highlimit
        violate_high = self.cf_HI > highlimit
        if violate_low or violate_high :# and not self.load_index: ????
            self.rule_viol = True
            #Fclow > f_LO – samplerate/2 + AudioBW 
            if violate_low:
                errortext = "lowest carrier frequency is below the lowest edge of the band ()" + str(lowlimit) +"), please correct one or more of the following parameters: LO frequency, Rec-Bandwidth, lowest carrier frequency, carrier distance or audio cutoff frequency"
            if violate_high:
                errortext = "highest carrier frequency (" + str(fc_low + carrier_distance * numcarriers) + ") is above the highest edge of the band " + str(highlimit) +", please correct one or more of the following parameters: LO frequency, Rec-Bandwidth, lowest carrier frequency, carrier distance, number of carriers or audio cutoff frequency"
            if violate_low and violate_high:
                errortext = "lowest and highest carrier frequency are out of the band. Low limit: " + str(lowlimit) + ", please correct one or more of the following parameters: LO frequency, Rec-Bandwidth, lowest carrier frequency, carrier distance, number of carriers or audio cutoff frequency"

            print("return false from validate")
            return False, errortext
        if modfactor < 0.01 or modfactor > 1:
            errortext = "Modulation factor out of range, value must be >= 0.01 and <= 1"
            return False, errortext
        return True, ""

    def RecBW_update(self,*argv):
        """slot function for the recording Bandwidth (=SR) combobox; sets the model parameter self.m['sample_rate'] and triggers validation"""
        RecBW = int(self.gui.comboBox_targetSR.currentText()) #TODO: redundant ?
        valid, errortext = self.validate_params()
        if not valid:
            auxi.standard_errorbox(errortext)
            self.gui.comboBox_targetSR.setCurrentIndex(self.m["SR_currindex"])
            return False
        self.m["sample_rate"] = int(self.gui.comboBox_targetSR.currentText())
        self.m["SR_currindex"] = self.gui.comboBox_targetSR.currentIndex()
        #self.freq_carriers_update()

    def audioBW_update(self,*argv):
        """slot function for the audio Bandwidth line_edit; sets the model parameter m['audioBW'] and triggers validation"""
        audioBW = self.gui.lineEdit_audiocutoff_freq.text()
        if not self.isnumeric(audioBW):
            auxi.standard_errorbox("invalid characters, must be numeric value !")
            self.gui.lineEdit_audiocutoff_freq.setText(str(self.m["audioBW"]))
            return False
        # else: TODO: remove after tests
        #     self.m["audioBW"] = float(self.gui.lineEdit_audiocutoff_freq.text())
        if (float(audioBW) < 2.5) or (float(audioBW) > 16):
            auxi.standard_errorbox("audio bandwidth outside the range 2.5 - 16 kHz. Value must be in this interval, please cahnge")
            self.gui.lineEdit_audiocutoff_freq.setText(str(self.m["audioBW"]))
            return False
        valid, errortext = self.validate_params()
        if not valid:
            auxi.standard_errorbox(errortext)
            self.gui.lineEdit_audiocutoff_freq.setText(str(self.m["audioBW"]))
            return False
        self.m["audioBW"] = float(self.gui.lineEdit_audiocutoff_freq.text())
        if len(argv) > 0:
            c = argv[0]
            #print(f"argv in AudioBWupdate: {argv}")
            if c.find("nup") == 0:
                return
        self.freq_carriers_update()
        #print(f"carrier spacing: {self.m['audioBW']}")

    def LO_update(self,*argv):
        """slot function for the LO frequency line_edit; sets the model parameter m['LO'] and triggers validation"""
        cf_LO = self.gui.lineEdit_LO.text()
        if not self.isnumeric(cf_LO):
            auxi.standard_errorbox("invalid characters, must be numeric value !")
            self.gui.lineEdit_LO.setText(str(self.m["LO"]))
            return False
        valid, errortext = self.validate_params()
        if not valid:
            auxi.standard_errorbox(errortext)
            self.gui.lineEdit_LO.setText(str(self.m["LO"]))
            return False
        self.m["LO"] = float(self.gui.lineEdit_LO.text())
        if len(argv) > 0:
            c = argv[0]
            #print(f"argv in LO_update: {argv}")
            if c.find("nup") == 0:
                return
        self.freq_carriers_update()

    def modfactor_update(self,*argv):
        """slot function for the modulation factor line_edit; sets the model parameter m['modfactor'] and triggers validation"""
        self.gui.lineEdit_modfactor.editingFinished.disconnect(self.modfactor_update)
        modfactor = self.gui.lineEdit_modfactor.text()
        if not self.isnumeric(modfactor):
            auxi.standard_errorbox("invalid characters in modulation factor, must be numeric value !")
            self.gui.lineEdit_modfactor.setText(str(self.m["modfactor"]))
            self.gui.lineEdit_modfactor.editingFinished.connect(self.modfactor_update)
            return False
        valid, errortext = self.validate_params()
        if not valid:
            auxi.standard_errorbox(errortext)
            self.gui.lineEdit_modfactor.setText(str(self.m["modfactor"]))
            self.gui.lineEdit_modfactor.editingFinished.connect(self.modfactor_update)
            return False
        self.m["modfactor"] = float(self.gui.lineEdit_modfactor.text())
        #self.freq_carriers_update()
        self.gui.lineEdit_modfactor.editingFinished.connect(self.modfactor_update)

    def fc_low_update(self,*argv):
        """slot function for the low carrier frequency line_edit; sets the model parameter m['fc_low'] 
        and triggers validation"""
        #self.gui.lineEdit_fc_low.setText(str(self.cf_LO)) TODO: remove self.cf_LO
        fc_low = self.gui.lineEdit_fc_low.text()
        if not self.isnumeric(fc_low):
            auxi.standard_errorbox("invalid characters, must be numeric value !")
            self.gui.lineEdit_fc_low.setText(str(self.m["fc_low"]))
            return False
        valid, errortext = self.validate_params()
        if not valid:
            auxi.standard_errorbox(errortext)
            self.gui.lineEdit_fc_low.setText(str(self.m["fc_low"]))
            return False
        self.m["fc_low"] = float(self.gui.lineEdit_fc_low.text())
        if len(argv) > 0:
            c = argv[0]
            #print(f"argv in fc_low_update: {argv}")
            if c.find("nup") == 0:
                return
        #####TODO TODO TODO: check if argv necessary otherwise no custom carrier treatment
        self.freq_carriers_update()
        #print(f"carrier spacing: {self.m['fc_low']}")

    def carrierdistance_update(self,*argv):
        """slot function for the carrier distance line_edit; sets the model parameter m["carrier_distance"] and triggers validation"""
        self.gui.lineEdit_carrierdistance.editingFinished.disconnect(self.carrierdistance_update)
        old_carrierdistance = self.m["carrier_distance"]
        carrier_delta = self.gui.lineEdit_carrierdistance.text()
        if not self.isnumeric(carrier_delta):
            auxi.standard_errorbox("invalid characters, must be numeric float value !")
            self.logger.error("plot_res_spectrum: wrong format of carrier distance")
            self.gui.lineEdit_carrierdistance.setText(str(self.m["carrier_distance"]))
            self.gui.lineEdit_carrierdistance.editingFinished.connect(self.carrierdistance_update)
            return False
        # if float(carrier_delta) < 0.1: #TODO: redundant, carrier_delta must be > 2*audioBW, audioBW must be > 2.5
        #     auxi.standard_errorbox("invalid carrier spacing, must be numeric float value > 0.1!")
        #     self.logger.error("plot_res_spectrum: wrong value of carrier distance")
        #     self.gui.lineEdit_carrierdistance.setText(str(self.m["carrier_distance"]))
        #     return False
        valid, errortext = self.validate_params()
        if not valid:
            auxi.standard_errorbox(errortext)
            self.gui.lineEdit_carrierdistance.setText(str(old_carrierdistance))
            self.gui.lineEdit_carrierdistance.editingFinished.connect(self.carrierdistance_update)
            return False
        
        nup = False
        self.m["carrier_distance"] = float(self.gui.lineEdit_carrierdistance.text())
        if len(argv) > 0:
            c = argv[0]
            #print(f"argv in fc_low_update: {argv}")
            if c.find("nup") == 0:
                nup = True
        if not nup:       
            self.freq_carriers_update()
        self.load_index = False
        self.gui.lineEdit_carrierdistance.editingFinished.connect(self.carrierdistance_update)
        #print(f"carrier spacing: {self.m['carrier_distance']}")
        return True
    
    def select_tree(self):
        """
        initiates buildup of file selection tree
        :param : none
        :raises [ErrorType]:none
        :returns: none
        """  
        self.gui.pushButton_select_source.clicked.disconnect(self.select_tree)
        root_directory = QFileDialog.getExistingDirectory(self.m["QTMAINWINDOWparent"], "Please chose source file directory", self.default_directory)
        if root_directory:
            self.fillsourcelist(root_directory)
            self.m["metadata"]["last_audiosource_path"] = root_directory
            auxi.keep_dialog_keys(self.m["metadata"])
            stream = open("config_wizard.yaml", "w")
            yaml.dump(self.m["metadata"], stream)
            stream.close()
        self.gui.pushButton_select_source.clicked.connect(self.select_tree)


    def add_children(self, parent, directory):
        for name in QDir(directory).entryList(QDir.NoDotAndDotDot | QDir.AllDirs):
            path = QDir(directory).absoluteFilePath(name)
            child = QTreeWidgetItem(parent, [name])
            child.setData(0, Qt.UserRole, path)
            self.add_children(child, path)

    # def on_tree_item_clicked(self, item, column):
    #     path = item.data(0, Qt.UserRole)
    #     #self.gui.listWidget_playlist.clear()
    #     for name in QDir(path).entryList(QDir.NoDotAndDotDot | QDir.Files):
    #         self.gui.listWidget_playlist.addItem(name)

    def fillsourcelist(self, rootdir):
        self.gui.listWidget_sourcelist.clear()
        item = QtWidgets.QListWidgetItem()
        self.gui.listWidget_sourcelist.addItem(item)
        ix = 0
        self.current_listdir = ""
        for x in os.listdir(rootdir):

            if x.endswith(".wav") or x.endswith(".mp3"):
                if True: #x != (self.m["my_filename"] + self.m["ext"]): #TODO: obsolete old form when automatically loading opened file to playlist
                    _item = self.gui.listWidget_sourcelist.item(ix)
                    _item.setText(x)
                    fnt = _item.font()
                    fnt.setPointSize(11)
                    _item.setFont(fnt)
                    item = QtWidgets.QListWidgetItem()
                    self.gui.listWidget_sourcelist.addItem(item)
                    ix += 1
                    self.current_listdir = rootdir

    def playlist_update_delayed(self,dum,first,last):
        """intermediate function to call playlist_update() with a delay of 0.1 seconds

        :param dum: dummy parameter
        :type dum: not specified
        :param first: dummy parameter
        :type first: not specified
        :param last: dummy parameter
        :type last: not specified
        """
        #print(f"playlist_update, signal addrow: first ix: {first}, last ix: {last}")
        QTimer.singleShot(0, self.playlist_update)

    def playlist_update(self):
        """_currently loaded playlist in self.gui.listWidget_playlist is bering transferred 
        to the central list of playlists self.readFileList[self.m["carrier_ix"]]. Then playlist_purge()
        is called
        """
        try:
            self.gui.listWidget_playlist.model().rowsInserted.disconnect(self.playlist_update_delayed)
        except:
            pass
        try:
            self.oldFileList[self.m["carrier_ix"]] = copy.deepcopy(self.readFileList[self.m["carrier_ix"]])
            #TODO TODO TODO: Bei Indexerhöhung muss ein dummy self.oldFileList[self.m["carrier_ix"]] mit dem erhöhten Index angelegt werden, sonst stürzt später due diff-Methode in purge ab
        except:
            self.oldFileList = []

        self.readFileList[self.m["carrier_ix"]] = [self.gui.listWidget_playlist.item(i).text() for i in range(self.gui.listWidget_playlist.count())]
        self.playlist_purge()
        errorstate, value = self.show_playlength()
        if errorstate:
            self.errorhandler(value)
            self.gui.listWidget_playlist.model().rowsInserted.connect(self.playlist_update_delayed)
            return
        duration = value
        self.display_worker_message("playlist up to date")
        QApplication.processEvents()
        # if not duration:
        #     return False
        self.show_fillprogress(duration)
        self.gui.listWidget_playlist.model().rowsInserted.connect(self.playlist_update_delayed)
        #print("playlist_update")
        # try:
        #     for file in readFileList:
        #         with open(file) as lstf:
        #             filesRead = lstf.read()
        #             print(filesRead)
        #             # return(filesReaded)

        # except Exception as e:
        #     print("the selected file is not readable because :  {0}".format(e)) 

    def playlist_purge(self):
        """_update path information in self.readFilePath for the corresponding readFileList at index  self.m['carrier_ix']
        """
        ix_diff = self.find_first_difference(self.oldFileList[self.m["carrier_ix"]] , self.readFileList[self.m["carrier_ix"]] )
        try:
            if len(self.readFileList[self.m["carrier_ix"]] ) <= len(self.oldFileList[self.m["carrier_ix"]] ):
                self.readFilePath[self.m["carrier_ix"]] = self.delete_at_index(self.readFilePath[self.m["carrier_ix"]], ix_diff)
            else:
                self.readFilePath[self.m["carrier_ix"]] = self.insert_or_append(self.readFilePath[self.m["carrier_ix"]], ix_diff, self.current_listdir)
            #print(f"playlist purge: change index: {ix_diff}, playlist: {self.readFileList[self.m['carrier_ix']] }, pathlist: {self.readFilePath[self.m['carrier_ix']]}")
        except:
            print("playlist purge: no difference, no action")

    def insert_or_append(self,pathlist, ix, element):

        if ix < len(pathlist):
            pathlist.insert(ix, element)
        else:
            pathlist.append(element)
        return pathlist

    def delete_at_index(self,pathlist, ix):
        if 0 <= ix < len(pathlist):
            del pathlist[ix]
        return pathlist

    def find_first_difference(self, list1, list2):
        min_length = min(len(list1), len(list2))

        for i in range(min_length):
            if list1[i] != list2[i]:
                return i

        if len(list1) != len(list2):
            return min_length

        return None  # Die Listen sind identisch
    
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
        if _key.find("cm_synthesizer") == 0 or _key.find("cm_all_") == 0:
            #set mdl-value
            self.m[_value[0]] = _value[1]
            if _value[0] == "recording_path":
                print("recording path received")
                print(_value)
                print(self.m["recording_path"])
        if _key.find("cui_synthesizer") == 0:
            _value[0](_value[1]) #STILL UNCLEAR
        # if _key.find("cexex_canvasbuild") == 0 or _key.find("cexex_all_") == 0:
        #     if  _value[0].find("canvasbuild") == 0:
        #         print("resize action triggered in synthesizer")
        #         _value[1].resize_initialize()
        if _key.find("cexex_synthesizer") == 0  or _key.find("cexex_all_") == 0:
            if  _value[0].find("updateGUIelements") == 0:
                self.updateGUIelements()
            if  _value[0].find("reset_GUI") == 0:
                self.reset_GUI()
            if  _value[0].find("logfilehandler") == 0:
                self.logfilehandler(_value[1])
            if  _value[0].find("timertick") == 0:
                if not self.m["ffmpeg_autocheck"]:
                    #print(f"timertick: value of self.m['ffmpeg_autocheck'] {self.m["ffmpeg_autocheck"]}")
                    #self.m["ffmpeg_autocheck"] = True
                    #self.checkffmpeg_install()
                    pass

                #print(f"timertick: value of self.m['ffmpeg_autocheck'] {self.m["ffmpeg_autocheck"]}")
                if self.syntesisrunning:
                    self.blinkstate = self.blinksynth(self.blinkstate)
                    #self.PupdateSignalHandler()

    def logfilehandler(self,_value):
        if _value is False:
            self.logger.debug("abstract module: INACTIVATE LOGGING")
            self.logger.setLevel(logging.ERROR)
        else:
            self.logger.debug("abstract module: REACTIVATE LOGGING")
            self.logger.setLevel(logging.DEBUG)

    def blinksynth(self,state):
        """
        let create button blink
        """
        if state:
            self.gui.synthesizer_pushbutton_create.setStyleSheet("background-color: " + self.cancel_background_color.name() + "; color: gray;")
        else:
            self.gui.synthesizer_pushbutton_create.setStyleSheet("background-color: lightblue; color: gray;")
        state = not state
        return state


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
        #print("synthesizer: updateGUIelements")
        #self.gui.DOSOMETHING

    def reset_GUI(self):
        pass


    def open_table_dialog(self):
        """
        opens a Dialogue widget as a floating TableWidget,which allows to enter individual carrier frequencies. On pressin enter, the row data are returned
        :params : none
        :returns: row
        :rtype : list
        """
        dialog = TableDialog(None)
        self.populate_table(dialog.table, self.m["carrierarray"])

        if dialog.exec_() == QDialog.Accepted:  # Wenn der Benutzer auf 'Enter' klickt
            #dialog.set_table_data()
            #self.custom_carriers  
            custom_carriers = dialog.get_table_data()
            #print("Eingegebene Daten:")
            for row in custom_carriers:
                #print(row)
                pass
        self.freq_carriers_update(self,custom_carriers)
        self.fc_low_update('nup')

    def populate_table(self, table, values):
        rows = len(values)
        #table.setRowCount(rows)

        # Tabelle mit Float-Werten füllen
        for i, value in enumerate(values):
            item = QTableWidgetItem(f"{value:.2f}")  # Float-Wert formatieren
            table.setItem(i, 0, item)  # (Zeile, Spalte)


    def url_problem(self, url):
        """reason why a URL cannot be used for the synthesis, None if it can: live streams
        have no duration (downloading them in readsoundfile would never end), unreachable
        URLs (e.g. 403 Forbidden, 404) would make the later playtime check clear the project"""
        cmd = [os.path.join(self.m["ffmpeg_path"], "ffmpeg"), "-hide_banner",
               "-user_agent", self.m["user_agent"], "-i", url]
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            return "no answer within 20 s (live stream?)"
        except OSError as exc:
            return f"ffmpeg could not be started ({exc})"
        err = res.stderr.decode(errors="replace")
        if "Duration: N/A" in err:
            return "live stream without duration"
        m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", err)
        if m:
            # remembered for show_playlength, which would otherwise ask ffmpeg again
            self.duration_cache[url] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
            return None
        m = re.search(r"(Server returned [^\r\n]*|HTTP error [^\r\n]*|Failed to resolve[^\r\n]*|"
                      r"Connection refused|Connection timed out|No route to host)", err)
        return f"not reachable ({m.group(1).strip()})" if m else "duration cannot be determined"

    def import_m3u(self):
        """import an m3u playlist with special format containing fields of the form
        #EXTGRP: <carrierfrequency>
        where <carrierfrequency> is a number specifying the carrier frequency in kHz for the following sub-playlist

        (1) read last importpath, if not found set to current directory

        (2) open m3u file, parse lines and compose self.readFileList and self.readFilePath

        (3) call update of carrier frequencies
        """
        #TODO: good errorhandling
        self.clear_project()
        self.activate_control_elements(False)
        self.m3uflag = True
        self.m["proj_loaded"] = True
        self.gui.listWidget_sourcelist.clear()
        self.gui.pushButton_importProject.clicked.disconnect(self.import_m3u)
        try:
            stream = open("config_wizard.yaml", "r")
            self.m["metadata"] = yaml.safe_load(stream)
            stream.close()
            if "last_m3u_path" in self.m["metadata"]:
                self.m["last_m3u_path"] = self.m["metadata"]["last_m3u_path"]
            else:
                self.m["metadata"]["last_m3u_path"] = os.getcwd()
        except:
            self.m["metadata"]["last_m3u_path"] = os.getcwd()

        filters = "m3u files (*.m3u);; all files (*.*)"
        selected_filter = "m3u files (*.m3u)"

        filename =  QtWidgets.QFileDialog.getOpenFileName(self.m["QTMAINWINDOWparent"],
                                                        "Open data file"
                                                        ,self.m["metadata"]["last_m3u_path"] , filters, selected_filter)

        self.m["metadata"]["last_m3u_path"] = Path(filename[0]).parent.as_posix()
        auxi.keep_dialog_keys(self.m["metadata"])
        stream = open("config_wizard.yaml", "w")
        yaml.dump(self.m["metadata"], stream)
        stream.close()

        if not filename[0]:                         # file dialog cancelled
            self.activate_control_elements(True)
            self.gui.pushButton_importProject.clicked.connect(self.import_m3u)
            return

        # read with the parser of the player and the station editor (dev_drivers/playlist_paths.py),
        # so that both the station lists of the station editor and the older synthesizer m3u files
        # (#EXTPARAM_BW / #EXTPARAM_RECLENGTH after the first #PLAYLIST) are understood
        params, stations, problems = read_station_m3u_raw(filename[0])
        base = os.path.dirname(os.path.abspath(filename[0]))
        prefix = params.get("FILEPREFIX", "")
        # check all URLs in parallel (each ffmpeg query takes seconds, live streams up to the timeout)
        # while the GUI stays responsive
        urls = {entry_path(entry, prefix, base) for sta in stations for _, entry in sta["titles"]}
        urls = [u for u in urls if is_url(u)]
        url_why = {}
        if urls:
            self.display_worker_message(f"checking {len(urls)} URL(s), please wait")
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, len(urls))) as pool:
                futures = {pool.submit(self.url_problem, u): u for u in urls}
                while not all(f.done() for f in futures):
                    QApplication.processEvents()
                    time.sleep(0.05)
                url_why = {futures[f]: f.result() for f in futures}
            self.display_worker_message("")
        self.readFileList = []
        self.readFilePath = []
        custom_carriers = []
        bandwidths = []
        used = set()
        for sta in stations:
            name = sta["name"] or f"line {sta['line']}"
            try:
                # older files may give the frequency as <text>_<frequency>
                f_khz = parse_frequency(str(sta["freq"]).split("_")[-1], 1e3) / 1e3
            except ValueError:
                problems.append(f"'{name}': no valid frequency (#EXTGRP), left out")
                continue
            if f_khz in used:
                problems.append(f"'{name}': {f_khz:g} kHz is used twice, left out")
                continue
            if not sta["titles"]:
                problems.append(f"'{name}': no titles, left out")
                continue
            filelist, filepath = [], []
            for _, entry in sta["titles"]:
                element = entry_path(entry, prefix, base)
                if is_url(element):
                    why = url_why.get(element)
                else:
                    # a missing file would make the later playtime check clear the project
                    why = None if os.path.isfile(element) else "file not found"
                if why:
                    problems.append(f"'{name}': {why}, title left out: {element}")
                    continue
                if is_url(element):
                    cut = element.rfind("/")
                    filepath.append(element[:cut])
                    filelist.append(element[cut + 1:])
                else:
                    filepath.append(Path(element).parent.as_posix())
                    filelist.append(Path(element).name)
            if not filelist:
                problems.append(f"'{name}': no title left, station left out")
                continue
            used.add(f_khz)
            self.readFileList.append(filelist)
            self.readFilePath.append(filepath)
            custom_carriers.append(f"{f_khz:g}")
            if str(sta["bw"]).strip():
                try:
                    bandwidths.append(parse_frequency(sta["bw"], 1e3) / 1e3)
                except ValueError:
                    problems.append(f"'{name}': cannot read bandwidth '{sta['bw']}'")
        # the synthesizer expects ascending carrier frequencies (carrier spacing check);
        # station lists of the station editor may be in any order
        order = sorted(range(len(custom_carriers)), key=lambda k: float(custom_carriers[k]))
        custom_carriers = [custom_carriers[k] for k in order]
        self.readFileList = [self.readFileList[k] for k in order]
        self.readFilePath = [self.readFilePath[k] for k in order]
        if not self.readFileList:
            auxi.standard_errorbox(f"No carrier could be read from {Path(filename[0]).name}."
                                   + ("\n\n- " + "\n- ".join(problems[:15]) if problems else ""))
            self.activate_control_elements(True)
            self.gui.pushButton_importProject.clicked.connect(self.import_m3u)
            return

        # global parameters; the synthesizer has one audio bandwidth for all carriers: the global
        # #EXTPARAM_BW, else the largest bandwidth of the stations
        try:
            bw = parse_frequency(params["BW"], 1e3) / 1e3 if params.get("BW") else (max(bandwidths) if bandwidths else None)
        except ValueError:
            bw = None
            problems.append(f"#EXTPARAM_BW: cannot read '{params['BW']}'")
        if bw is not None:
            if len(set(bandwidths)) > 1:
                problems.append(f"the stations have different bandwidths; the synthesizer uses one audio "
                                f"bandwidth for all carriers: {bw:g} kHz")
            if 2.5 <= bw <= 16:
                self.m["audioBW"] = bw
                self.gui.lineEdit_audiocutoff_freq.setText(f"{bw:g}")
            else:
                problems.append(f"audio bandwidth {bw:g} kHz outside 2.5 - 16 kHz, not taken over")
        if params.get("OUTPUTFILE"):
            # replaces the recording path of the player as output of the synthesis; relative
            # paths refer to the folder of the m3u file like all entries
            out = entry_path(params["OUTPUTFILE"], "", base)
            if not (out.endswith(("/", "\\")) or os.path.isdir(out)) and not out.lower().endswith(".wav"):
                out += ".wav"
            self.m["m3u_outputfile"] = out
        # RECLENGTH replaces the setting 'Duration'
        if params.get("RECLENGTH"):
            try:
                secs = int(round(parse_seconds(params["RECLENGTH"])))
                self.gui.timeEdit_reclength.setTime(QTime(min(secs // 3600, 23), secs // 60 % 60, secs % 60))
                self.create_duration = self.gui.timeEdit_reclength.time()
            except ValueError:
                problems.append(f"#EXTPARAM_RECLENGTH: cannot read '{params['RECLENGTH']}'")
        if params.get("LOFREQ"):
            try:
                lo = parse_frequency(params["LOFREQ"], 1e3) / 1e3
                self.gui.lineEdit_LO.setText(f"{lo:g}")
                self.m["LO"] = lo
            except ValueError:
                problems.append(f"#EXTPARAM_LOFREQ: cannot read '{params['LOFREQ']}'")
        if params.get("SAMPLERATE"):
            try:
                sr_txt = f"{parse_frequency(params['SAMPLERATE'], 1e3) / 1e3:g}"
                ix = self.gui.comboBox_targetSR.findText(sr_txt)
                if ix >= 0:
                    self.gui.comboBox_targetSR.blockSignals(True)   # validated with the new carriers below
                    self.gui.comboBox_targetSR.setCurrentIndex(ix)
                    self.gui.comboBox_targetSR.blockSignals(False)
                    self.m["sample_rate"] = int(sr_txt)
                    self.m["SR_currindex"] = ix
                else:
                    problems.append(f"sample rate {sr_txt} kHz is not available in the synthesizer")
            except ValueError:
                problems.append(f"#EXTPARAM_SAMPLERATE: cannot read '{params['SAMPLERATE']}'")
        if params.get("SILENCE"):
            try:
                self.gui.spinBox_pauseseconds.setValue(int(round(parse_seconds(params["SILENCE"]))))
            except ValueError:
                problems.append(f"#EXTPARAM_SILENCE: cannot read '{params['SILENCE']}'")
        if params.get("MODDEPTH"):
            try:
                md = float(params["MODDEPTH"].replace(",", "."))
                md = md / 100.0 if md > 1.0 else md
                self.gui.lineEdit_modfactor.setText(f"{md:g}")
                self.m["modfactor"] = md
            except ValueError:
                problems.append(f"#EXTPARAM_MODDEPTH: cannot read '{params['MODDEPTH']}'")
        if problems:
            auxi.standard_infobox(f"{Path(filename[0]).name}: {len(self.readFileList)} carrier(s) read. Remarks:"
                                  "\n\n- " + "\n- ".join(problems[:15]))

        self.m["numcarriers"] = len(self.readFileList)
        self.freq_carriers_update(self,custom_carriers)
        #self.fc_low_update()
        self.gui.radiobutton_CustomCarriers.setChecked(True)
        self.activate_control_elements(True)
        self.gui.pushButton_importProject.clicked.connect(self.import_m3u)

class TableDialog(QDialog):
    """Class for generating a popup TableWidget for entering the custom values"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Table Dialog")
        self.setGeometry(200, 200, 400, 300)

        # Layout for Dialogue
        layout = QVBoxLayout(self)

        # create floating TableWidget
        self.table = QTableWidget()
        self.table.setRowCount(10)
        self.table.setColumnCount(1)
        self.table.setHorizontalHeaderLabels(["frequency (Hz)"])
        self.table.setContextMenuPolicy(3)  # activate user defined context menu
        self.table.customContextMenuRequested.connect(self.show_context_menu)
        layout.addWidget(self.table)

        # add ButtonBox with 'Enter' und 'Cancel'
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)  # close dialogue and return OK
        buttons.rejected.connect(self.reject)  # close dialogue and return Cancel
        layout.addWidget(buttons)

        # fill first row with empty item
        self.table.setItem(0, 0, QTableWidgetItem(""))

        # connect cellChanged signal
        self.table.cellChanged.connect(self.handle_cell_changed)

    def handle_cell_changed(self, row, column):
        # If the changed cell is in the last row, append a new empty row
        if row == self.table.rowCount() - 1:
            self.table.blockSignals(True)  # avoid recursive signal
            self.table.insertRow(self.table.rowCount())
            self.table.setItem(self.table.rowCount() - 1, 0, QTableWidgetItem(""))
            self.table.blockSignals(False)

    def get_table_data(self):
        """
        returns data of the custom carrier frequency table
        :returns : list of strings with custom carrier frequencies, frequencies in kHz
        :rtype : list of str
        """
        data = []
        for row in range(self.table.rowCount()):
            row_data = []
            for col in range(self.table.columnCount()):
                item = self.table.item(row, col)
                row_data.append(item.text() if item else "")  # Leerstring, wenn keine Daten vorhanden
            data.append(row_data[0])
        return data


    def show_context_menu(self, position):
        """show right mouse click context menu for custom carrier frequency table

        :param position: _description_
        :type position: _type_
        """
        # bulid context menu
        context_menu = QMenu(self)

        # add menu options
        add_row_action = context_menu.addAction("Add Row")
        remove_row_action = context_menu.addAction("Remove Row")

        # ask for user request
        action = context_menu.exec_(self.table.viewport().mapToGlobal(position))

        # carry out context action
        if action == add_row_action:
            self.add_row()
        elif action == remove_row_action:
            self.remove_selected_row()

    def add_row(self):
        # add new row to custom carrier table by context menu
        row_count = self.table.rowCount()
        self.table.insertRow(row_count)

        # optional: enter text in table element
        for col in range(self.table.columnCount()):
            #self.table.setItem(row_count, col, QTableWidgetItem(f"Zeile {row_count + 1}, Spalte {col + 1}"))
            self.table.setItem(row_count, col, QTableWidgetItem(""))

    def remove_selected_row(self):
        # remove currently selected row from custom carrier table by context menu
        selected_row = self.table.currentRow()
        if selected_row >= 0:
            self.table.removeRow(selected_row)


