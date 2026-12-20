/*
 * DspWorkerFL2K.cpp  –  fl2k_fast_plus variant
 *
 * liquidDSP-free replacement for fl2k_plus.  Designed for high channel
 * counts where the polyphase resamplers in liquidDSP become the bottleneck.
 *
 * Key algorithm changes vs. fl2k_plus:
 *
 *  1. IQ upsampling (WAV → targetRate):
 *       Kaiser-windowed polyphase sinc FIR (16 taps per arm, beta=7,
 *       ~70 dB alias suppression).  Coefficient table is computed once
 *       per WAV file from the upsampling ratio n_interp = round(targetRate
 *       / sampleRate).  Replaces the earlier cosine-interp + 7-tap FIR.
 *       Replaces liquidDSP msresamp_crcf.
 *
 *  2. Audio resampling (audio_rate → sampleRate):
 *       Zero-order hold (ZOH / sample-repetition):  each audio sample from
 *       the raw_fifo is held for round(sampleRate/audio_rate) IQ samples.
 *       Introduces images at multiples of audio_rate, but these are far
 *       outside the AM demodulator's passband (typically < 5 kHz).
 *       Replaces liquidDSP msresamp_rrrf.
 *       Idea from AMWaveSynth / am_modulator_multiple_channels.c.
 *
 *  3. All NCOs: 32-bit phase accumulator + 12-bit sin/cos LUT (4096 entries,
 *       int16_t ±32767 values).  Replaces liquidDSP nco_crcf.
 *
 *  No liquidDSP dependency.  Build with:
 *    g++ -std=c++17 -O3 -march=native -ffast-math -fPIC -shared \
 *        DspWorkerFL2K.cpp -o libdspfl2k.so -losmo-fl2k -lpthread -lm
 */

#ifndef _USE_MATH_DEFINES
#  define _USE_MATH_DEFINES  // MinGW hides M_PI etc. under -std=c++17 without this
#endif

#include "DspWorkerFL2K.h"
#include "LiveControl.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cctype>
#include <cmath>
#include <fstream>
#include <vector>
#include <string>
#include <atomic>
#include <mutex>
#include <condition_variable>
#include <thread>
#include <chrono>
#include <algorithm>

/* Platform-specific socket support */
#ifdef _WIN32
#  include <winsock2.h>
#  include <ws2tcpip.h>
#  pragma comment(lib, "ws2_32.lib")
#  ifndef _SSIZE_T_DEFINED
     typedef SSIZE_T ssize_t;
#    define _SSIZE_T_DEFINED
#  endif
#  define MSG_DONTWAIT 0
#  define SOCKOPT_VAL(p) ((const char*)(p))
static inline int  _sock_close(int fd)           { return closesocket((SOCKET)fd); }
static inline void _sock_set_nonblocking(int fd) { u_long m=1; ioctlsocket((SOCKET)fd,FIONBIO,&m); }
#else
#  include <sys/socket.h>
#  include <netinet/in.h>
#  include <arpa/inet.h>
#  include <unistd.h>
#  include <fcntl.h>
#  include <errno.h>
#  define SOCKOPT_VAL(p) (p)
static inline int  _sock_close(int fd)           { return ::close(fd); }
static inline void _sock_set_nonblocking(int fd) { int f=fcntl(fd,F_GETFL,0); fcntl(fd,F_SETFL,f|O_NONBLOCK); }
#endif

#include <osmo-fl2k.h>

/* ================================================================== */
/* LUT NCO  –  12-bit, 4096 entries, float ±1.0                       */
/* ================================================================== */

static constexpr int LUT_BITS      = 12;
static constexpr int LUT_SIZE      = 1 << LUT_BITS;   /* 4096 */
static constexpr int LUT_FRAC_BITS = 8;               /* sub-entry interpolation bits */
static float   g_lut_sin[LUT_SIZE];
static float   g_lut_cos[LUT_SIZE];
static bool    g_lut_ready = false;

static void init_lut()
{
    if (g_lut_ready) return;
    for (int i = 0; i < LUT_SIZE; ++i) {
        double a     = 2.0 * M_PI * i / LUT_SIZE;
        g_lut_sin[i] = (float)std::sin(a);
        g_lut_cos[i] = (float)std::cos(a);
    }
    g_lut_ready = true;
}

/* Simple LUT access (audio NCOs – carrier error ≤ sampleRate/LUT_SIZE ≈ 305 Hz) */
static inline float lut_sin(uint32_t phase) { return g_lut_sin[phase >> (32 - LUT_BITS)]; }
static inline float lut_cos(uint32_t phase) { return g_lut_cos[phase >> (32 - LUT_BITS)]; }

/* Interpolated LUT (main VCO only).
 * A plain 12-bit LUT truncates 20 phase bits, causing a systematic frequency
 * error of targetRate/LUT_SIZE ≈ 2441 Hz — observed as the ~2 kHz Pfeifton.
 * 8 extra interpolation bits reduce the effective error to < 0.01 Hz. */
static inline void lut_sincos_lerp(uint32_t phase,
                                   float* __restrict__ s_out,
                                   float* __restrict__ c_out)
{
    uint32_t idx  = phase >> (32 - LUT_BITS);
    float    frac = (float)((phase >> (32 - LUT_BITS - LUT_FRAC_BITS))
                            & ((1u << LUT_FRAC_BITS) - 1))
                   * (1.f / (float)(1u << LUT_FRAC_BITS));
    uint32_t idx1 = (idx + 1) & (LUT_SIZE - 1);
    *s_out = g_lut_sin[idx] + (g_lut_sin[idx1] - g_lut_sin[idx]) * frac;
    *c_out = g_lut_cos[idx] + (g_lut_cos[idx1] - g_lut_cos[idx]) * frac;
}

/* Frequency (Hz) → uint32_t phase increment at sample_rate */
static inline uint32_t freq_to_pinc(double freq_hz, double sample_rate)
{
    /* negative frequencies (carrier below the band centre) must wrap modulo 2^32.
     * A direct double -> uint32_t cast of a negative value is undefined behaviour:
     * x86 wraps by chance, ARM64 (Raspberry Pi) saturates to 0, which put all
     * carriers below the centre onto the centre. Via int64_t the conversion is
     * defined and gives the same result as before on x86. */
    return (uint32_t)(int64_t)(freq_hz / sample_rate * 4294967296.0);
}

/* Soft AM output limiter — see DspWorkerFLMod.cpp for description. */
static inline float soft_limit_127(float x)
{
    constexpr float knee = 85.f, ceil_ = 127.f, span = ceil_ - knee;
    if (x >=  ceil_) return  ceil_;
    if (x <= -ceil_) return -ceil_;
    if (x > -knee && x < knee) return x;
    const float s = (x >= 0.f) ? 1.f : -1.f;
    const float t = (s * x - knee) / span;
    return s * (knee + span * t * (1.f + t * (1.f - t)));
}

/* ================================================================== */
/* IQf  –  lightweight float complex (no liquidDSP dependency)         */
/* ================================================================== */
struct IQf { float re, im; };

/* ================================================================== */
/* WAV / RIFF binary structures                                        */
/* ================================================================== */
#pragma pack(push, 1)
struct ChunkHeader  { char id[4]; uint32_t size; };
struct RiffHeader   { char chunkId[4]; uint32_t chunkSize; char format[4]; };
struct FmtStruct    {
    uint16_t audioFormat; uint16_t numChannels;
    uint32_t sampleRate;  uint32_t byteRate;
    uint16_t blockAlign;  uint16_t bitsPerSample;
};
struct AuxiContent  { uint8_t padding[68]; char filename[96]; };
#pragma pack(pop)


/* ================================================================== */
/* Exact chunk walking – same rules as sources/core/wavchunks.py       */
/* The samples must start exactly at the first byte of the data chunk: */
/* a shifted start swaps I/Q (16 bit) or mixes samples (24 bit).       */
/* ================================================================== */
static bool wav_valid_tag(const char* t)
{
    for (int i = 0; i < 4; ++i)
        if ((unsigned char)t[i] < 0x20 || (unsigned char)t[i] > 0x7E) return false;
    return true;
}

static bool wav_tag_at(std::ifstream& f, std::streamoff pos, std::streamoff fileSize)
{
    if (pos < 0 || pos + 8 > fileSize) return false;
    char t[4];
    const std::streamoff keep = f.tellg();
    f.seekg(pos);
    f.read(t, 4);
    const bool ok = static_cast<bool>(f) && wav_valid_tag(t);
    f.clear();
    f.seekg(keep);
    return ok;
}

/* Position of the chunk following the chunk at 'start'. A size field which does
 * not lead to a valid chunk is replaced by the known content length of the chunk
 * (e.g. 'auxi' written with sdr_nChunkSize 172 but containing 164 bytes).
 * Returns -1 if the layout cannot be resolved. */
static std::streamoff wav_next_chunk(std::ifstream& f, std::streamoff start,
                                     const ChunkHeader& ch, std::streamoff fileSize)
{
    const std::streamoff nxt = start + 8 + (std::streamoff)ch.size + (ch.size & 1);
    if (wav_tag_at(f, nxt, fileSize)) return nxt;
    static const struct { char tag[5]; int sizes[3]; } KNOWN[] = {
        {"fmt ", {16, 18, 40}}, {"auxi", {164, 0, 0}}, {"rcvr", {34, 0, 0}} };
    for (const auto& k : KNOWN) {
        if (std::memcmp(ch.id, k.tag, 4) != 0) continue;
        for (int s : k.sizes) {
            if (s <= 0) break;
            const std::streamoff cand = start + 8 + s;
            if (wav_tag_at(f, cand, fileSize)) {
                printf("[wav] chunk '%.4s' at %lld: size field %u, actual content %d bytes\n",
                       ch.id, (long long)start, ch.size, s);
                return cand;
            }
        }
    }
    return -1;
}

/* Raw IQ files of the old COHIRADIA RFCorder (.dat/.raw): no RIFF header, the
 * first 216 bytes are reserved for one (same rule as sources/core/wavchunks.py,
 * STANDARD_DATA_OFFSET). Their format is set by dsp_fl2k_set_raw_format. */
static constexpr std::streamoff RAW_DATA_OFFSET = 216;

static bool is_raw_name(const std::string& path)
{
    const size_t dot = path.find_last_of('.');
    if (dot == std::string::npos) return false;
    std::string ext = path.substr(dot);
    for (auto& c : ext) c = (char)std::tolower((unsigned char)c);
    return ext == ".dat" || ext == ".raw";
}

/* ================================================================== */
/* Constants                                                           */
/* ================================================================== */
static constexpr size_t RING_BUFS = 16;
static constexpr size_t RING_SIZE = (size_t)FL2K_BUF_LEN * RING_BUFS;
static constexpr size_t DSP_BLOCK = 8192;
static constexpr size_t MON_SIZE  = 8192;
static constexpr float  SCALE_MON = 1048576.0f;

/* ================================================================== */
/* AudioFifo – lock-free single-producer/single-consumer ring          */
/* ================================================================== */
struct AudioFifo {
    size_t             cap;
    std::vector<float> buf;
    size_t             head = 0, cnt = 0;

    explicit AudioFifo(size_t n = 65536) : cap(n), buf(n, 0.f) {}

    void push(const float* src, size_t n) {
        if (n == 0) return;
        size_t space = cap - cnt;
        if (n > space) n = space;
        if (n == 0) return;
        size_t tail  = (head + cnt) % cap;
        size_t first = std::min(n, cap - tail);
        std::copy(src, src + first, buf.data() + tail);
        if (first < n) std::copy(src + first, src + n, buf.data());
        cnt += n;
    }

    size_t pop(float* dst, size_t n) {
        size_t got   = std::min(n, cnt);
        size_t first = std::min(got, cap - head);
        std::copy(buf.data() + head, buf.data() + head + first, dst);
        if (first < got) std::copy(buf.data(), buf.data() + (got - first), dst + first);
        head = (head + got) % cap;
        cnt -= got;
        if (got < n) std::fill(dst + got, dst + n, 0.f);
        return got;
    }

    size_t available() const { return cnt; }
    void   clear()           { head = cnt = 0; }
};

/* ================================================================== */
/* DspWorkerFL2K – internal state                                      */
/* ================================================================== */
struct DspWorkerFL2K {

    /* --- main IQ config ------------------------------------------- */
    float              targetRate  = 10'000'000.f;
    float              shiftFreq   = 0.f;
    std::atomic<float> gainValue   {0.65f};
    bool               useAGC      = true;
    std::atomic<bool>  useDither   {false};
    std::vector<std::string> filenames;
    /* format of raw .dat/.raw files without RIFF header, see dsp_fl2k_set_raw_format */
    uint32_t rawSampleRate = 0;
    uint16_t rawAudioFormat = 1;
    uint16_t rawBitsPerSample = 16;

    /* --- callbacks ------------------------------------------------- */
    dsp_monitor_cb_t  mon_cb  = nullptr; void* mon_ud  = nullptr;
    dsp_progress_cb_t prog_cb = nullptr; void* prog_ud = nullptr;
    dsp_finished_cb_t fin_cb  = nullptr; void* fin_ud  = nullptr;
    dsp_error_cb_t    err_cb  = nullptr; void* err_ud  = nullptr;
    dsp_nextfile_cb_t nxt_cb  = nullptr; void* nxt_ud  = nullptr;

    /* --- ring buffer (DSP writes, FL2K callback reads) ------------ */
    std::vector<int8_t>     ring       = std::vector<int8_t>(RING_SIZE, 0);
    size_t                  ring_head  = 0, ring_tail = 0, ring_count = 0;
    std::mutex              ring_mtx;
    std::condition_variable ring_not_empty, ring_not_full;
    std::vector<int8_t>     fl2k_buf   = std::vector<int8_t>(FL2K_BUF_LEN, 0);

    /* --- seek request --------------------------------------------- */
    struct SeekReq { bool pending = false; int64_t pos = 0; int whence = 0; };
    std::mutex seek_mtx; SeekReq seek_req;

    /* --- control -------------------------------------------------- */
    std::atomic<bool> running {false};
    std::atomic<bool> paused  {false};

    /* --- device --------------------------------------------------- */
    fl2k_dev_t*       dev      = nullptr;
    std::mutex        dev_mtx;
    std::atomic<bool> dev_open {false};

    /* --- threads -------------------------------------------------- */
    std::thread dsp_thr, fl2k_thr;

    /* =================================================================
     * Audio overlay channels
     * ================================================================*/
    struct AudioChanCfg {
        float freq_hz        = 0.f;
        float bw_hz          = 4500.f;
        float mod_idx        = 0.9f;
        char  name[64]       = {};
        int   udp_port       = -1;
        float schroeder_phase = 0.f;
    };

    struct AudioChanRT {
        bool     active        = false;
        int      udp_fd        = -1;
        float    mod_idx       = 0.9f;

        /* ZOH audio position tracking */
        float    current_aud   = 0.f;  /* currently held sample (ZOH)       */
        double   aud_phase     = 0.0;  /* fractional position [0,1)          */
        double   aud_phase_inc = 0.0;  /* audio_rate / sampleRate            */

        /* Integer LUT NCO for the AM carrier */
        uint32_t nco_phase     = 0;    /* 32-bit phase accumulator           */
        uint32_t nco_phase_inc = 0;    /* phase step per IQ sample at SR     */

        /* Scratch buffers */
        std::vector<uint8_t> udp_recv_buf;

        /* 1 M-sample raw_fifo: same deep buffer as fl2k_plus for UDP data  */
        AudioFifo raw_fifo{1'048'576};
    };

    std::vector<AudioChanCfg> audio_cfgs;
    std::vector<AudioChanRT>  audio_rt;
    LiveGainControl           live_gain;      /* UDP field strength control (LiveControl.h) */
    LiveSferics               live_sferics;   /* UDP lightning / sferics (LiveControl.h) */
    LiveNoise                 live_noise;     /* UDP band noise floor (LiveControl.h) */
    float                     audio_rate    = 25000.f;
    std::atomic<float>        audio_mix_lvl {1.0f};
    float                     audio_gain_cur = 0.f;   /* carrier gain at end of last block */

    /* --- helpers -------------------------------------------------- */
    void write_ring(const int8_t* data, size_t n);
    void drain_ring(int8_t* buf, size_t n);
    void run_dsp();
    void run_fl2k();
    std::string process_file(const std::string& path);
    void close_audio_sockets();
    void setup_audio_for_file(uint32_t sr);
    void teardown_audio_for_file();
    void mix_audio_block_fast(IQf* x, size_t n_iq, IQf* xref = nullptr);

    static void fl2k_callback(fl2k_data_info_t* info);
};

/* ================================================================== */
/* Ring buffer                                                         */
/* ================================================================== */

void DspWorkerFL2K::write_ring(const int8_t* data, size_t n)
{
    size_t written = 0;
    while (written < n && running.load(std::memory_order_acquire)) {
        std::unique_lock<std::mutex> lk(ring_mtx);
        ring_not_full.wait(lk, [&] {
            return (RING_SIZE - ring_count) >= (n - written)
                   || !running.load(std::memory_order_relaxed);
        });
        if (!running.load(std::memory_order_relaxed)) break;
        size_t chunk = std::min(n - written, RING_SIZE - ring_count);
        size_t first = std::min(chunk, RING_SIZE - ring_head);
        memcpy(ring.data() + ring_head, data + written, first);
        if (first < chunk) memcpy(ring.data(), data + written + first, chunk - first);
        ring_head   = (ring_head + chunk) % RING_SIZE;
        ring_count += chunk;
        written    += chunk;
        ring_not_empty.notify_one();
    }
}

void DspWorkerFL2K::drain_ring(int8_t* buf, size_t n)
{
    static uint64_t cb_cnt       = 0;
    static uint64_t underrun_cnt = 0;
    ++cb_cnt;

    std::lock_guard<std::mutex> lk(ring_mtx);
    if (ring_count < n) {
        ++underrun_cnt;
        size_t have = ring_count;
        fprintf(stderr,
                "[fl2k_fast_plus] RING UNDERRUN #%llu (cb=%llu): ring=%zu < need=%zu\n",
                (unsigned long long)underrun_cnt, (unsigned long long)cb_cnt, have, n);
        if (have > 0) {
            size_t first = std::min(have, RING_SIZE - ring_tail);
            memcpy(buf, ring.data() + ring_tail, first);
            if (first < have) memcpy(buf + first, ring.data(), have - first);
            memset(buf + have, 0, n - have);
            ring_tail  = (ring_tail + have) % RING_SIZE;
            ring_count = 0;
            ring_not_full.notify_one();
        } else {
            memset(buf, 0, n);
        }
        return;
    }
    size_t first = std::min(n, RING_SIZE - ring_tail);
    memcpy(buf, ring.data() + ring_tail, first);
    if (first < n) memcpy(buf + first, ring.data(), n - first);
    ring_tail   = (ring_tail + n) % RING_SIZE;
    ring_count -= n;
    ring_not_full.notify_one();
}

/* ================================================================== */
/* FL2K callback                                                       */
/* ================================================================== */

void DspWorkerFL2K::fl2k_callback(fl2k_data_info_t* info)
{
    auto* self = static_cast<DspWorkerFL2K*>(info->ctx);
    if (!self) return;
    if (info->device_error) {
        self->running.store(false, std::memory_order_release);
        if (self->err_cb) self->err_cb("fl2k device error", self->err_ud);
        return;
    }
    info->sampletype_signed = 1;
    uint32_t n = info->len;
    self->drain_ring(self->fl2k_buf.data(), n);
    if (info->using_zerocopy) {
        if (info->r_buf) memcpy(info->r_buf, self->fl2k_buf.data(), n);
    } else {
        info->r_buf = reinterpret_cast<char*>(self->fl2k_buf.data());
    }
}

/* ================================================================== */
/* FL2K thread                                                         */
/* ================================================================== */

void DspWorkerFL2K::run_fl2k()
{
    {
        std::lock_guard<std::mutex> lk(dev_mtx);
        int r = fl2k_open(&dev, 0);
        if (r != FL2K_SUCCESS) {
            char msg[128];
            snprintf(msg, sizeof(msg), "fl2k_open failed (code %d). Check USB connection.", r);
            if (err_cb) err_cb(msg, err_ud);
            running.store(false, std::memory_order_release);
            ring_not_full.notify_all();
            if (fin_cb) fin_cb(fin_ud);
            return;
        }
        fl2k_set_sample_rate(dev, static_cast<uint32_t>(targetRate));
        dev_open.store(true, std::memory_order_release);
    }

    if (!running.load(std::memory_order_acquire)) {
        fl2k_close(dev);
        { std::lock_guard<std::mutex> lk(dev_mtx); dev = nullptr; }
        return;
    }

    /* Wait for DSP pre-fill (~524 ms) before handing off to hardware */
    {
        std::unique_lock<std::mutex> lk(ring_mtx);
        ring_not_empty.wait_for(lk, std::chrono::seconds(5), [this] {
            return ring_count >= 4 * FL2K_BUF_LEN || !running.load();
        });
        fprintf(stderr, "[fl2k_fast_plus] ring pre-fill: %zu bytes ready\n", ring_count);
    }

    fl2k_start_tx(dev, fl2k_callback, this, 0);

    while (running.load(std::memory_order_acquire))
        std::this_thread::sleep_for(std::chrono::milliseconds(10));

    fl2k_stop_tx(dev);
    fl2k_close(dev);
    /* Grace period: fl2k_close() returns once osmo-fl2k's own worker threads
     * report FL2K_INACTIVE, but a trailing WinUSB/libusb completion routine
     * can still be unwinding on Windows for a brief moment afterwards.
     * dsp_fl2k_destroy() deletes `this` as soon as this thread is joined,
     * so give any straggler time to finish before that happens. */
    std::this_thread::sleep_for(std::chrono::milliseconds(250));
    { std::lock_guard<std::mutex> lk(dev_mtx); dev = nullptr; dev_open.store(false); }
}

/* ================================================================== */
/* Audio overlay helpers                                               */
/* ================================================================== */

void DspWorkerFL2K::close_audio_sockets()
{
    live_gain.stop();
    live_sferics.stop();
    live_noise.stop();
    for (auto& rt : audio_rt) {
        if (rt.udp_fd >= 0) { _sock_close(rt.udp_fd); rt.udp_fd = -1; }
    }
    audio_rt.clear();
}

void DspWorkerFL2K::setup_audio_for_file(uint32_t sr)
{
    live_sferics.set_rate((double)sr);      /* envelope of the sferics runs at the mixer rate */
    live_noise.set_rate_lo((double)sr, (double)shiftFreq);   /* noise level / tilt refer to rate and LO */
    if (audio_rt.empty()) return;
    float ba = audio_mix_lvl.load() / sqrtf((float)audio_rt.size());
    audio_gain_cur = ba;

    for (size_t i = 0; i < audio_rt.size(); ++i) {
        AudioChanRT&  rt  = audio_rt[i];
        AudioChanCfg& cfg = audio_cfgs[i];

        rt.mod_idx  = cfg.mod_idx;
        rt.active   = (rt.udp_fd >= 0);
        if (!rt.active) continue;

        /* ZOH: audio_rate → sampleRate */
        rt.aud_phase     = 0.0;
        rt.aud_phase_inc = (double)audio_rate / sr;
        rt.current_aud   = 0.f;

        /* LUT NCO at delta_f = carrier - centerFreq, running at sampleRate */
        double delta_f = (double)cfg.freq_hz - shiftFreq;
        {
            double sp = fmod((double)cfg.schroeder_phase, 2.0 * M_PI);
            if (sp < 0.0) sp += 2.0 * M_PI;
            rt.nco_phase = (uint32_t)(sp / (2.0 * M_PI) * 4294967296.0);
        }
        rt.nco_phase_inc = freq_to_pinc(delta_f, sr);

        /* Allocate UDP receive scratch */
        rt.udp_recv_buf.assign(16384, 0);
        rt.raw_fifo.clear();

        float nyq = sr * 0.5f;
        if (std::fabs(delta_f) > nyq)
            printf("[fl2k_fast_plus] WARNING ch[%zu] '%s': "
                   "delta_f=%.0f Hz exceeds Nyquist ±%.0f Hz – will alias.\n",
                   i, cfg.name, delta_f, nyq);

        printf("[fl2k_fast_plus] ch[%zu] '%s': carrier=%.1f Hz  delta_f=%.1f Hz  "
               "udp_port=%d  gain=%.4f  aud_phase_inc=%.6f\n",
               i, cfg.name, cfg.freq_hz, delta_f, cfg.udp_port, ba, rt.aud_phase_inc);
    }
}

void DspWorkerFL2K::teardown_audio_for_file()
{
    for (auto& rt : audio_rt) rt.active = false;
}

/*
 * mix_audio_block_fast – ZOH + LUT NCO audio mixing at sampleRate.
 *
 * For each active channel:
 *   1. Drain available UDP datagrams into raw_fifo (u8 PCM → float).
 *   2. Advance ZOH audio position by aud_phase_inc per IQ sample;
 *      pop one new audio sample from raw_fifo whenever phase ≥ 1.
 *   3. DSB-LC AM with float LUT NCO:
 *        x[k] += gain * (1 + mod_idx * audio) * exp(j * nco_phase)
 *
 * Signal-theoretically, ZOH introduces a sinc roll-off and images at
 * multiples of audio_rate.  For typical audio_rate=25 kHz these images
 * are at ±25 kHz from the AM carrier – well outside any demodulator's
 * passband and acceptable for the AM-broadcast use case.
 */
/* Field strength control: every station is multiplied by its gain set over UDP (LiveControl.h),
 * ramped linearly over the block.  xref (optional) receives the same overlay signal WITHOUT
 * this factor; the AGC of the caller measures its level on it (absolute levels). */
void DspWorkerFL2K::mix_audio_block_fast(IQf* x, size_t n_iq, IQf* xref)
{
    static uint64_t call_cnt = 0;
    ++call_cnt;

    /* The mix level may change at runtime: ramp the carrier gain over the block */
    const float gain_target = audio_mix_lvl.load(std::memory_order_relaxed)
                              / sqrtf((float)audio_rt.size());
    const float gain_step   = (gain_target - audio_gain_cur) / (float)n_iq;

    for (size_t chi = 0; chi < audio_rt.size(); ++chi) {
        AudioChanRT& rt = audio_rt[chi];
        if (!rt.active) continue;

        float ext = 1.f, ext_step = 0.f;
        live_gain.block_ramp(chi, n_iq, ext, ext_step);

        /* 1. Drain UDP socket into raw_fifo */
        if (rt.raw_fifo.available() < rt.raw_fifo.cap) {
            ssize_t nr;
            while ((nr = recv(rt.udp_fd, reinterpret_cast<char*>(rt.udp_recv_buf.data()),
                              rt.udp_recv_buf.size(), MSG_DONTWAIT)) > 0)
            {
                /* u8 PCM (silence=128) → float [-1..1] */
                for (ssize_t k = 0; k < nr; ++k) {
                    float s = (static_cast<float>(rt.udp_recv_buf[k]) - 128.f) / 128.f;
                    rt.raw_fifo.push(&s, 1);
                }
                if (rt.raw_fifo.available() >= rt.raw_fifo.cap) break;
            }
        }

        /* 2+3. ZOH advance + LUT NCO + AM mix */
        float g = audio_gain_cur;
        for (size_t k = 0; k < n_iq; ++k) {

            /* ZOH: advance audio position, pop when phase crosses 1 */
            rt.aud_phase += rt.aud_phase_inc;
            if (rt.aud_phase >= 1.0) {
                rt.aud_phase -= 1.0;
                rt.raw_fifo.pop(&rt.current_aud, 1);
            }

            /* LUT NCO — float ±1.0, no inv32767 needed */
            float cf = lut_cos(rt.nco_phase);
            float sf = lut_sin(rt.nco_phase);
            rt.nco_phase += rt.nco_phase_inc;

            /* DSB-LC AM: (1 + m * audio) * carrier */
            float am = g * (1.f + rt.mod_idx * rt.current_aud);
            x[k].re += am * ext * cf;
            x[k].im += am * ext * sf;
            if (xref) { xref[k].re += am * cf; xref[k].im += am * sf; }
            ext += ext_step;
            g += gain_step;
        }
    }
    audio_gain_cur = gain_target;

    /* Periodic diagnostics */
    if (call_cnt % 500 == 0) {
        fprintf(stderr, "[fl2k_fast_plus] diag call=%llu  channels:",
                (unsigned long long)call_cnt);
        for (size_t i = 0; i < audio_rt.size(); ++i) {
            auto& r = audio_rt[i];
            if (!r.active) { fprintf(stderr, " ch[%zu]=off", i); continue; }
            fprintf(stderr, " ch[%zu] raw=%zu", i, r.raw_fifo.available());
        }
        fprintf(stderr, "\n");
    }
}

/* ================================================================== */
/* DSP: process a single WAV file                                      */
/* ================================================================== */

/* ================================================================== */
/* Polyphase sinc FIR for IQ upsampling                               */
/*                                                                    */
/* POLY_TAPS_MAX = 32: ring-buffer size (power of 2 for fast modulo). */
/* The ring buffer is doubled (2*POLY_TAPS_MAX) so that the newest    */
/* taps samples are always contiguous → vectorisable dot product.     */
/* Actual taps used per arm is runtime-selectable for adaptive        */
/* CPU-load quality switching.                                         */
/*                                                                    */
/* Cutoff at fs_in/2.  Image rejection for a band filling ±0.45 fs_in: */
/* GOOD mode: taps=32, beta=7  →  -76 dB beyond 0.6 fs_in, 0.2 dB droop */
/* FAST mode: taps=16, beta=6  →  -38 dB beyond 0.6 fs_in, 1.5 dB droop */
/* ================================================================== */
static constexpr int POLY_TAPS_MAX = 32;   /* ring-buffer size — MUST be power of 2 */
static constexpr int POLY_TAPS_GOOD = 32;
static constexpr int POLY_TAPS_FAST = 16;

static double bessel_i0(double x)
{
    double sum = 1.0, term = 1.0;
    for (int k = 1; k <= 30; ++k) {
        term *= (0.25 * x * x) / ((double)k * k);
        sum  += term;
        if (term < 1e-12 * sum) break;
    }
    return sum;
}

/* Build polyphase coefficient table for upsampling by integer ratio L.
 * taps:  number of taps per polyphase arm (≤ POLY_TAPS_MAX)
 * beta:  Kaiser window shape parameter (7 → 70 dB, 3 → 30 dB)
 * Returns poly[L][taps]: poly[phase p][j] = h[p + (taps-1-j)*L],
 * i.e. taps in time order oldest→newest to match the contiguous
 * ring-buffer window. */
static std::vector<std::vector<float>>
build_poly_coeffs(int L, int taps, double beta)
{
    const int    total  = L * taps;
    const int    center = total / 2;
    const double i0b    = bessel_i0(beta);
    /* Cutoff at the input Nyquist frequency (normalised to the output
     * rate).  Was 0.9/L = 0.9·fs_in, which passed the first image band
     * unattenuated: the interpolated output then peaked ~5 dB above the
     * baseband peak the clip guard measures → hard int8 clipping. */
    const double cut    = 0.5 / L;

    std::vector<float> h(total, 0.f);
    for (int i = 0; i < total; ++i) {
        double n    = i - center;
        double sinc = (n == 0.0) ? (2.0 * cut)
                                 : (std::sin(2.0 * M_PI * cut * n) / (M_PI * n));
        double t    = 2.0 * i / (total - 1) - 1.0;
        double w    = bessel_i0(beta * std::sqrt(std::max(0.0, 1.0 - t * t))) / i0b;
        h[i] = (float)(sinc * w);
    }
    double norm = 0.0;
    for (auto v : h) norm += (double)v;
    float scale = (norm > 0.0) ? (float)(L / norm) : 1.f;
    for (auto& v : h) v *= scale;

    std::vector<std::vector<float>> poly(L, std::vector<float>(taps, 0.f));
    for (int p = 0; p < L; ++p)
        for (int t = 0; t < taps; ++t)
            if (p + t * L < total)
                poly[p][taps - 1 - t] = h[p + t * L];
    return poly;
}

std::string DspWorkerFL2K::process_file(const std::string& path)
{
    std::ifstream f(path, std::ios::binary);
    if (!f) {
        if (err_cb) err_cb(("Cannot open: " + path).c_str(), err_ud);
        return "";
    }
    if (nxt_cb) nxt_cb(path.c_str(), nxt_ud);

    f.seekg(0, std::ios::end);
    const std::streamoff fileSize = f.tellg();
    f.seekg(0, std::ios::beg);
    RiffHeader riff;
    f.read(reinterpret_cast<char*>(&riff), sizeof(riff));
    const bool isRiff = static_cast<bool>(f)
                        && std::memcmp(riff.chunkId, "RIFF", 4) == 0
                        && std::memcmp(riff.format, "WAVE", 4) == 0;
    const bool isRaw  = !isRiff && is_raw_name(path) && fileSize > RAW_DATA_OFFSET;
    if (!isRiff && !isRaw) {
        if (err_cb) err_cb(("No RIFF/WAVE file: " + path).c_str(), err_ud);
        return "";
    }
    if (isRaw && rawSampleRate == 0) {
        if (err_cb) err_cb(("Raw IQ file without format information: " + path).c_str(), err_ud);
        return "";
    }
    f.clear();
    f.seekg(isRaw ? RAW_DATA_OFFSET : (std::streamoff)sizeof(riff), std::ios::beg);
    bool dataFound = false;

    uint32_t sampleRate    = 0;
    uint16_t audioFormat   = 1;
    uint16_t bitsPerSample = 16;
    uint16_t numChannels   = 2;
    std::string nextFile;
    ChunkHeader chunk;

    /* raw file: the samples start at RAW_DATA_OFFSET, the stream is already there;
     * the loop below starts with a synthetic 'data' chunk instead of reading one */
    bool rawPending = isRaw;
    if (isRaw) {
        sampleRate    = rawSampleRate;
        audioFormat   = rawAudioFormat;
        bitsPerSample = rawBitsPerSample;
        numChannels   = 2;
        std::memcpy(chunk.id, "data", 4);
        chunk.size = (uint32_t)std::min<std::streamoff>(fileSize - RAW_DATA_OFFSET, 0xFFFFFFFFLL);
    }

    printf("[fl2k_fast_plus] Processing: %s\n", path.c_str());
    printf("[fl2k_fast_plus] shiftFreq: %.0f Hz\n", shiftFreq);

    while ((rawPending || f.read(reinterpret_cast<char*>(&chunk), sizeof(chunk)))
           && running.load(std::memory_order_acquire))
    {
        rawPending = false;
        const std::streamoff chunkStart = (std::streamoff)f.tellg() - (std::streamoff)sizeof(chunk);
        if (!wav_valid_tag(chunk.id)) break;
        std::string tag(chunk.id, 4);

        if (tag == "fmt ") {
            FmtStruct fmt;
            f.read(reinterpret_cast<char*>(&fmt), sizeof(fmt));
            sampleRate    = fmt.sampleRate;
            audioFormat   = fmt.audioFormat;
            bitsPerSample = fmt.bitsPerSample;
            numChannels   = fmt.numChannels;
        }
        else if (tag == "auxi") {
            AuxiContent aux;
            f.read(reinterpret_cast<char*>(&aux), sizeof(aux));
            std::string raw(aux.filename, 96);
            static const std::string JUNK(" \t\n\r\0\x01", 6);
            size_t last = raw.find_last_not_of(JUNK);
            if (last != std::string::npos) nextFile = raw.substr(0, last + 1);
        }
        else if (tag == "data") {
            dataFound = true;      /* the stream is now exactly at the first sample byte */

            if (sampleRate == 0 || numChannels < 2) {
                if (err_cb) err_cb("Invalid WAV header", err_ud);
                break;
            }

            /* ----------------------------------------------------------
             * Polyphase sinc FIR — two quality levels for adaptive switching.
             *
             * GOOD (default): 32 taps/arm, Kaiser β=7  → ~76 dB image reject.
             * FAST (fallback): 16 taps/arm, Kaiser β=6  → ~38 dB, ~2× faster.
             *
             * Quality switches at DSP-block boundaries based on measured
             * ratio of block processing time to real-time budget.
             * --------------------------------------------------------*/
            double upRatio  = (double)targetRate / sampleRate;
            int    n_interp = (int)std::round(upRatio);
            if (n_interp < 1) n_interp = 1;

            auto poly_good = build_poly_coeffs(n_interp, POLY_TAPS_GOOD, 7.0);
            auto poly_fast = build_poly_coeffs(n_interp, POLY_TAPS_FAST, 6.0);
            printf("[fl2k_fast_plus] polyphase FIR: L=%d  GOOD=%dt/β7  FAST=%dt/β6\n",
                   n_interp, POLY_TAPS_GOOD, POLY_TAPS_FAST);

            /* Adaptive quality state */
            const decltype(poly_good)* active_poly      = &poly_good;
            int                        active_poly_taps  = POLY_TAPS_GOOD;
            float                      dsp_load_smooth   = 0.0f;
            /* One block = DSP_BLOCK input samples at sampleRate (was divided
             * by targetRate → load overestimated by n_interp → always FAST). */
            const double               block_real_time   = (double)DSP_BLOCK / (double)sampleRate;

            /* Main LUT NCO: shift IQ baseband to shiftFreq at targetRate */
            uint32_t vco_phase     = 0;
            uint32_t vco_phase_inc = freq_to_pinc(shiftFreq, targetRate);

            /* Audio overlay setup */
            setup_audio_for_file(sampleRate);

            /* AGC / gain state
             * IQ signal path is float ±1.0 throughout (polyphase FIR output ≈ ±1.0).
             * current_gain_fast = gainValue × GAIN_SCALE maps float ±1.0 → int8 ±bitScale
             * for gainValue = 1.0 (full scale). */
            const float bitScale    = 127.0f;
            const float GAIN_SCALE  = 256.0f * bitScale;   /* = 32512 */
            /* Safe initial gain: target 65% of int8 full-scale for typical IQ.
             * Converges to the right level within ~20 blocks instead of starting
             * at a potentially huge gainValue * GAIN_SCALE. */
            float current_gain_fast = bitScale * 0.65f;
            float peak_hold         = 0.1f;
            float prev_block_gain   = current_gain_fast;
            /* Emergency limiter ceiling: instant attack on overload, slow
             * release (~6 dB/s).  Replaces the former per-block cap to the
             * block peak, which modulated the gain at block rate whenever the
             * output was driven near full scale (spectral skirts, raised floor). */
            const float lim_release = powf(10.f, 6.f / 20.f * (float)DSP_BLOCK / sampleRate);
            float       lim_ceiling = 1e9f;

            /* IQ polyphase ring buffer: POLY_TAPS_MAX samples of history,
             * doubled so the window [buf_ptr+1 .. buf_ptr+POLY_TAPS_MAX] is
             * contiguous (oldest→newest). */
            float i_buf[2 * POLY_TAPS_MAX] = {};
            float q_buf[2 * POLY_TAPS_MAX] = {};
            int   buf_ptr                 = 0;

            /* Buffers */
            std::vector<IQf>   x(DSP_BLOCK);
            std::vector<IQf>   xref(DSP_BLOCK);   /* AGC reference without field strength control */
            std::vector<int16_t> rb16(DSP_BLOCK * 2);
            std::vector<float>   rb32(DSP_BLOCK * 2);
            std::vector<int32_t> rb32i(DSP_BLOCK * 2);
            std::vector<uint8_t> rb24(DSP_BLOCK * 6);
            /* out8: worst case n_interp output samples per WAV sample */
            std::vector<int8_t>  out8(DSP_BLOCK * (n_interp + 1));
            std::vector<float>   mon(MON_SIZE);

            uint32_t dataBytesTotal = (uint32_t)std::min<std::streamoff>(
                chunk.size, std::max<std::streamoff>(0, fileSize - (std::streamoff)f.tellg()));
            uint32_t dataBytesRead  = 0;
            size_t   blocksPerSec   = (size_t)((double)sampleRate / DSP_BLOCK) + 1;
            size_t   blockCnt       = 0;
            size_t   monIdx         = 0;

            printf("[fl2k_fast_plus] SR=%u  upRatio=%.3f  n_interp=%d\n",
                   sampleRate, upRatio, n_interp);

            /* ---- inner read-and-process loop ---- */
            while (running.load(std::memory_order_acquire)) {

                /* -- seek request -- */
                {
                    std::lock_guard<std::mutex> slk(seek_mtx);
                    if (seek_req.pending) {
                        auto dir = (seek_req.whence == 0) ? std::ios::beg
                                 : (seek_req.whence == 1) ? std::ios::cur
                                                          : std::ios::end;
                        f.clear();
                        f.seekg(seek_req.pos, dir);
                        seek_req.pending = false;
                        {
                            std::lock_guard<std::mutex> rlk(ring_mtx);
                            ring_head = ring_tail = ring_count = 0;
                            ring_not_full.notify_all();
                        }
                        /* Reset polyphase ring buffer after seek */
                        std::fill(i_buf, i_buf + 2 * POLY_TAPS_MAX, 0.f);
                        std::fill(q_buf, q_buf + 2 * POLY_TAPS_MAX, 0.f);
                        buf_ptr = 0;
                    }
                }

                /* -- pause: feed silence -- */
                while (paused.load(std::memory_order_acquire)
                       && running.load(std::memory_order_acquire))
                {
                    static const int8_t zeros[4096] = {};
                    write_ring(zeros, sizeof(zeros));
                }
                if (!running.load(std::memory_order_acquire)) break;

                /* -- read one block of IQ samples from WAV -- */
                bool ok = false;
                if (audioFormat == 1 && bitsPerSample == 16) {
                    ok = (bool)f.read(reinterpret_cast<char*>(rb16.data()), DSP_BLOCK * 4);
                    if (ok)
                        for (size_t i = 0; i < DSP_BLOCK; ++i)
                            x[i] = { rb16[2*i] / 32768.f, rb16[2*i+1] / 32768.f };
                }
                else if (audioFormat == 3 && bitsPerSample == 32) {
                    ok = (bool)f.read(reinterpret_cast<char*>(rb32.data()), DSP_BLOCK * 8);
                    if (ok)
                        for (size_t i = 0; i < DSP_BLOCK; ++i)
                            x[i] = { rb32[2*i], rb32[2*i+1] };
                }
                else if (audioFormat == 1 && bitsPerSample == 32) {
                    ok = (bool)f.read(reinterpret_cast<char*>(rb32i.data()), DSP_BLOCK * 8);
                    if (ok)
                        for (size_t i = 0; i < DSP_BLOCK; ++i)
                            x[i] = { rb32i[2*i] / 2147483648.f, rb32i[2*i+1] / 2147483648.f };
                }
                else if (audioFormat == 1 && bitsPerSample == 24) {
                    ok = (bool)f.read(reinterpret_cast<char*>(rb24.data()), DSP_BLOCK * 6);
                    if (ok)
                        for (size_t i = 0; i < DSP_BLOCK; ++i) {
                            auto cvt = [](const uint8_t* b) {
                                int32_t v = b[0] | (b[1]<<8) | (b[2]<<16);
                                if (v >= (1<<23)) v -= (1<<24);
                                return v / 8388608.f;
                            };
                            x[i] = { cvt(&rb24[6*i]), cvt(&rb24[6*i+3]) };
                        }
                }
                else {
                    char msg[128];
                    snprintf(msg, sizeof(msg), "Unsupported WAV: fmt=%u bits=%u",
                             audioFormat, bitsPerSample);
                    if (err_cb) err_cb(msg, err_ud);
                    break;
                }
                if (!ok) break;

                dataBytesRead += (uint32_t)(DSP_BLOCK * numChannels * (bitsPerSample / 8));

                /* -- mix audio overlay channels into baseband at sampleRate -- */
                /* reference = file signal + overlay without field strength control */
                const bool use_ref = !audio_rt.empty() && live_gain.needs_reference();
                if (use_ref) std::copy(x.begin(), x.end(), xref.begin());
                if (!audio_rt.empty())
                    mix_audio_block_fast(x.data(), DSP_BLOCK, use_ref ? xref.data() : nullptr);

                /* -- AGC: track peak amplitude of combined IQ block -- */
                float bpeak = 0.0001f;
                for (size_t i = 0; i < DSP_BLOCK; ++i) {
                    float m = sqrtf(x[i].re*x[i].re + x[i].im*x[i].im);
                    if (m > bpeak) bpeak = m;
                }
                /* the AGC follows the signal without field strength control (absolute levels);
                 * the clip guard (block_safe) below always uses the real peak */
                float bpeak_agc = bpeak;
                if (use_ref) {
                    bpeak_agc = 0.0001f;
                    for (size_t i = 0; i < DSP_BLOCK; ++i) {
                        float m = sqrtf(xref[i].re*xref[i].re + xref[i].im*xref[i].im);
                        if (m > bpeak_agc) bpeak_agc = m;
                    }
                }
                peak_hold = 0.95f * peak_hold + 0.05f * bpeak_agc;

                /* Per-block clip guard: use THIS block's peak to cap the gain.
                 * Fast attack prevents clipping on transients (e.g. file switch,
                 * audio overlay kick-in). FIR overshoot margin: 5 %. */
                const float block_safe = (bitScale - 1.f) / (bpeak * 1.05f + 1e-4f);
                lim_ceiling = fminf(block_safe, fminf(lim_ceiling * lim_release, 1e9f));
                if (useAGC) {
                    float tg = (bitScale * 0.65f) / (peak_hold + 0.0001f);
                    current_gain_fast = fminf(lim_ceiling,
                                             0.95f * current_gain_fast + 0.05f * tg);
                } else {
                    current_gain_fast = fminf(gainValue.load() * GAIN_SCALE, lim_ceiling);
                }

                /* Symmetric gain ramp: interpolate linearly from ramp_start to
                 * current_gain_fast over DSP_BLOCK*n_interp output samples.
                 * Converts block-boundary gain steps (→ 1/n rolloff) into slopes
                 * (→ 1/n² rolloff) → ~17 dB reduction of 7th harmonic (1068 Hz)
                 * and ~22 dB of 13th (1984 Hz).  ramp_start is clamped to the
                 * current block's safety limit so the ramp never clips. */
                const float ramp_start = fminf(prev_block_gain,
                                               (bitScale - 1.f) / (bpeak * 1.05f + 1e-4f));

                /* Noise floor and sferics (lightning): added after the level control,
                 * limited to full scale */
                {
                    const float lim = (bitScale - 1.f) / (fmaxf(current_gain_fast, ramp_start) + 1e-9f);
                    live_noise.add(x.data(), DSP_BLOCK, audio_gain_cur, lim);
                    live_sferics.poll();
                    if (live_sferics.active()) live_sferics.add(x.data(), DSP_BLOCK, audio_gain_cur, lim);
                }
                const float gain_ramp_step = (current_gain_fast - ramp_start)
                                             / (float)(DSP_BLOCK * n_interp);
                float gain_ramp = ramp_start;

                /* -- Upsample (polyphase sinc FIR) + LUT NCO + int8 output --
                 *
                 * Adaptive quality: GOOD (16-tap/β7, ~70 dB) when CPU is idle,
                 * FAST (4-tap/β3, ~30 dB) when DSP block takes > 70% of real time.
                 * TPDF dither before int8 quantisation prevents structured
                 * harmonic distortion (e.g. 2nd harmonic of 1 kHz audio at 2 kHz).
                 */
                auto t0_blk = std::chrono::steady_clock::now();
                size_t out_pos = 0;

                /* LCG state for TPDF dither — seeded from VCO phase for variety */
                uint32_t lcg = vco_phase ^ 0xdeadbeefU;
                const bool dither = useDither.load(std::memory_order_relaxed);

                for (size_t bi = 0; bi < DSP_BLOCK; ++bi) {
                    /* Push new sample into doubled ring buffer (power-of-2 modulo) */
                    buf_ptr = (buf_ptr + 1) & (POLY_TAPS_MAX - 1);
                    i_buf[buf_ptr] = i_buf[buf_ptr + POLY_TAPS_MAX] = x[bi].re;
                    q_buf[buf_ptr] = q_buf[buf_ptr + POLY_TAPS_MAX] = x[bi].im;
                    /* newest active_poly_taps samples, oldest first */
                    const int    w0 = buf_ptr + POLY_TAPS_MAX - active_poly_taps + 1;
                    const float* wi = i_buf + w0;
                    const float* wq = q_buf + w0;

                    for (int k = 0; k < n_interp; ++k) {
                        const float* pc = (*active_poly)[k].data();
                        float fI = 0.f, fQ = 0.f;
                        for (int t = 0; t < active_poly_taps; ++t) {
                            fI += pc[t] * wi[t];
                            fQ += pc[t] * wq[t];
                        }

                        float c, s;
                        lut_sincos_lerp(vco_phase, &s, &c);
                        vco_phase += vco_phase_inc;

                        float mixed = fI * c - fQ * s;
                        float hf    = mixed * gain_ramp;
                        gain_ramp  += gain_ramp_step;

                        /* TPDF dither: two uniform ±0.5 → triangular ±1 LSB.
                         * Randomises quantisation error; prevents harmonic spurs.
                         * Off by default: costs ~4.8 dB noise floor, and a dense
                         * multi-carrier band dithers itself. */
                        if (dither) {
                            lcg = lcg * 1664525u + 1013904223u;
                            hf += (float)(lcg >> 24) * (1.f/256.f) - 0.5f;
                            lcg = lcg * 1664525u + 1013904223u;
                            hf += (float)(lcg >> 24) * (1.f/256.f) - 0.5f;
                        }

                        if      (hf >  127.f) hf =  127.f;
                        else if (hf < -128.f) hf = -128.f;
                        out8[out_pos++] = (int8_t)hf;
                    }
                }

                /* Stop the load clock before write_ring(): it blocks until the
                 * fl2k has drained the ring, so including it reads ~100 % load
                 * in steady state and forces FAST quality permanently. */
                auto t1_blk = std::chrono::steady_clock::now();

                write_ring(out8.data(), out_pos);
                prev_block_gain = current_gain_fast;

                /* -- Adaptive quality update --------------------------------
                 * Measure fraction of real-time budget used by the DSP work
                 * of this block.  Switch GOOD↔FAST with hysteresis (70% / 40%). */
                {
                    float load   = (float)(std::chrono::duration<double>(t1_blk - t0_blk).count()
                                          / block_real_time);
                    dsp_load_smooth = 0.95f * dsp_load_smooth + 0.05f * load;

                    if (dsp_load_smooth > 0.70f && active_poly_taps == POLY_TAPS_GOOD) {
                        active_poly      = &poly_fast;
                        active_poly_taps = POLY_TAPS_FAST;
                        printf("[fl2k_fast_plus] quality → FAST (load=%.0f%%)\n",
                               dsp_load_smooth * 100.f);
                    } else if (dsp_load_smooth < 0.40f && active_poly_taps == POLY_TAPS_FAST) {
                        active_poly      = &poly_good;
                        active_poly_taps = POLY_TAPS_GOOD;
                        printf("[fl2k_fast_plus] quality → GOOD (load=%.0f%%)\n",
                               dsp_load_smooth * 100.f);
                    }
                }

                /* -- monitoring (pre-upsample IQ, interleaved re/im like the
                 *    IQ file data that showRFdata expects) -- */
                size_t n_mon = std::min((MON_SIZE - monIdx) / 2, DSP_BLOCK);
                for (size_t k = 0; k < n_mon; ++k) {
                    mon[monIdx++] = x[k].re * SCALE_MON;
                    mon[monIdx++] = x[k].im * SCALE_MON;
                }

                ++blockCnt;
                if (blockCnt >= blocksPerSec) {
                    blockCnt = 0;
                    if (mon_cb && monIdx > 0)
                        mon_cb(mon.data(), static_cast<int>(monIdx), mon_ud);
                    monIdx = 0;
                    if (prog_cb && dataBytesTotal > 0)
                        prog_cb((float)dataBytesRead / dataBytesTotal * 100.f, prog_ud);
                }
            } /* inner while */

            teardown_audio_for_file();
            break;
        }
        /* all other chunks: continue with the next one */
        const std::streamoff nxt = wav_next_chunk(f, chunkStart, chunk, fileSize);
        if (nxt < 0) break;
        f.clear();
        f.seekg(nxt);
    }
    if (!dataFound && running.load(std::memory_order_acquire) && err_cb)
        err_cb(("Inconsistent WAV header, data chunk not found: " + path).c_str(), err_ud);

    return nextFile;
}

/* ================================================================== */
/* DSP thread entry                                                    */
/* ================================================================== */

void DspWorkerFL2K::run_dsp()
{
    for (size_t i = 0; i < filenames.size() && running.load(); ) {
        std::string next = process_file(filenames[i]);
        if (!next.empty()) {
            bool found = false;
            for (size_t j = 0; j < filenames.size(); ++j) {
                if (filenames[j].find(next) != std::string::npos) {
                    i = j; found = true; break;
                }
            }
            if (!found) break;
        } else {
            ++i;
        }
    }

    {
        std::unique_lock<std::mutex> lk(ring_mtx);
        ring_not_empty.wait_for(lk, std::chrono::seconds(5),
            [this] { return ring_count == 0 || !running.load(); });
    }

    running.store(false, std::memory_order_release);
    ring_not_full.notify_all();
    ring_not_empty.notify_all();
    if (fin_cb) fin_cb(fin_ud);
}

/* ================================================================== */
/* C API                                                               */
/* ================================================================== */

DspFL2KHandle dsp_fl2k_create()
{
#ifdef _WIN32
    WSADATA wsa; WSAStartup(MAKEWORD(2,2), &wsa);
#endif
    init_lut();
    fprintf(stderr, "[fl2k_fast_plus] *** libdspfl2k BUILD %s %s (fast-no-liquid) ***\n",
            __DATE__, __TIME__);
    return new DspWorkerFL2K();
}

void dsp_fl2k_destroy(DspFL2KHandle h)
{
    if (!h) return;
    dsp_fl2k_stop(h);
    auto* w = static_cast<DspWorkerFL2K*>(h);
    /* Detach callbacks first: if a stray native completion still fires in
     * the grace window after dsp_fl2k_stop(), it becomes a harmless no-op
     * instead of calling into a Python trampoline for an object we're
     * about to delete. */
    w->mon_cb = nullptr;
    w->err_cb = nullptr;
    w->fin_cb = nullptr;
    w->close_audio_sockets();
    delete w;
#ifdef _WIN32
    WSACleanup();
#endif
}

int dsp_fl2k_configure(DspFL2KHandle h,
                       float target_rate, float shift_freq,
                       float gain, int use_agc,
                       const char** filenames, int num_files)
{
    if (!h) return -1;
    auto* w = static_cast<DspWorkerFL2K*>(h);
    w->targetRate = target_rate;
    w->shiftFreq  = shift_freq;
    w->gainValue.store(gain);
    w->useAGC     = (use_agc != 0);
    w->filenames.clear();
    for (int i = 0; i < num_files; ++i)
        if (filenames && filenames[i]) w->filenames.emplace_back(filenames[i]);
    return 0;
}

int dsp_fl2k_configure_audio(DspFL2KHandle          h,
                              const DspAudioChannel* channels,
                              int                    n_channels,
                              float                  audio_rate,
                              float                  mix_level)
{
    if (!h) return -1;
    auto* w = static_cast<DspWorkerFL2K*>(h);

    w->close_audio_sockets();
    w->audio_cfgs.clear();
    w->audio_rate    = (audio_rate > 0.f) ? audio_rate : 25000.f;
    w->audio_mix_lvl = (mix_level  > 0.f) ? mix_level  : 1.0f;

    if (!channels || n_channels <= 0) return 0;

    w->audio_cfgs.resize(n_channels);
    w->audio_rt.resize(n_channels);

    for (int i = 0; i < n_channels; ++i) {
        DspWorkerFL2K::AudioChanCfg& cfg = w->audio_cfgs[i];
        DspWorkerFL2K::AudioChanRT&  rt  = w->audio_rt[i];

        cfg.freq_hz  = channels[i].freq_hz;
        cfg.bw_hz    = (channels[i].bandwidth_hz > 0.f) ? channels[i].bandwidth_hz : 4500.f;
        cfg.mod_idx  = (channels[i].mod_index > 0.f && channels[i].mod_index <= 1.f)
                       ? channels[i].mod_index : 0.9f;
        strncpy(cfg.name, channels[i].name, 63);
        cfg.name[63] = '\0';
        cfg.udp_port        = channels[i].udp_port;
        cfg.schroeder_phase = channels[i].schroeder_phase;

        /* Reset runtime state */
        rt.active = false; rt.mod_idx = 0.9f;
        rt.current_aud = 0.f; rt.aud_phase = 0.0; rt.aud_phase_inc = 0.0;
        rt.nco_phase = 0; rt.nco_phase_inc = 0;
        rt.udp_recv_buf.clear();
        rt.raw_fifo.clear();
        rt.udp_fd = -1;

        /* Open non-blocking UDP receive socket */
        int fd = ::socket(AF_INET, SOCK_DGRAM, 0);
        if (fd < 0) {
            printf("[fl2k_fast_plus] socket() failed ch[%d] '%s': %s\n",
                   i, cfg.name, strerror(errno));
            continue;
        }
        int one = 1;
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, SOCKOPT_VAL(&one), sizeof(one));
        int rcvbuf = 524288;
        setsockopt(fd, SOL_SOCKET, SO_RCVBUF, SOCKOPT_VAL(&rcvbuf), sizeof(rcvbuf));

        struct sockaddr_in addr{};
        addr.sin_family      = AF_INET;
        addr.sin_port        = htons((uint16_t)cfg.udp_port);
        addr.sin_addr.s_addr = INADDR_ANY;

        if (::bind(fd, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) != 0) {
            printf("[fl2k_fast_plus] bind() failed ch[%d] '%s' port %d: %s\n",
                   i, cfg.name, cfg.udp_port, strerror(errno));
            _sock_close(fd);
            continue;
        }
        _sock_set_nonblocking(fd);
        rt.udp_fd = fd;
        printf("[fl2k_fast_plus] ch[%d] '%s': bound UDP port %d, carrier %.1f Hz\n",
               i, cfg.name, cfg.udp_port, cfg.freq_hz);
    }
    return 0;
}

void dsp_fl2k_prefill_audio(DspFL2KHandle h, int duration_ms)
{
    if (!h || duration_ms <= 0) return;
    auto* w = static_cast<DspWorkerFL2K*>(h);

    constexpr int    POLL_MS = 100;
    constexpr size_t RBUF_SZ = 16384;
    std::vector<uint8_t> recv_buf(RBUF_SZ);

    for (int elapsed = 0; elapsed < duration_ms; elapsed += POLL_MS) {
        for (auto& rt : w->audio_rt) {
            if (rt.udp_fd < 0) continue;
            ssize_t nr;
            while ((nr = ::recv(rt.udp_fd, reinterpret_cast<char*>(recv_buf.data()),
                                recv_buf.size(), MSG_DONTWAIT)) > 0) {
                for (ssize_t k = 0; k < nr; ++k) {
                    float s = (static_cast<float>(recv_buf[k]) - 128.f) / 128.f;
                    rt.raw_fifo.push(&s, 1);
                }
            }
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(POLL_MS));
    }

    float ar = w->audio_rate > 0 ? w->audio_rate : 25000.f;
    for (size_t i = 0; i < w->audio_rt.size(); ++i) {
        auto& rt = w->audio_rt[i];
        if (rt.udp_fd < 0) continue;
        float secs = (float)rt.raw_fifo.available() / ar;
        fprintf(stderr, "[fl2k_fast_plus] prefill ch[%zu]: raw_fifo=%zu (%.1f s)\n",
                i, rt.raw_fifo.available(), secs);
    }
}

void dsp_fl2k_set_monitor_cb (DspFL2KHandle h, dsp_monitor_cb_t  cb, void* ud)
{ if (h) { auto* w=static_cast<DspWorkerFL2K*>(h); w->mon_cb =cb; w->mon_ud =ud; } }
void dsp_fl2k_set_progress_cb(DspFL2KHandle h, dsp_progress_cb_t cb, void* ud)
{ if (h) { auto* w=static_cast<DspWorkerFL2K*>(h); w->prog_cb=cb; w->prog_ud=ud; } }
void dsp_fl2k_set_finished_cb(DspFL2KHandle h, dsp_finished_cb_t cb, void* ud)
{ if (h) { auto* w=static_cast<DspWorkerFL2K*>(h); w->fin_cb =cb; w->fin_ud =ud; } }
void dsp_fl2k_set_error_cb   (DspFL2KHandle h, dsp_error_cb_t    cb, void* ud)
{ if (h) { auto* w=static_cast<DspWorkerFL2K*>(h); w->err_cb =cb; w->err_ud =ud; } }
void dsp_fl2k_set_nextfile_cb(DspFL2KHandle h, dsp_nextfile_cb_t cb, void* ud)
{ if (h) { auto* w=static_cast<DspWorkerFL2K*>(h); w->nxt_cb =cb; w->nxt_ud =ud; } }

int dsp_fl2k_start(DspFL2KHandle h)
{
    if (!h) return -1;
    auto* w = static_cast<DspWorkerFL2K*>(h);
    if (w->running.load()) return -1;
    if (w->filenames.empty()) return -2;

    {
        std::lock_guard<std::mutex> lk(w->ring_mtx);
        w->ring_head = w->ring_tail = w->ring_count = 0;
    }
    w->dev_open.store(false);
    w->running.store(true, std::memory_order_release);

    w->fl2k_thr = std::thread(&DspWorkerFL2K::run_fl2k, w);

    for (int ms = 0; ms < 1000; ms += 20) {
        if (w->dev_open.load() || !w->running.load()) break;
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }
    if (!w->running.load()) {
        if (w->fl2k_thr.joinable()) w->fl2k_thr.join();
        return -3;
    }

    w->dsp_thr = std::thread(&DspWorkerFL2K::run_dsp, w);
    return 0;
}

void dsp_fl2k_stop(DspFL2KHandle h)
{
    if (!h) return;
    auto* w = static_cast<DspWorkerFL2K*>(h);
    w->running.store(false, std::memory_order_release);
    w->ring_not_full.notify_all();
    w->ring_not_empty.notify_all();
    if (w->dsp_thr.joinable())  w->dsp_thr.join();
    if (w->fl2k_thr.joinable()) w->fl2k_thr.join();
}

void dsp_fl2k_set_pause(DspFL2KHandle h, int p)
{ if (h) static_cast<DspWorkerFL2K*>(h)->paused.store(p != 0); }

/* UDP field strength control of the overlay stations (LiveControl.h); call after
 * dsp_fl2k_configure_audio.  port <= 0: off.  Returns 1 if the receiver is running. */
int dsp_fl2k_set_control_port(DspFL2KHandle h, int port)
{
    if (!h) return 0;
    auto* w = static_cast<DspWorkerFL2K*>(h);
    std::vector<double> freqs;
    for (const auto& c : w->audio_cfgs) freqs.push_back((double)c.freq_hz);
    return w->live_gain.start(port, freqs, "fl2k_plus") ? 1 : 0;
}

/* UDP lightning (sferics, "AMPLITUDE:DURATION_MS", see LiveControl.h): call after
 * dsp_fl2k_configure_audio.  port <= 0 switches it off.  Returns 1 if the receiver runs. */
/* UDP band noise floor (see LiveControl.h): call after dsp_fl2k_configure(_audio).
 * port <= 0 switches it off.  Returns 1 if the receiver runs. */
int dsp_fl2k_set_noise_port(DspFL2KHandle h, int port)
{
    if (!h) return 0;
    auto* w = static_cast<DspWorkerFL2K*>(h);
    return w->live_noise.start(port, 1.0e6, (double)w->shiftFreq, "fl2k_plus") ? 1 : 0;   /* rate: set per file */
}

int dsp_fl2k_set_sferics_port(DspFL2KHandle h, int port)
{
    if (!h) return 0;
    auto* w = static_cast<DspWorkerFL2K*>(h);
    return w->live_sferics.start(port, 1.0e6, "fl2k_plus") ? 1 : 0;   /* rate: set per file / block */
}

void dsp_fl2k_set_audio_mix(DspFL2KHandle h, float mix_level)
{ if (h && mix_level > 0.f) static_cast<DspWorkerFL2K*>(h)->audio_mix_lvl.store(mix_level); }

void dsp_fl2k_set_gain(DspFL2KHandle h, float gain)
{ if (h) static_cast<DspWorkerFL2K*>(h)->gainValue.store(gain); }

void dsp_fl2k_set_dither(DspFL2KHandle h, int enable)
{ if (h) static_cast<DspWorkerFL2K*>(h)->useDither.store(enable != 0); }

int dsp_fl2k_is_running(DspFL2KHandle h)
{ return h ? (static_cast<DspWorkerFL2K*>(h)->running.load() ? 1 : 0) : 0; }

int dsp_fl2k_check_device()
{
    if (fl2k_get_device_count() == 0) return -1;
    fl2k_dev_t* dev = nullptr;
    int r = fl2k_open(&dev, 0);
    if (r != FL2K_SUCCESS) return -1;
    fl2k_close(dev);
    return 0;
}

void dsp_fl2k_seek(DspFL2KHandle h, int64_t byte_pos, int whence)
{
    if (!h) return;
    auto* w = static_cast<DspWorkerFL2K*>(h);
    std::lock_guard<std::mutex> lk(w->seek_mtx);
    w->seek_req.pending = true;
    w->seek_req.pos     = byte_pos;
    w->seek_req.whence  = whence;
}

void dsp_fl2k_set_raw_format(DspFL2KHandle h, uint32_t sample_rate, int audio_format, int bits_per_sample)
{
    if (!h) return;
    auto* w = static_cast<DspWorkerFL2K*>(h);
    w->rawSampleRate    = sample_rate;
    w->rawAudioFormat   = (uint16_t)audio_format;
    w->rawBitsPerSample = (uint16_t)bits_per_sample;
}
