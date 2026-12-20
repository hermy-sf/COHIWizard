/*
 * DspWorkerFLMod.cpp  –  fl2k_fast_modulator variant
 *
 * liquidDSP-free pure AM synthesizer.  Drop-in replacement for
 * fl2k_modulator with identical C API.
 *
 * Algorithm changes vs. fl2k_modulator:
 *
 *  1. Audio resampling (audio_rate → baseband_rate):
 *       Zero-order hold (ZOH): each audio sample is repeated
 *       round(baseband_rate / audio_rate) times.  Replaces msresamp_rrrf.
 *
 *  2. Baseband upsampling (baseband_rate → target_rate):
 *       Cosine-interpolation between adjacent baseband samples +
 *       7-tap symmetric integer FIR {4,16,26,36,26,16,4} (sum=128, >>7).
 *       mu2_lut[k] precomputed once per run — no cosf() in hot path.
 *       Replaces msresamp_crcf.
 *
 *  3. All oscillators:
 *       32-bit phase accumulator + 12-bit sin/cos LUT (4096 int16_t entries).
 *       Replaces nco_crcf.
 *
 *  Gain scaling:
 *       current_gain_fast = gainValue × GAIN_SCALE / 32767
 *       GAIN_SCALE = 256 × 127 = 32512  (same reference as fl2k_modulator)
 *       → identical gainValue semantics as fl2k_modulator.
 *
 *  Build:
 *    g++ -std=c++17 -O3 -march=native -ffast-math -fPIC -shared \
 *        DspWorkerFLMod.cpp -o libdspflmod.so -losmo-fl2k -lpthread -lm
 */

#ifndef _USE_MATH_DEFINES
#  define _USE_MATH_DEFINES  // MinGW hides M_PI etc. under -std=c++17 without this
#endif

#include "DspWorkerFLMod.h"
#include "LiveControl.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cmath>
#include <vector>
#include <string>
#include <atomic>
#include <mutex>
#include <condition_variable>
#include <thread>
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
/* LUT NCO  –  12-bit, 4096 entries, int16_t ±32767                   */
/* ================================================================== */

static constexpr int LUT_BITS = 12;
static constexpr int LUT_SIZE = 1 << LUT_BITS;
static float g_lut_sin[LUT_SIZE];
static float g_lut_cos[LUT_SIZE];
static bool  g_lut_ready = false;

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

static inline float lut_sin(uint32_t phase) { return g_lut_sin[phase >> (32 - LUT_BITS)]; }
static inline float lut_cos(uint32_t phase) { return g_lut_cos[phase >> (32 - LUT_BITS)]; }

static constexpr int LUT_FRAC_BITS = 8;   /* sub-entry interpolation bits */

/* Interpolated LUT sincos for the main upconversion VCO.
 * Float LUT + 8-bit sub-interval interpolation: amplitude deviation < 1e-7,
 * phase error < 6e-6 rad — both well below any audible threshold.
 * Output: float ±1.0. */
static inline void lut_sincos_lerp(uint32_t phase, float* s_out, float* c_out)
{
    uint32_t idx  = phase >> (32 - LUT_BITS);
    float    frac = (float)((phase >> (32 - LUT_BITS - LUT_FRAC_BITS))
                            & ((1u << LUT_FRAC_BITS) - 1))
                   * (1.f / (float)(1u << LUT_FRAC_BITS));
    uint32_t idx1 = (idx + 1) & (LUT_SIZE - 1);
    *s_out = g_lut_sin[idx] + (g_lut_sin[idx1] - g_lut_sin[idx]) * frac;
    *c_out = g_lut_cos[idx] + (g_lut_cos[idx1] - g_lut_cos[idx]) * frac;
}

static inline uint32_t freq_to_pinc(double freq_hz, double sample_rate)
{
    /* negative frequencies (carrier below the band centre) must wrap modulo 2^32.
     * A direct double -> uint32_t cast of a negative value is undefined behaviour:
     * x86 wraps by chance, ARM64 (Raspberry Pi) saturates to 0, which put all
     * carriers below the centre onto the centre. Via int64_t the conversion is
     * defined and gives the same result as before on x86. */
    return (uint32_t)(int64_t)(freq_hz / sample_rate * 4294967296.0);
}

/* Soft AM output limiter: linear for |x| ≤ 85, cubic Hermite ramp to
 * ±127 for larger values.  Reduces harmonic distortion from overmodulation
 * vs. hard clipping — the key cause of level-dependent 2/4 kHz spurs.
 * Slope = 1 at the knee (85), slope = 0 at ±127 → smooth saturation. */
static inline float soft_limit_127(float x)
{
    constexpr float knee = 85.f, ceil_ = 127.f, span = ceil_ - knee;
    if (x >=  ceil_) return  ceil_;
    if (x <= -ceil_) return -ceil_;
    if (x > -knee && x < knee) return x;
    const float s = (x >= 0.f) ? 1.f : -1.f;
    const float t = (s * x - knee) / span;          /* t ∈ [0, 1] */
    return s * (knee + span * t * (1.f + t * (1.f - t)));  /* -t³+t²+t */
}

/* ================================================================== */
/* IQf – float complex pair                                            */
/* ================================================================== */
struct IQf { float re, im; };

/* ================================================================== */
/* Constants                                                           */
/* ================================================================== */
static constexpr size_t RING_BUFS  = 16;
static constexpr size_t RING_SIZE  = (size_t)FL2K_BUF_LEN * RING_BUFS;
static constexpr size_t DSP_BLOCK  = 8192;
static constexpr size_t MON_SIZE   = 8192;
static constexpr float  SCALE_MON  = 1048576.0f;

/* ================================================================== */
/* AudioFifo                                                           */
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
        if (first < got)
            std::copy(buf.data(), buf.data() + (got - first), dst + first);
        head = (head + got) % cap;
        cnt -= got;
        if (got < n) std::fill(dst + got, dst + n, 0.f);
        return got;
    }

    size_t available() const { return cnt; }
    void   clear()           { head = cnt = 0; }
};

/* ================================================================== */
/* Internal worker struct                                              */
/* ================================================================== */
struct DspWorkerFLMod {

    /* synthesis config */
    float              targetRate   = 10'000'000.f;
    float              centerFreq   = 0.f;
    float              basebandRate = 1'250'000.f;
    std::atomic<float> gainValue    {0.65f};
    bool               useAGC       = true;
    std::atomic<bool>  useDither    {false};

    /* callbacks */
    flmod_monitor_cb_t  mon_cb  = nullptr; void* mon_ud  = nullptr;
    flmod_finished_cb_t fin_cb  = nullptr; void* fin_ud  = nullptr;
    flmod_error_cb_t    err_cb  = nullptr; void* err_ud  = nullptr;

    /* ring buffer */
    std::vector<int8_t>     ring       = std::vector<int8_t>(RING_SIZE, 0);
    size_t                  ring_head  = 0, ring_tail = 0, ring_count = 0;
    std::mutex              ring_mtx;
    std::condition_variable ring_not_empty, ring_not_full;
    std::vector<int8_t>     fl2k_buf   = std::vector<int8_t>(FL2K_BUF_LEN, 0);

    /* control */
    std::atomic<bool>   running {false};
    std::atomic<bool>   paused  {false};

    /* device */
    fl2k_dev_t*         dev     = nullptr;
    std::mutex          dev_mtx;
    std::atomic<bool>   dev_open{false};

    /* threads */
    std::thread dsp_thr, fl2k_thr;

    /* =================================================================
     * Audio channels
     * ================================================================*/
    struct AudioChanCfg {
        float freq_hz         = 0.f;
        float bw_hz           = 4500.f;
        float mod_idx         = 0.9f;
        char  name[64]        = {};
        int   udp_port        = -1;
        float schroeder_phase = 0.f;
    };

    struct AudioChanRT {
        bool     active        = false;
        int      udp_fd        = -1;
        float    mod_idx       = 0.9f;
        float    gain          = 0.f;

        /* ZOH audio tracking */
        float    current_aud   = 0.f;   /* held sample                        */
        double   aud_phase     = 0.0;   /* fractional position [0,1)           */
        double   aud_phase_inc = 0.0;   /* audio_rate / basebandRate           */

        /* LUT NCO for AM carrier at basebandRate */
        uint32_t nco_phase     = 0;
        uint32_t nco_phase_inc = 0;

        std::vector<uint8_t> udp_recv_buf;
        AudioFifo raw_fifo{1'048'576};  /* ~42 s @ 25 kHz */
    };

    std::vector<AudioChanCfg> audio_cfgs;
    std::vector<AudioChanRT>  audio_rt;
    LiveGainControl           live_gain;      /* UDP field strength control (LiveControl.h) */
    LiveSferics               live_sferics;   /* UDP lightning / sferics (LiveControl.h) */
    LiveNoise                 live_noise;     /* UDP band noise floor (LiveControl.h) */
    float                     audio_rate    = 25000.f;
    float                     audio_mix_lvl = 1.0f;

    /* Pull-mode state (dsp_flmod_pull_*) */
    float            pull_peak_hold = 0.1f;
    std::vector<IQf> pull_x;
    float            pull_slow_peak = 0.f;   /* clip guard memory (instant attack, ~60 s release) */
    std::vector<IQf> pull_xref;   /* AGC reference (without field strength control) */

    /* helpers */
    void write_ring(const int8_t* data, size_t n);
    void drain_ring(int8_t* buf, size_t n);
    void run_dsp();
    void run_fl2k();
    void run_modulator();
    void close_audio_sockets();
    void setup_channels();
    void teardown_channels();
    void mix_audio_block_fast(IQf* x, size_t n_bb, IQf* xref = nullptr);
    /* amplitude of a station carrier at gain 1.0 (reference of the sferics) */
    float sferics_unit() const {
        for (const auto& r : audio_rt) if (r.active) return r.gain;
        return 0.f;
    }

    static void fl2k_callback(fl2k_data_info_t* info);
};

/* ================================================================== */
/* Ring buffer                                                         */
/* ================================================================== */

void DspWorkerFLMod::write_ring(const int8_t* data, size_t n)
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
        if (first < chunk)
            memcpy(ring.data(), data + written + first, chunk - first);
        ring_head   = (ring_head + chunk) % RING_SIZE;
        ring_count += chunk;
        written    += chunk;
        ring_not_empty.notify_one();
    }
}

void DspWorkerFLMod::drain_ring(int8_t* buf, size_t n)
{
    static uint64_t cb_cnt       = 0;
    static uint64_t underrun_cnt = 0;
    ++cb_cnt;

    std::lock_guard<std::mutex> lk(ring_mtx);
    if (ring_count < n) {
        ++underrun_cnt;
        size_t have = ring_count;
        fprintf(stderr,
                "[fl2k_fast_mod] RING UNDERRUN #%llu (cb=%llu): ring=%zu < need=%zu\n",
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

void DspWorkerFLMod::fl2k_callback(fl2k_data_info_t* info)
{
    auto* self = static_cast<DspWorkerFLMod*>(info->ctx);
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

void DspWorkerFLMod::run_fl2k()
{
    {
        std::lock_guard<std::mutex> lk(dev_mtx);
        int r = fl2k_open(&dev, 0);
        if (r != FL2K_SUCCESS) {
            char msg[128];
            snprintf(msg, sizeof(msg),
                     "fl2k_open failed (code %d). Check USB connection.", r);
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

    {
        std::unique_lock<std::mutex> lk(ring_mtx);
        ring_not_empty.wait_for(lk, std::chrono::seconds(5), [this] {
            return ring_count >= 4 * FL2K_BUF_LEN || !running.load();
        });
        fprintf(stderr, "[fl2k_fast_mod] ring pre-fill: %zu bytes ready\n", ring_count);
    }

    fl2k_start_tx(dev, fl2k_callback, this, 0);

    while (running.load(std::memory_order_acquire))
        std::this_thread::sleep_for(std::chrono::milliseconds(10));

    fl2k_stop_tx(dev);
    fl2k_close(dev);
    /* Grace period: fl2k_close() returns once osmo-fl2k's own worker threads
     * report FL2K_INACTIVE, but a trailing WinUSB/libusb completion routine
     * can still be unwinding on Windows for a brief moment afterwards.
     * dsp_flmod_destroy() deletes `this` as soon as this thread is joined,
     * so give any straggler time to finish before that happens. */
    std::this_thread::sleep_for(std::chrono::milliseconds(250));
    { std::lock_guard<std::mutex> lk(dev_mtx); dev = nullptr; dev_open.store(false); }
}

/* ================================================================== */
/* Audio channel helpers                                               */
/* ================================================================== */

void DspWorkerFLMod::close_audio_sockets()
{
    live_gain.stop();
    live_sferics.stop();
    live_noise.stop();
    for (auto& rt : audio_rt) {
        if (rt.udp_fd >= 0) { _sock_close(rt.udp_fd); rt.udp_fd = -1; }
    }
    audio_rt.clear();
}

/*
 * setup_channels – compute ZOH phase increments and LUT NCO phase increments.
 * Called once before run_modulator().
 */
void DspWorkerFLMod::setup_channels()
{
    if (audio_rt.empty()) return;
    float ba = audio_mix_lvl / sqrtf((float)audio_rt.size());

    for (size_t i = 0; i < audio_rt.size(); ++i) {
        AudioChanRT&  rt  = audio_rt[i];
        AudioChanCfg& cfg = audio_cfgs[i];

        rt.mod_idx  = cfg.mod_idx;
        rt.gain     = ba;
        rt.active   = (rt.udp_fd >= 0);
        if (!rt.active) continue;

        /* ZOH: audio_rate → basebandRate */
        rt.aud_phase     = 0.0;
        rt.aud_phase_inc = (double)audio_rate / basebandRate;
        rt.current_aud   = 0.f;

        /* LUT NCO: carrier at delta_f within basebandRate.
         * Schröder initial phase offsets carriers to minimise crest factor
         * (φ_n = π·n·(n+1)/N, computed in Python and passed via config). */
        double delta_f = (double)cfg.freq_hz - centerFreq;
        {
            double sp = fmod((double)cfg.schroeder_phase, 2.0 * M_PI);
            if (sp < 0.0) sp += 2.0 * M_PI;
            rt.nco_phase = (uint32_t)(sp / (2.0 * M_PI) * 4294967296.0);
        }
        rt.nco_phase_inc = freq_to_pinc(delta_f, basebandRate);

        rt.udp_recv_buf.assign(16384, 0);
        rt.raw_fifo.clear();

        float nyq = basebandRate * 0.5f;
        if (std::fabs(delta_f) > nyq)
            fprintf(stderr,
                    "[fl2k_fast_mod] WARNING ch[%zu] '%s': delta_f=%.0f Hz "
                    "outside baseband Nyquist ±%.0f Hz – will alias.\n",
                    i, cfg.name, delta_f, nyq);

        fprintf(stderr,
                "[fl2k_fast_mod] ch[%zu] '%s': carrier=%.1f Hz  delta_f=%.1f Hz  "
                "port=%d  gain=%.4f  aud_phase_inc=%.6f\n",
                i, cfg.name, cfg.freq_hz, delta_f, cfg.udp_port, ba, rt.aud_phase_inc);
    }
}

void DspWorkerFLMod::teardown_channels()
{
    for (auto& rt : audio_rt) rt.active = false;
}

/*
 * mix_audio_block_fast – ZOH + LUT NCO AM synthesis at basebandRate.
 *
 * x[] must be zeroed by the caller before each call.
 * For each active channel:
 *   1. Drain UDP socket into raw_fifo (non-blocking recv).
 *   2. Advance ZOH position by aud_phase_inc per baseband sample;
 *      pop one new audio sample from raw_fifo when phase ≥ 1.
 *   3. DSB-LC AM with integer LUT NCO:
 *        x[k] += gain * ext * (1 + mod_idx * audio) * exp(j * nco_phase)
 *   ext = field strength of the station set over UDP (LiveControl.h), ramped linearly
 *         over the block; 1.0 without a control command.
 *
 * xref (optional): receives the same sum WITHOUT the field strength factor.  The AGC of the
 * caller measures its level on this reference, otherwise it would compensate the field
 * strength control (lower field strength -> AGC raises the gain again).
 */
void DspWorkerFLMod::mix_audio_block_fast(IQf* x, size_t n_bb, IQf* xref)
{
    static uint64_t call_cnt = 0;
    ++call_cnt;

    for (size_t chi = 0; chi < audio_rt.size(); ++chi) {
        AudioChanRT& rt = audio_rt[chi];
        if (!rt.active) continue;

        float ext = 1.f, ext_step = 0.f;
        live_gain.block_ramp(chi, n_bb, ext, ext_step);

        /* 1. Drain UDP into raw_fifo */
        if (rt.raw_fifo.available() < rt.raw_fifo.cap) {
            ssize_t nr;
            while ((nr = recv(rt.udp_fd, reinterpret_cast<char*>(rt.udp_recv_buf.data()),
                              rt.udp_recv_buf.size(), MSG_DONTWAIT)) > 0)
            {
                for (ssize_t k = 0; k < nr; ++k) {
                    float s = (static_cast<float>(rt.udp_recv_buf[k]) - 128.f) / 128.f;
                    rt.raw_fifo.push(&s, 1);
                }
                if (rt.raw_fifo.available() >= rt.raw_fifo.cap) break;
            }
        }

        /* 2+3. ZOH + LUT NCO + AM accumulate */
        for (size_t k = 0; k < n_bb; ++k) {

            /* ZOH: pop next audio sample when phase crosses 1 */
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
            float am = rt.gain * (1.f + rt.mod_idx * rt.current_aud);
            x[k].re += am * ext * cf;
            x[k].im += am * ext * sf;
            if (xref) { xref[k].re += am * cf; xref[k].im += am * sf; }
            ext += ext_step;
        }
    }

    /* Periodic diagnostics */
    if (call_cnt % 500 == 0) {
        fprintf(stderr, "[fl2k_fast_mod] diag call=%llu  channels:",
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
/* Windowed-sinc (Hamming) lowpass FIR – designed at runtime          */
/* Replaces the fixed 7-tap {4,16,26,36,26,16,4} which was not tuned */
/* to the actual cutoff frequency, causing poor image rejection and   */
/* cross-modulation between channels.                                 */
/* ================================================================== */

static constexpr int FIR_SHIFT = 7;  /* coefficients scaled to sum = 2^FIR_SHIFT = 128 */

static std::vector<int32_t> design_lowpass_fir(int num_taps, double cutoff_norm)
{
    if (num_taps < 1) num_taps = 1;
    if (num_taps % 2 == 0) ++num_taps;          /* force odd — symmetric, linear-phase */

    std::vector<double> h(num_taps);
    int    center = (num_taps - 1) / 2;
    double sum    = 0.0;
    for (int n = 0; n < num_taps; ++n) {
        int    k    = n - center;
        double sinc = (k == 0) ? cutoff_norm
                                : std::sin(M_PI * cutoff_norm * k) / (M_PI * k);
        double win  = 0.54 - 0.46 * std::cos(2.0 * M_PI * n / (num_taps - 1));
        h[n]  = sinc * win;
        sum  += h[n];
    }
    double scale = (double)(1 << FIR_SHIFT) / sum;
    std::vector<int32_t> coeffs(num_taps);
    for (int n = 0; n < num_taps; ++n)
        coeffs[n] = (int32_t)std::lround(h[n] * scale);
    return coeffs;
}

/* ================================================================== */
/* Modulator DSP loop                                                  */
/* ================================================================== */

/*
 * run_modulator – core synthesis loop.
 *
 * Per block:
 *   1. Zero x[] (the complex baseband).
 *   2. mix_audio_block_fast: fill x[] by summing N AM-modulated channels.
 *   3. AGC peak tracking on x[].
 *   4. Upsample x[] from basebandRate → targetRate via cosine-interp + FIR.
 *   5. LUT NCO upconversion (complex → real), clip → int8 → ring buffer.
 *
 * The gain chain is identical to fl2k_modulator:
 *   current_gain_fast = gainValue × GAIN_SCALE / 32767
 * where GAIN_SCALE = 256×127 = 32512.  Since mixed ≈ x.re × 32767,
 * the output hf = mixed × current_gain_fast ≈ x.re × gainValue × 32512,
 * which equals fl2k_modulator's  hf = x.re × gainValue × GAIN_SCALE.
 */
void DspWorkerFLMod::run_modulator()
{
    /* Precompute cosine-interpolation LUT for upsampling
     * mu2_lut[k] = (1 - cos(k/N * π)) / 2  for k=0..N-1
     * N = round(targetRate / basebandRate)                           */
    double upRatio  = (double)targetRate / basebandRate;
    int    n_interp = (int)std::round(upRatio);
    if (n_interp < 1) n_interp = 1;

    std::vector<float> mu2_lut(n_interp);
    for (int k = 0; k < n_interp; ++k) {
        double mu   = (double)k / upRatio;
        mu2_lut[k]  = (float)((1.0 - std::cos(mu * M_PI)) / 2.0);
    }

    /* Main LUT NCO: upconvert baseband to centerFreq at targetRate */
    uint32_t vco_phase     = 0;
    uint32_t vco_phase_inc = freq_to_pinc(centerFreq, targetRate);

    /* Per-channel setup */
    setup_channels();

    /* Gain / AGC state
     * GAIN_SCALE is −8 dB vs. fl2k_modulator to suppress cross-modulation. */
    const float bitScale    = 127.0f;
    const float GAIN_SCALE  = 256.0f * bitScale / 2.5f;   /* ≈12800, −8 dB */
    float current_gain_fast = gainValue.load() * GAIN_SCALE / 32767.f;
    float prev_block_gain   = current_gain_fast;   /* for inter-block gain ramp */
    float peak_hold         = 0.1f;
    /* Slow peak-hold for clip-guard: instant attack, ~60 s decay at 152.6 blocks/s.
     * block_safe derived from this → nearly constant gain → no gain-step spurs. */
    float peak_hold_slow    = 0.5f / 32767.f;

    /* IQ interpolation state */
    int32_t lastI = 0, lastQ = 0, nextI = 0, nextQ = 0;

    /* LCG state for TPDF dither — seeded from VCO phase for decorrelation */
    uint32_t lcg = vco_phase ^ 0xdeadbeefU;

    /* Runtime-designed Hamming sinc lowpass FIR, tuned to the actual cutoff */
    const auto fir_coeffs = design_lowpass_fir(15, (double)basebandRate / targetRate);
    const int  fir_n      = (int)fir_coeffs.size();
    std::vector<int32_t> i_fir(2 * fir_n, 0);   /* doubled ring buffer */
    std::vector<int32_t> q_fir(2 * fir_n, 0);
    int fir_pos = 0;

    /* Buffers */
    std::vector<IQf>   x(DSP_BLOCK);
    std::vector<IQf>   xref(DSP_BLOCK);   /* level reference for the AGC without field strength control */
    std::vector<int8_t>  out8(DSP_BLOCK * (n_interp + 1));
    std::vector<float>   mon(MON_SIZE);

    size_t monIdx       = 0;
    size_t blockCnt     = 0;
    size_t blocksPerSec = (size_t)((double)basebandRate / DSP_BLOCK) + 1;

    fprintf(stderr,
            "[fl2k_fast_mod] started: bb=%.0f Hz  target=%.0f Hz  "
            "n_interp=%d  channels=%zu\n",
            (double)basebandRate, (double)targetRate, n_interp, audio_rt.size());

    while (running.load(std::memory_order_acquire)) {

        /* Pause: feed silence */
        while (paused.load(std::memory_order_acquire)
               && running.load(std::memory_order_acquire))
        {
            static const int8_t zeros[4096] = {};
            write_ring(zeros, sizeof(zeros));
        }
        if (!running.load(std::memory_order_acquire)) break;

        /* Zero baseband block */
        std::fill(x.begin(), x.end(), IQf{0.f, 0.f});

        /* Synthesise: mix all AM channels into x[] */
        const bool use_ref = live_gain.needs_reference();
        if (use_ref) std::fill(xref.begin(), xref.end(), IQf{0.f, 0.f});
        if (!audio_rt.empty())
            mix_audio_block_fast(x.data(), DSP_BLOCK, use_ref ? xref.data() : nullptr);

        /* AGC: slow peak-hold on baseband magnitude */
        float bpeak = 0.0001f;
        for (size_t i = 0; i < DSP_BLOCK; ++i) {
            float m = sqrtf(x[i].re*x[i].re + x[i].im*x[i].im);
            if (m > bpeak) bpeak = m;
        }
        /* The AGC follows the signal without field strength control (absolute levels);
         * the clip guard below (block_safe) always uses the real peak. */
        float bpeak_agc = bpeak;
        if (use_ref) {
            bpeak_agc = 0.0001f;
            for (size_t i = 0; i < DSP_BLOCK; ++i) {
                float m = sqrtf(xref[i].re*xref[i].re + xref[i].im*xref[i].im);
                if (m > bpeak_agc) bpeak_agc = m;
            }
        }
        peak_hold = 0.95f * peak_hold + 0.05f * bpeak_agc;

        /* Slow peak-hold: instant attack, ~60 s decay.
         * block_safe derived from this → nearly constant gain → no gain-step spurs. */
        if (bpeak > peak_hold_slow) peak_hold_slow = bpeak;
        else peak_hold_slow = 0.9999f * peak_hold_slow + 0.0001f * bpeak;
        const float block_safe = (bitScale - 1.f) / (peak_hold_slow * 32767.f * 1.05f + 1e-4f);
        if (useAGC) {
            float tg = (bitScale * 0.65f) / ((peak_hold + 0.0001f) * 32767.f);
            current_gain_fast = fminf(block_safe,
                                     0.98f * current_gain_fast + 0.02f * tg);
        } else {
            /* Manual mode: gain from slider, clipped to block_safe to prevent
             * int8 overflow. block_safe uses slow peak_hold → nearly constant
             * gain → no gain-step spurs. */
            current_gain_fast = fminf(gainValue.load() * GAIN_SCALE / 32767.f, block_safe);
        }

        /* Noise floor and sferics (lightning): added after the level control, limited to full scale */
        {
            const float g_use = fmaxf(current_gain_fast, fminf(prev_block_gain, block_safe));
            const float lim   = (bitScale - 1.f) / (g_use * 32767.f + 1e-9f);
            live_noise.add(x.data(), DSP_BLOCK, sferics_unit(), lim);
            live_sferics.poll();
            if (live_sferics.active()) live_sferics.add(x.data(), DSP_BLOCK, sferics_unit(), lim);
        }

        /* Upsample basebandRate → targetRate + LUT NCO + int8 output
         *
         * For each baseband sample x[bi]:
         *   a) convert float → int32 ±32767
         *   b) cosine-interpolate n_interp output samples to next sample
         *   c) 7-tap integer FIR
         *   d) LUT NCO mix (upconvert to centerFreq) → real
         *   e) gain + clip → int8
         *
         * Gain is linearly ramped from prev_block_gain to current_gain_fast
         * across the block (piecewise-linear vs. piecewise-constant).
         * This changes the gain signal's harmonic rolloff from 1/n to 1/n²,
         * giving ~17 dB suppression at 1 kHz and ~22 dB at 2 kHz relative
         * to abrupt block-boundary steps at the 152 Hz block rate.
         * Safety cap: ramp start is clamped to block_safe so the peak
         * amplitude never exceeds the computed safe ceiling.                */
        const float gain_ramp_start = fminf(prev_block_gain, block_safe);
        const float gain_ramp_step  = (current_gain_fast - gain_ramp_start)
                                      / (float)(DSP_BLOCK * n_interp);
        float gain_ramp = gain_ramp_start;
        size_t out_pos = 0;
        const bool dither = useDither.load(std::memory_order_relaxed);
        const float inv32767 = 1.f / 32767.f;

        for (size_t bi = 0; bi < DSP_BLOCK; ++bi) {
            lastI = nextI;
            lastQ = nextQ;
            nextI = (int32_t)(x[bi].re * 32767.f);
            nextQ = (int32_t)(x[bi].im * 32767.f);

            for (int k = 0; k < n_interp; ++k) {
                float mu2  = mu2_lut[k];

                int32_t currI = (int32_t)((float)lastI + mu2 * (float)(nextI - lastI));
                int32_t currQ = (int32_t)((float)lastQ + mu2 * (float)(nextQ - lastQ));

                /* FIR: doubled ring buffer, one modulo per output sample */
                i_fir[fir_pos] = i_fir[fir_pos + fir_n] = currI;
                q_fir[fir_pos] = q_fir[fir_pos + fir_n] = currQ;
                const int32_t* iw = i_fir.data() + fir_pos + 1;
                const int32_t* qw = q_fir.data() + fir_pos + 1;
                int32_t acc_i = 0, acc_q = 0;
                for (int t = 0; t < fir_n; ++t) {
                    acc_i += iw[t] * fir_coeffs[t];
                    acc_q += qw[t] * fir_coeffs[t];
                }
                int32_t fI = acc_i >> FIR_SHIFT;
                int32_t fQ = acc_q >> FIR_SHIFT;
                fir_pos = (fir_pos + 1) % fir_n;

                /* Interpolated LUT VCO – eliminates targetRate/LUT_SIZE spur */
                float vc, vs;
                lut_sincos_lerp(vco_phase, &vs, &vc);
                vco_phase += vco_phase_inc;

                float mixed = (float)fI * vc - (float)fQ * vs;
                float hf    = mixed * gain_ramp;
                gain_ramp  += gain_ramp_step;
                /* gain_ramp interpolates prev_block_gain→current_gain_fast;
                 * block_safe cap at ramp start prevents clipping on transients. */

                /* TPDF dither: two uniform ±0.5 LSB summed → triangular ±1 LSB.
                 * Decorrelates quantisation error; prevents structured spurs.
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

        write_ring(out8.data(), out_pos);
        prev_block_gain = current_gain_fast;

        /* Monitoring: baseband IQ, pre-upsampling, interleaved re/im like
         * the IQ file data that showRFdata expects */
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
        }
    }

    teardown_channels();
}

/* ================================================================== */
/* DSP thread entry                                                    */
/* ================================================================== */

void DspWorkerFLMod::run_dsp()
{
    run_modulator();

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

DspFLModHandle dsp_flmod_create()
{
#ifdef _WIN32
    WSADATA wsa; WSAStartup(MAKEWORD(2,2), &wsa);
#endif
    init_lut();
    fprintf(stderr, "[fl2k_fast_mod] *** libdspflmod BUILD %s %s (fast-no-liquid) ***\n",
            __DATE__, __TIME__);
    return new DspWorkerFLMod();
}

void dsp_flmod_destroy(DspFLModHandle h)
{
    if (!h) return;
    dsp_flmod_stop(h);
    auto* w = static_cast<DspWorkerFLMod*>(h);
    /* Detach callbacks first: if a stray native completion still fires in
     * the grace window after dsp_flmod_stop(), it becomes a harmless no-op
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

int dsp_flmod_configure(DspFLModHandle h,
                        float target_rate, float center_freq,
                        float baseband_rate, float gain, int use_agc)
{
    if (!h) return -1;
    auto* w = static_cast<DspWorkerFLMod*>(h);
    w->targetRate   = target_rate;
    w->centerFreq   = center_freq;
    w->basebandRate = (baseband_rate > 0.f) ? baseband_rate : 1'250'000.f;
    w->gainValue.store(gain);
    w->useAGC       = (use_agc != 0);
    return 0;
}

int dsp_flmod_configure_channels(DspFLModHandle        h,
                                  const DspFLModChannel* channels,
                                  int                    n_channels,
                                  float                  audio_rate,
                                  float                  mix_level)
{
    if (!h) return -1;
    auto* w = static_cast<DspWorkerFLMod*>(h);

    w->close_audio_sockets();
    w->audio_cfgs.clear();
    w->audio_rate    = (audio_rate > 0.f) ? audio_rate : 25000.f;
    w->audio_mix_lvl = (mix_level  > 0.f) ? mix_level  : 1.0f;

    if (!channels || n_channels <= 0) return 0;

    w->audio_cfgs.resize(n_channels);
    w->audio_rt.resize(n_channels);

    for (int i = 0; i < n_channels; ++i) {
        DspWorkerFLMod::AudioChanCfg& cfg = w->audio_cfgs[i];
        DspWorkerFLMod::AudioChanRT&  rt  = w->audio_rt[i];

        cfg.freq_hz  = channels[i].freq_hz;
        cfg.bw_hz    = (channels[i].bandwidth_hz > 0.f)
                       ? channels[i].bandwidth_hz : 4500.f;
        cfg.mod_idx  = (channels[i].mod_index > 0.f && channels[i].mod_index <= 1.f)
                       ? channels[i].mod_index : 0.9f;
        strncpy(cfg.name, channels[i].name, 63);
        cfg.name[63] = '\0';
        cfg.udp_port        = channels[i].udp_port;
        cfg.schroeder_phase = channels[i].schroeder_phase;

        rt.active = false; rt.mod_idx = 0.9f; rt.gain = 0.f;
        rt.current_aud = 0.f; rt.aud_phase = 0.0; rt.aud_phase_inc = 0.0;
        rt.nco_phase = 0; rt.nco_phase_inc = 0;
        rt.udp_recv_buf.clear();
        rt.raw_fifo.clear();
        rt.udp_fd = -1;

        int fd = ::socket(AF_INET, SOCK_DGRAM, 0);
        if (fd < 0) {
            fprintf(stderr, "[fl2k_fast_mod] socket() failed ch[%d] '%s': %s\n",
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
            fprintf(stderr, "[fl2k_fast_mod] bind() failed ch[%d] '%s' port %d: %s\n",
                    i, cfg.name, cfg.udp_port, strerror(errno));
            _sock_close(fd);
            continue;
        }
        _sock_set_nonblocking(fd);
        rt.udp_fd = fd;
        fprintf(stderr, "[fl2k_fast_mod] ch[%d] '%s': UDP port %d bound, carrier %.1f Hz\n",
                i, cfg.name, cfg.udp_port, cfg.freq_hz);
    }
    return 0;
}

void dsp_flmod_prefill(DspFLModHandle h, int duration_ms)
{
    if (!h || duration_ms <= 0) return;
    auto* w = static_cast<DspWorkerFLMod*>(h);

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

    float ar = (w->audio_rate > 0.f) ? w->audio_rate : 25000.f;
    for (size_t i = 0; i < w->audio_rt.size(); ++i) {
        auto& rt = w->audio_rt[i];
        if (rt.udp_fd < 0) continue;
        fprintf(stderr, "[fl2k_fast_mod] prefill ch[%zu]: raw_fifo=%zu (%.1f s)\n",
                i, rt.raw_fifo.available(), (float)rt.raw_fifo.available() / ar);
    }
}

void dsp_flmod_set_monitor_cb(DspFLModHandle h, flmod_monitor_cb_t cb, void* ud)
{ if (h) { auto* w=static_cast<DspWorkerFLMod*>(h); w->mon_cb=cb; w->mon_ud=ud; } }

void dsp_flmod_set_finished_cb(DspFLModHandle h, flmod_finished_cb_t cb, void* ud)
{ if (h) { auto* w=static_cast<DspWorkerFLMod*>(h); w->fin_cb=cb; w->fin_ud=ud; } }

void dsp_flmod_set_error_cb(DspFLModHandle h, flmod_error_cb_t cb, void* ud)
{ if (h) { auto* w=static_cast<DspWorkerFLMod*>(h); w->err_cb=cb; w->err_ud=ud; } }

int dsp_flmod_start(DspFLModHandle h)
{
    if (!h) return -1;
    auto* w = static_cast<DspWorkerFLMod*>(h);
    if (w->running.load()) return -1;
    {
        std::lock_guard<std::mutex> lk(w->ring_mtx);
        w->ring_head = w->ring_tail = w->ring_count = 0;
    }
    w->dev_open.store(false);
    w->running.store(true, std::memory_order_release);
    w->fl2k_thr = std::thread(&DspWorkerFLMod::run_fl2k, w);

    for (int ms = 0; ms < 1000; ms += 20) {
        if (w->dev_open.load() || !w->running.load()) break;
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }
    if (!w->running.load()) {
        if (w->fl2k_thr.joinable()) w->fl2k_thr.join();
        return -3;
    }
    w->dsp_thr = std::thread(&DspWorkerFLMod::run_dsp, w);
    return 0;
}

void dsp_flmod_stop(DspFLModHandle h)
{
    if (!h) return;
    auto* w = static_cast<DspWorkerFLMod*>(h);
    w->running.store(false, std::memory_order_release);
    w->ring_not_full.notify_all();
    w->ring_not_empty.notify_all();
    if (w->dsp_thr.joinable())  w->dsp_thr.join();
    if (w->fl2k_thr.joinable()) w->fl2k_thr.join();
}

/* UDP field strength control (LiveControl.h): call after dsp_flmod_configure_channels.
 * port <= 0 switches the control off (all stations stay at gain 1.0).
 * Returns 1 if the receiver is running, 0 otherwise. */
int dsp_flmod_set_control_port(DspFLModHandle h, int port)
{
    if (!h) return 0;
    auto* w = static_cast<DspWorkerFLMod*>(h);
    std::vector<double> freqs;
    for (const auto& c : w->audio_cfgs) freqs.push_back((double)c.freq_hz);
    return w->live_gain.start(port, freqs, "fl2k_fast_mod") ? 1 : 0;
}

/* UDP lightning (sferics, "AMPLITUDE:DURATION_MS", see LiveControl.h): call after
 * dsp_flmod_configure(_channels).  port <= 0 switches it off.  Returns 1 if the receiver runs. */
/* UDP band noise floor (see LiveControl.h): call after dsp_flmod_configure(_channels).
 * port <= 0 switches it off.  Returns 1 if the receiver runs. */
int dsp_flmod_set_noise_port(DspFLModHandle h, int port)
{
    if (!h) return 0;
    auto* w = static_cast<DspWorkerFLMod*>(h);
    return w->live_noise.start(port, (double)w->basebandRate, (double)w->centerFreq, "fl2k_fast_mod") ? 1 : 0;
}

int dsp_flmod_set_sferics_port(DspFLModHandle h, int port)
{
    if (!h) return 0;
    auto* w = static_cast<DspWorkerFLMod*>(h);
    return w->live_sferics.start(port, (double)w->basebandRate, "fl2k_fast_mod") ? 1 : 0;
}

void dsp_flmod_set_gain(DspFLModHandle h, float gain)
{ if (h) static_cast<DspWorkerFLMod*>(h)->gainValue.store(gain); }

void dsp_flmod_set_dither(DspFLModHandle h, int enable)
{ if (h) static_cast<DspWorkerFLMod*>(h)->useDither.store(enable != 0); }

void dsp_flmod_set_pause(DspFLModHandle h, int paused)
{ if (h) static_cast<DspWorkerFLMod*>(h)->paused.store(paused != 0); }

int dsp_flmod_is_running(DspFLModHandle h)
{ return h ? (static_cast<DspWorkerFLMod*>(h)->running.load() ? 1 : 0) : 0; }

int dsp_flmod_check_device()
{
    if (fl2k_get_device_count() == 0) return -1;
    fl2k_dev_t* dev = nullptr;
    int r = fl2k_open(&dev, 0);
    if (r != FL2K_SUCCESS) return -1;
    fl2k_close(dev);
    return 0;
}

/* ================================================================== */
/* Pull-mode API  (STEMLAB TCP streaming, no fl2k device)             */
/* ================================================================== */

int dsp_flmod_pull_init(DspFLModHandle h)
{
    if (!h) return -1;
    auto* w = static_cast<DspWorkerFLMod*>(h);
    w->setup_channels();
    w->pull_peak_hold = 0.1f;
    w->pull_slow_peak = 0.f;
    w->pull_x.clear();
    fprintf(stderr, "[fl2k_fast_mod] pull_init: %zu channel(s) ready  "
            "center=%.0f Hz  bb_rate=%.0f Hz\n",
            w->audio_rt.size(), (double)w->centerFreq, (double)w->basebandRate);
    return 0;
}

/* Synthesise n_complex float32 IQ samples (I,Q interleaved) at basebandRate.
 * Applies the same per-block gain guard as run_modulator(), but outputs
 * normalised float ±1.0 instead of int8 – no upsampling, no fl2k write.
 * Returns n_complex on success, -1 on error.                            */
int dsp_flmod_pull_iq(DspFLModHandle h, float* iq_out, int n_complex)
{
    if (!h || !iq_out || n_complex <= 0) return -1;
    auto* w = static_cast<DspWorkerFLMod*>(h);

    if ((int)w->pull_x.size() < n_complex)
        w->pull_x.assign(n_complex, IQf{0.f, 0.f});

    std::fill(w->pull_x.begin(), w->pull_x.begin() + n_complex, IQf{0.f, 0.f});
    const bool use_ref = w->live_gain.needs_reference();
    if (use_ref) {
        if ((int)w->pull_xref.size() < n_complex) w->pull_xref.assign(n_complex, IQf{0.f, 0.f});
        std::fill(w->pull_xref.begin(), w->pull_xref.begin() + n_complex, IQf{0.f, 0.f});
    }
    if (!w->audio_rt.empty())
        w->mix_audio_block_fast(w->pull_x.data(), (size_t)n_complex,
                                use_ref ? w->pull_xref.data() : nullptr);

    /* Peak tracking + per-block clip guard (mirrors run_modulator logic) */
    float bpeak = 0.0001f;
    for (int i = 0; i < n_complex; ++i) {
        float m = sqrtf(w->pull_x[i].re * w->pull_x[i].re
                      + w->pull_x[i].im * w->pull_x[i].im);
        if (m > bpeak) bpeak = m;
    }
    /* AGC level: from the signal without field strength control (absolute levels) */
    float bpeak_agc = bpeak;
    if (use_ref) {
        bpeak_agc = 0.0001f;
        for (int i = 0; i < n_complex; ++i) {
            float m = sqrtf(w->pull_xref[i].re * w->pull_xref[i].re
                          + w->pull_xref[i].im * w->pull_xref[i].im);
            if (m > bpeak_agc) bpeak_agc = m;
        }
    }
    w->pull_peak_hold = 0.95f * w->pull_peak_hold + 0.05f * bpeak_agc;

    float g;
    if (w->useAGC) {
        g = 0.65f / (w->pull_peak_hold + 0.0001f);
    } else {
        g = w->gainValue.load();
    }
    /* Prevent output from ever exceeding ±1.0.
     * The clip guard remembers the peak (instant attack, ~60 s release, like
     * peak_hold_slow in run_modulator()).  A pure per-block guard would rescale
     * ALL stations whenever one station is lowered over UDP, i.e. the field
     * strength of the other stations would change, too. */
    {
        const float rel = expf(-(float)n_complex / (w->basebandRate * 60.f));
        w->pull_slow_peak = fmaxf(bpeak, w->pull_slow_peak * rel);
    }
    const float block_safe = 1.0f / (w->pull_slow_peak * 1.05f + 1e-4f);
    g = fminf(g, block_safe);

    /* Noise floor and sferics (lightning): added after the level control, limited to full scale
     * (|out| <= 1) */
    {
        const float lim = 1.0f / (g + 1e-9f);
        w->live_noise.add(w->pull_x.data(), (size_t)n_complex, w->sferics_unit(), lim);
        w->live_sferics.poll();
        if (w->live_sferics.active())
            w->live_sferics.add(w->pull_x.data(), (size_t)n_complex, w->sferics_unit(), lim);
    }

    for (int k = 0; k < n_complex; ++k) {
        iq_out[2*k]   = g * w->pull_x[k].re;
        iq_out[2*k+1] = g * w->pull_x[k].im;
    }
    return n_complex;
}

void dsp_flmod_pull_stop(DspFLModHandle h)
{
    if (!h) return;
    auto* w = static_cast<DspWorkerFLMod*>(h);
    w->teardown_channels();
    w->pull_x.clear();
    w->pull_x.shrink_to_fit();
    fprintf(stderr, "[fl2k_fast_mod] pull_stop: channels torn down\n");
}
