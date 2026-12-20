# Linux build of libdspadlm.so (ADALM2000_universal)
#
#   make                       – portable build (on x86-64: plain x86-64 with SSE2 only), as in the repository
#   make MARCH=-march=native   – fastest build, runs ONLY on CPUs like this one (the setup tool
#                                builds this way on the target computer when g++ is available)
#
# -march=native in the repository build would crash with "Illegal instruction" on CPUs
# without AVX2 (Core i 2nd/3rd gen., Pentium/Celeron, Core 2, ...).

CXX      = g++
MARCH   ?= $(if $(filter x86_64,$(shell uname -m)),-march=x86-64 -mtune=generic,)
CXXFLAGS = -std=c++17 -O3 $(MARCH) -ffast-math -fPIC
LDFLAGS  = -shared -lpthread -lm

all: libdspadlm.so

libdspadlm.so: DspWorkerADALM.cpp DspWorkerADALM.h LiveControl.h
	$(CXX) $(CXXFLAGS) $(LDFLAGS) $< -o $@

clean:
	rm -f libdspadlm.so
