# Makefile – Linux build of the shared DSP libraries used by several dev_drivers
#
#   libdspfl2k.so   (DspWorkerFL2K)  – fl2k_universal Mode A (IQ file ± audio overlay)
#   libdspflmod.so  (DspWorkerFLMod) – fl2k_universal Mode B, stemlab_eff_universal (pull API)
#
# Usage:
#   make           – build both libraries
#   make clean     – remove build artefacts
#   make MARCH=-march=native – fastest build, runs ONLY on CPUs like this one (the setup tool
#                              builds this way on the target computer when g++ is available)
#
# The libraries in the repository are built with the portable default (on x86-64: plain x86-64 with SSE2 only):
# -march=native would put AVX2/FMA instructions into them, and they would crash with
# "Illegal instruction" on CPUs without AVX2 (Core i 2nd/3rd gen., Pentium/Celeron, Core 2, ...).

CXX      := g++
MARCH    ?= $(if $(filter x86_64,$(shell uname -m)),-march=x86-64 -mtune=generic,)
CXXFLAGS := -std=c++17 -O3 $(MARCH) -ffast-math -fPIC
TARGETS  := libdspfl2k.so libdspflmod.so

all: $(TARGETS)

libdspfl2k.so: DspWorkerFL2K.cpp DspWorkerFL2K.h LiveControl.h
	$(CXX) $(CXXFLAGS) -shared -o $@ $< -losmo-fl2k -lpthread -lm

libdspflmod.so: DspWorkerFLMod.cpp DspWorkerFLMod.h LiveControl.h
	$(CXX) $(CXXFLAGS) -shared -o $@ $< -losmo-fl2k -lpthread -lm

clean:
	rm -f $(TARGETS)

.PHONY: all clean
