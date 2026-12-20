/*
 * LiveControl.h  -  UDP field strength control of the live stations (AMWaveSynth protocol)
 *
 * Header-only, shared by the DSP engines libdspflmod, libdspfl2k and libdspadlm.
 * The engines mix all audio carriers (live stations) in a COMPLEX baseband.  Both output
 * variants are derived from that one baseband, so a single implementation covers them:
 *
 *   real RF output   (FL2K, smisdr_raw: baseband -> LUT NCO -> real samples)
 *   complex I/Q out  (STEMlab, smisdr_iq: baseband is delivered as I/Q)
 *
 * Protocol (same as AMWaveSynthPropagationSimulator / COHI-Player-Universal):
 *   one ASCII datagram per command   "FREQ_HZ:GAIN"      e.g.  "603000:0.35"
 *   FREQ_HZ  carrier frequency of the station in Hz as in the station list (tolerance < 1 Hz)
 *   GAIN     1.0 = unchanged (start value), 0 = station silent; negative values count as 0,
 *            values above LIVE_GAIN_MAX are limited; NaN / inf / malformed datagrams are ignored
 *   Frequencies which match no station are ignored.  The gain scales carrier AND modulation of
 *   the station together (= field strength).
 *
 * Thread model: one receiver thread writes std::atomic<float> targets; the DSP thread reads them
 * once per block and ramps linearly from the previous to the new value over that block, so a
 * command never produces a click (the COHI-Player applies the value as a step).
 *
 * The receiver thread is stopped by stop() / the destructor; start() may be called again.
 *
 * LiveNoise (third class, own UDP port, default 8890) is the band noise floor in the AMWaveSynth
 * protocol:  "SNR_DB[:BW_KHZ[:TILT]]"  or  "off".  SNR_DB = carrier to noise ratio of an unmodulated
 * station carrier at gain 1.0 within the reference bandwidth BW_KHZ (default 9); >= 100 = off,
 * limited to -20.  The noise is white (Gaussian approximation) over the whole generated band.
 * TILT 0 = white (default), 1 = ITU-R P.372 man-made noise: power density ~ f^-2.77 modelled
 * as two one-pole low passes at 150 kHz / 400 kHz on the ABSOLUTE RF frequency, SNR is valid at
 * 1 MHz.  Complex baseband (all I/Q outputs and the IQ-file modes): complex FIR around the LO;
 * real output signal (ADALM audio-only mode): the two one-pole filters directly.
 * Like the sferics it is added after the level control and limited to full scale, and it is
 * not scaled by the field strength of the stations.
 *
 * LiveSferics (second class, own UDP port, default 8889) simulates lightning (sferics) in the
 * AMWaveSynth protocol:  one ASCII datagram  "AMPLITUDE:DURATION_MS"   e.g. "800:12.5".
 * A flash is a noise burst with an exponentially decaying envelope (fall to 1 % after DURATION_MS).
 * AMPLITUDE/128 = peak value of the noise relative to a carrier of a station at gain 1.0, the
 * same definition as in the COHI-Player.  The burst is complex noise (I and Q independent), so the
 * real RF output and the complex I/Q output get the same noise level per component.  It is NOT
 * scaled by the field strength of the stations (like in the player) and does not take part in the
 * level control of the engine (AGC / clip guard): it is added after that and limited to full scale.
 * AMPLITUDE <= 0, NaN / inf, DURATION_MS < 0 and malformed datagrams are ignored,
 * AMPLITUDE is limited to 1e6.  A new flash replaces a running one.
 */
#pragma once

#include <atomic>
#include <thread>
#include <vector>
#include <memory>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <cstring>
#include <algorithm>

#ifdef _WIN32
#  ifndef WIN32_LEAN_AND_MEAN
#    define WIN32_LEAN_AND_MEAN
#  endif
#  include <winsock2.h>
#  include <ws2tcpip.h>
#else
#  include <sys/types.h>
#  include <sys/socket.h>
#  include <sys/select.h>
#  include <netinet/in.h>
#  include <arpa/inet.h>
#  include <unistd.h>
#endif

#ifndef M_PI
#  define M_PI 3.14159265358979323846
#endif

#ifndef LIVE_GAIN_MAX
#  define LIVE_GAIN_MAX 16.0f      /* +24 dB: protection against typing errors / overflow */
#endif

/* ---- helpers shared by the receivers ------------------------------------------------------ */

namespace live_udp {

/* The engines are built with -ffast-math: std::isfinite() may be optimised away there,
 * so NaN / inf are recognised by the exponent bits of the IEEE-754 double. */
inline bool finite_bits(double v) {
    uint64_t b;
    std::memcpy(&b, &v, sizeof(b));
    return ((b >> 52) & 0x7FFu) != 0x7FFu;
}

inline void close_fd(int fd) {
#ifdef _WIN32
    closesocket(static_cast<SOCKET>(fd));
#else
    ::close(fd);
#endif
}

/* UDP socket (all interfaces) + receiver thread; calls handler(text) for every datagram. */
class Listener {
public:
    ~Listener() { stop(); }

    template <class Handler>
    bool start(int port, const char* tag, Handler handler) {
        stop();
        if (port <= 0) return false;
        int fd = (int)::socket(AF_INET, SOCK_DGRAM, 0);
        if (fd < 0) {
            std::fprintf(stderr, "[%s] UDP port %d: socket() failed\n", tag, port);
            return false;
        }
        int one = 1;
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, reinterpret_cast<const char*>(&one), sizeof(one));
        struct sockaddr_in addr;
        std::memset(&addr, 0, sizeof(addr));
        addr.sin_family      = AF_INET;
        addr.sin_port        = htons(static_cast<uint16_t>(port));
        addr.sin_addr.s_addr = htonl(INADDR_ANY);
        if (::bind(fd, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) != 0) {
            std::fprintf(stderr, "[%s] UDP port %d: bind() failed - remote control not available\n",
                         tag, port);
            close_fd(fd);
            return false;
        }
        fd_ = fd;
        stop_.store(false, std::memory_order_release);
        thr_ = std::thread([this, handler]() mutable { loop(handler); });
        return true;
    }

    void stop() {
        stop_.store(true, std::memory_order_release);
        if (thr_.joinable()) thr_.join();
        if (fd_ >= 0) { close_fd(fd_); fd_ = -1; }
    }

    bool running() const { return fd_ >= 0 && thr_.joinable(); }

private:
    template <class Handler>
    void loop(Handler& handler) {
        char buf[256];
        while (!stop_.load(std::memory_order_acquire)) {
            fd_set rf;
            FD_ZERO(&rf);
            FD_SET(static_cast<unsigned>(fd_), &rf);
            struct timeval tv; tv.tv_sec = 0; tv.tv_usec = 100000;     /* 100 ms: stop() reacts quickly */
            int r = ::select(fd_ + 1, &rf, nullptr, nullptr, &tv);
            if (r <= 0) continue;
            int n = (int)::recv(fd_, buf, sizeof(buf) - 1, 0);
            if (n <= 0) continue;
            buf[n] = '\0';
            handler(static_cast<const char*>(buf));
        }
    }

    int               fd_ = -1;
    std::atomic<bool> stop_{false};
    std::thread       thr_;
};

/* skip trailing white space; true if the text ends there */
inline bool only_blank(const char* p) {
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') ++p;
    return *p == '\0';
}

/* "off" (any case), nothing but white space behind it */
inline bool is_off(const char* s) {
    return (s[0] == 'o' || s[0] == 'O') && (s[1] == 'f' || s[1] == 'F') &&
           (s[2] == 'f' || s[2] == 'F') && only_blank(s + 3);
}

/* "A:B" -> true if well formed (both numbers, nothing else) */
inline bool parse_pair(const char* s, double& a, double& b) {
    char* end = nullptr;
    a = std::strtod(s, &end);
    if (end == s || *end != ':') return false;
    const char* p = end + 1;
    b = std::strtod(p, &end);
    if (end == p) return false;
    return only_blank(end);
}

}  // namespace live_udp

/* ======================================================================================== */

class LiveGainControl {
public:
    LiveGainControl() = default;
    ~LiveGainControl() { stop(); }
    LiveGainControl(const LiveGainControl&) = delete;
    LiveGainControl& operator=(const LiveGainControl&) = delete;

    /* Define the stations (carrier frequencies in Hz, in channel order); all gains = 1.0.
     * Not while the receiver thread is running (stop() first; start() does it itself). */
    void set_channels(const std::vector<double>& freqs) {
        freq_ = freqs;
        n_    = freqs.size();
        tgt_.reset(n_ ? new std::atomic<float>[n_] : nullptr);
        for (size_t i = 0; i < n_; ++i) tgt_[i].store(1.0f, std::memory_order_relaxed);
        cur_.assign(n_, 1.0f);
    }

    /* Stations + UDP receiver on `port` (all interfaces).  port <= 0: no receiver, gains stay 1.0.
     * Returns true if the receiver runs. */
    bool start(int port, const std::vector<double>& freqs, const char* tag) {
        stop();
        set_channels(freqs);
        tag_ = tag ? tag : "live_control";
        if (port <= 0 || n_ == 0) return false;
        if (!udp_.start(port, tag_, [this](const char* text) { on_datagram(text); })) return false;
        std::fprintf(stderr, "[%s] control port UDP %d ready (format FREQ_HZ:GAIN), %zu station(s)\n",
                     tag_, port, n_);
        return true;
    }

    void stop() { udp_.stop(); }

    size_t size() const { return n_; }
    bool   running() const { return udp_.running(); }

    /* ---- DSP thread only ------------------------------------------------------------------ */

    /* True if any station is (or is about to be) not at gain 1.0.  Then the engine also builds
     * the reference signal without field strength control for its AGC (see below). */
    bool needs_reference() const {
        for (size_t i = 0; i < n_; ++i)
            if (cur_[i] != 1.0f || tgt_[i].load(std::memory_order_relaxed) != 1.0f) return true;
        return false;
    }

    /* Gain ramp of station i for a block of n samples: g(k) = g0 + k * step.  Call exactly once
     * per block and active station. */
    void block_ramp(size_t i, size_t n, float& g0, float& step) {
        if (i >= n_ || n == 0) { g0 = 1.0f; step = 0.0f; return; }
        const float t = tgt_[i].load(std::memory_order_relaxed);
        g0   = cur_[i];
        step = (t - g0) / static_cast<float>(n);
        cur_[i] = t;
    }

    /* current target of station i (for tests / diagnostics) */
    float target(size_t i) const {
        return i < n_ ? tgt_[i].load(std::memory_order_relaxed) : 1.0f;
    }

private:
    void on_datagram(const char* text) {
        double freq = 0.0, gain = 0.0;
        if (!live_udp::parse_pair(text, freq, gain) ||
            !live_udp::finite_bits(freq) || !live_udp::finite_bits(gain)) return;
        if (gain < 0.0) gain = 0.0;
        if (gain > LIVE_GAIN_MAX) gain = LIVE_GAIN_MAX;

        /* carrier frequencies are float in the engines: allow their resolution */
        const double tol = std::max(1.0, std::fabs(freq) * 1.2e-7);
        for (size_t i = 0; i < n_; ++i) {
            if (std::fabs(freq_[i] - freq) < tol) {
                tgt_[i].store(static_cast<float>(gain), std::memory_order_relaxed);
                if (logged_ < 3) {
                    std::fprintf(stderr, "[%s] control command: %.0f Hz -> gain %.3f\n",
                                 tag_, freq_[i], gain);
                    ++logged_;
                }
                return;
            }
        }
        if (unmatched_ < 3) {
            std::fprintf(stderr, "[%s] control command for %.0f Hz ignored: no such station\n",
                         tag_, freq);
            ++unmatched_;
        }
    }

    std::vector<double>                    freq_;
    std::unique_ptr<std::atomic<float>[]>  tgt_;
    std::vector<float>                     cur_;      /* DSP thread only */
    size_t                                 n_    = 0;
    const char*                            tag_  = "live_control";
    int                                    logged_ = 0, unmatched_ = 0;   /* receiver thread only */
    live_udp::Listener                     udp_;
};

/* ======================================================================================== */

#ifndef LIVE_SFERICS_AMP_MAX
#  define LIVE_SFERICS_AMP_MAX 1.0e6      /* as in the COHI-Player: protection against overflow */
#endif

class LiveSferics {
public:
    LiveSferics() = default;
    ~LiveSferics() { stop(); }
    LiveSferics(const LiveSferics&) = delete;
    LiveSferics& operator=(const LiveSferics&) = delete;

    /* UDP receiver on `port` (all interfaces); port <= 0: off.  `rate` = sample rate of the mixer
     * (the envelope is evaluated per sample); may be changed later with set_rate().
     * Returns true if the receiver runs. */
    bool start(int port, double rate, const char* tag) {
        stop();
        tag_ = tag ? tag : "sferics";
        set_rate(rate);
        if (port <= 0) return false;
        pending_amp_.store(0.0f, std::memory_order_relaxed);
        if (!udp_.start(port, tag_, [this](const char* text) { on_datagram(text); })) return false;
        std::fprintf(stderr, "[%s] sferics port UDP %d ready (format AMPLITUDE:DURATION_MS)\n", tag_, port);
        return true;
    }

    void stop() { udp_.stop(); }
    bool running() const { return udp_.running(); }

    /* sample rate of the mixer (DSP thread, or while no mixing runs) */
    void set_rate(double rate) { rate_ = rate > 1.0 ? rate : 1.0; }

    /* ---- DSP thread only ------------------------------------------------------------------ */

    /* Once per block: take over a new flash. */
    void poll() {
        const float trig = pending_amp_.load(std::memory_order_acquire);
        if (trig > 0.0f) {
            const double ms = pending_ms_.load(std::memory_order_relaxed);
            const double total_samples = ms / 1000.0 * rate_;
            decay_ = static_cast<float>(std::exp(-4.60517 / (total_samples + 1.0)));
            amp_   = trig;
            env_   = 1.0f;
            pending_amp_.store(0.0f, std::memory_order_relaxed);
        }
    }

    bool active() const { return env_ > 0.0f; }

    /* Add the burst to n samples of x (complex noise, I and Q independent; real_only: only the real
     * part is used by the engine and clamped).  `unit` = amplitude of a station carrier with gain 1.0
     * in the signal.  `lim` = largest magnitude the signal may have at this point, i.e. full scale
     * of the output divided by the gain the engine applies afterwards: the engines call this AFTER
     * their level control (AGC, clip guard) has been computed from the signal without the burst,
     * so a flash neither ducks the stations for a minute nor overflows the output - it is limited
     * to full scale like in the COHI-Player.  Sample type T needs the members re and im. */
    template <class T>
    void add(T* x, size_t n, float unit, float lim, bool real_only = false) {
        const float scale = amp_ * (1.0f / 128.0f) * unit;
        for (size_t k = 0; k < n && env_ > 0.0f; ++k) {
            const float b  = env_ * scale;
            x[k].re += noise() * b;
            x[k].im += noise() * b;
            if (real_only) {
                if (x[k].re >  lim) x[k].re =  lim;
                if (x[k].re < -lim) x[k].re = -lim;
            } else {
                const float m2 = x[k].re * x[k].re + x[k].im * x[k].im;
                if (m2 > lim * lim) {
                    const float f = lim / sqrtf(m2);
                    x[k].re *= f;  x[k].im *= f;
                }
            }
            env_ *= decay_;
            if (env_ < 3e-4f) env_ = 0.0f;
        }
    }

private:
    void on_datagram(const char* text) {
        double amp = 0.0, ms = 0.0;
        if (!live_udp::parse_pair(text, amp, ms)) return;
        if (!live_udp::finite_bits(amp) || !live_udp::finite_bits(ms) || amp <= 0.0 || ms < 0.0) return;
        if (amp > LIVE_SFERICS_AMP_MAX) amp = LIVE_SFERICS_AMP_MAX;
        pending_ms_.store(ms, std::memory_order_relaxed);
        pending_amp_.store(static_cast<float>(amp), std::memory_order_release);   /* written last = "go" */
        if (logged_ < 3) {
            std::fprintf(stderr, "[%s] sferics: amplitude %.1f, duration %.1f ms\n", tag_, amp, ms);
            ++logged_;
        }
    }

    /* uniform -1..1 (Xorshift32) */
    float noise() {
        prng_ ^= prng_ << 13;
        prng_ ^= prng_ >> 17;
        prng_ ^= prng_ << 5;
        return (static_cast<float>(prng_ & 0xFFFF) - 32768.0f) * (1.0f / 32768.0f);
    }

    std::atomic<float>   pending_amp_{0.0f};
    std::atomic<double>  pending_ms_{0.0};
    double               rate_  = 1.0e6;
    float                env_   = 0.0f, amp_ = 0.0f, decay_ = 0.0f;   /* DSP thread only */
    uint32_t             prng_  = 2463534242u;
    const char*          tag_   = "sferics";
    int                  logged_ = 0;                                  /* receiver thread only */
    live_udp::Listener   udp_;
};

/* ======================================================================================== */

class LiveNoise {
public:
    LiveNoise() = default;
    ~LiveNoise() { stop(); }
    LiveNoise(const LiveNoise&) = delete;
    LiveNoise& operator=(const LiveNoise&) = delete;

    /* UDP receiver on `port` (all interfaces); port <= 0: off.  `rate` = sample rate of the mixer,
     * `lo` = absolute RF frequency of the baseband centre in Hz (0 for a real signal that is
     * generated directly on the RF frequency).  Both may be changed with set_rate_lo().
     * Returns true if the receiver runs. */
    bool start(int port, double rate, double lo, const char* tag) {
        stop();
        tag_ = tag ? tag : "noise";
        set_rate_lo(rate, lo);
        pend_snr_.store(1000.0, std::memory_order_relaxed);
        gen_.fetch_add(1, std::memory_order_release);              /* = off */
        if (port <= 0) return false;
        if (!udp_.start(port, tag_, [this](const char* text) { on_datagram(text); })) return false;
        std::fprintf(stderr, "[%s] noise port UDP %d ready (format SNR_DB[:BW_KHZ[:TILT 0|1]] or off)\n",
                     tag_, port);
        return true;
    }

    void stop() { udp_.stop(); }
    bool running() const { return udp_.running(); }

    /* mixer rate / LO (DSP thread, or while no mixing runs) */
    void set_rate_lo(double rate, double lo) { rate_ = rate > 1.0 ? rate : 1.0; lo_ = lo; }

    /* ---- DSP thread only ------------------------------------------------------------------ */

    /* Add the noise to n samples of x.  `unit` = amplitude of a station carrier with gain 1.0 in the
     * signal, `lim` = largest magnitude allowed at this point (see LiveSferics::add).  real_only:
     * the engine uses only the real part of x (real signal on the RF frequency).  Sample type T needs
     * the members re and im. */
    template <class T>
    void add(T* x, size_t n, float unit, float lim, bool real_only = false) {
        if (gen_.load(std::memory_order_acquire) == 0 && !enabled_) return;     /* never commanded */
        refresh(real_only);
        if (!enabled_ || unit <= 0.0f) return;
        const float sig = factor_ * unit;
        for (size_t k = 0; k < n; ++k) {
            if (real_only) {
                float v = shape(gauss() * sig);
                float r = x[k].re + v;
                x[k].re = r > lim ? lim : (r < -lim ? -lim : r);
            } else {
                float wi, wq;
                next(wi, wq);
                x[k].re += wi * sig;
                x[k].im += wq * sig;
                const float m2 = x[k].re * x[k].re + x[k].im * x[k].im;
                if (m2 > lim * lim) {
                    const float f = lim / sqrtf(m2);
                    x[k].re *= f;  x[k].im *= f;
                }
            }
        }
    }

    /* Test / diagnostic: current noise factor (sigma per component relative to carrier 1.0) */
    float factor() const { return enabled_ ? factor_ : 0.0f; }

    /* number of taps of the complex tilt FIR (odd; more = more exact, more CPU) */
    static constexpr int TAPS = 17;

private:
    static constexpr double FC1_HZ = 150000.0, FC2_HZ = 400000.0, REF_HZ = 1000000.0;
    static constexpr int    MASK   = 31;        /* history ring, >= TAPS, 2^n - 1 */

    /* power density of the model (f = absolute RF frequency), normalised to 1 MHz */
    static double shape_db(double f) {
        auto h2 = [](double x) {
            return 1.0 / ((1.0 + (x / FC1_HZ) * (x / FC1_HZ)) * (1.0 + (x / FC2_HZ) * (x / FC2_HZ)));
        };
        return h2(std::fabs(f)) / h2(REF_HZ);
    }

    /* |H(f)|^2 of the digital one-pole low pass y += a*(x-y) at the sample rate fs */
    static double onepole_h2(double a, double f, double fs) {
        const double b = 1.0 - a, w = 2.0 * M_PI * f / fs;
        return (a * a) / (1.0 + b * b - 2.0 * b * std::cos(w));
    }

    /* complex FIR: magnitude sqrt(g(lo + f_bb)) over the baseband -fs/2..fs/2, linear phase,
     * Hamming window (frequency sampling design) */
    void design(double lo, double fs) {
        const int K = 512, N = TAPS;
        const double c = 0.5 * (N - 1);
        std::vector<double> mag(K);
        for (int k = 0; k < K; ++k)
            mag[k] = std::sqrt(shape_db(lo + (k - K / 2) * fs / K));
        for (int n = 0; n < N; ++n) {
            double re = 0.0, im = 0.0;
            for (int k = 0; k < K; ++k) {
                const double ph = 2.0 * M_PI * (k - K / 2) * (n - c) / K;
                re += mag[k] * std::cos(ph);
                im += mag[k] * std::sin(ph);
            }
            const double w = 0.54 - 0.46 * std::cos(2.0 * M_PI * n / (N - 1));
            tap_re_[n] = static_cast<float>(w * re / K);
            tap_im_[n] = static_cast<float>(w * im / K);
        }
    }

    /* take over a new command or a changed rate / LO / signal type */
    void refresh(bool real_only) {
        const uint32_t g = gen_.load(std::memory_order_acquire);
        if (g == seen_gen_ && rate_ == c_rate_ && lo_ == c_lo_ && real_only == c_real_) return;
        seen_gen_ = g; c_rate_ = rate_; c_lo_ = lo_; c_real_ = real_only;

        double snr = pend_snr_.load(std::memory_order_relaxed);
        double bw  = pend_bw_.load(std::memory_order_relaxed);
        tilt_      = pend_tilt_.load(std::memory_order_relaxed) != 0;
        enabled_   = snr < 100.0;
        if (!enabled_) { tilt_ = false; return; }
        if (snr < -20.0) snr = -20.0;
        if (bw < 0.1) bw = 0.1;

        /* white noise over the mixer bandwidth -> power in bw_khz taken out
         * (complex baseband sigma(I) = sigma(Q) = sqrt(fs/(2 bw)), real signal sqrt(fs/(4 bw))) */
        double f = std::sqrt(rate_ / ((real_only ? 4.0 : 2.0) * bw * 1000.0)) * std::pow(10.0, -snr / 20.0);
        if (tilt_) {
            if (real_only) {
                double a1 = 1.0 - std::exp(-2.0 * M_PI * FC1_HZ / rate_);
                double a2 = 1.0 - std::exp(-2.0 * M_PI * FC2_HZ / rate_);
                a1_ = static_cast<float>(std::min(1.0, std::max(1e-6, a1)));
                a2_ = static_cast<float>(std::min(1.0, std::max(1e-6, a2)));
                const double ref = std::min(REF_HZ, 0.45 * rate_);
                f /= std::sqrt(onepole_h2(a1_, ref, rate_) * onepole_h2(a2_, ref, rate_));
                s1_ = s2_ = 0.0f;
            } else {
                design(lo_, rate_);                   /* normalisation (g(1 MHz) = 1) is in the design */
            }
        }
        factor_ = static_cast<float>(f);
        if (!logged_) {
            std::fprintf(stderr, "[%s] first noise command: SNR %.1f dB in %.1f kHz (%s)\n", tag_, snr, bw,
                         tilt_ ? "P.372 tilt, SNR at 1 MHz" : "white");
            logged_ = true;
        }
    }

    /* real signal: tilt = two cascaded one-pole low passes */
    float shape(float x) {
        if (!tilt_) return x;
        s1_ += a1_ * (x - s1_);
        s2_ += a2_ * (s1_ - s2_);
        return s2_;
    }

    /* complex noise value, sigma 1 per component (white), tilted: FIR */
    void next(float& i_out, float& q_out) {
        const float wi = gauss(), wq = gauss();
        if (!tilt_) { i_out = wi; q_out = wq; return; }
        hpos_ = (hpos_ + 1) & MASK;
        h_re_[hpos_] = wi;
        h_im_[hpos_] = wq;
        float yr = 0.0f, yi = 0.0f;
        for (int n = 0; n < TAPS; ++n) {
            const unsigned idx = (hpos_ - n) & MASK;
            yr += tap_re_[n] * h_re_[idx] - tap_im_[n] * h_im_[idx];
            yi += tap_re_[n] * h_im_[idx] + tap_im_[n] * h_re_[idx];
        }
        i_out = yr;  q_out = yi;
    }

    /* normal distributed (sigma 1): sum of 4 uniform bytes of a Xorshift32 (sigma of the sum 147.8, mean 510) */
    float gauss() {
        prng_ ^= prng_ << 13;
        prng_ ^= prng_ >> 17;
        prng_ ^= prng_ << 5;
        int32_t s = static_cast<int32_t>(prng_ & 0xFF) + static_cast<int32_t>((prng_ >> 8) & 0xFF)
                  + static_cast<int32_t>((prng_ >> 16) & 0xFF) + static_cast<int32_t>(prng_ >> 24);
        return static_cast<float>(s - 510) * (1.0f / 147.8f);
    }

    void on_datagram(const char* text) {
        while (*text == ' ' || *text == '\t') ++text;
        if (live_udp::is_off(text)) {
            pend_snr_.store(1000.0, std::memory_order_relaxed);
            gen_.fetch_add(1, std::memory_order_release);
            std::fprintf(stderr, "[%s] noise floor off\n", tag_);
            return;
        }
        double v[3] = {0.0, 9.0, 0.0};
        int cnt = 0;
        const char* p = text;
        for (;;) {
            char* end = nullptr;
            const double x = std::strtod(p, &end);
            if (end == p || !live_udp::finite_bits(x)) return;           /* malformed -> ignore */
            v[cnt++] = x;
            if (*end == ':' && cnt < 3) { p = end + 1; continue; }
            if (!live_udp::only_blank(end)) return;
            break;
        }
        pend_snr_.store(v[0], std::memory_order_relaxed);
        pend_bw_.store(v[1], std::memory_order_relaxed);
        pend_tilt_.store((cnt >= 3 && v[2] > 0.5) ? 1 : 0, std::memory_order_relaxed);
        gen_.fetch_add(1, std::memory_order_release);                    /* written last = "go" */
    }

    std::atomic<double>   pend_snr_{1000.0}, pend_bw_{9.0};
    std::atomic<int>      pend_tilt_{0};
    std::atomic<uint32_t> gen_{0};
    double      rate_ = 1.0e6, lo_ = 0.0;
    /* DSP thread only */
    uint32_t    seen_gen_ = 0;
    double      c_rate_ = -1.0, c_lo_ = -1.0;
    bool        c_real_ = false, enabled_ = false, tilt_ = false, logged_ = false;
    float       factor_ = 0.0f, a1_ = 1.0f, a2_ = 1.0f, s1_ = 0.0f, s2_ = 0.0f;
    float       tap_re_[TAPS] = {}, tap_im_[TAPS] = {};
    float       h_re_[MASK + 1] = {}, h_im_[MASK + 1] = {};
    unsigned    hpos_ = 0;
    uint32_t    prng_ = 0x9E3779B9u;
    const char* tag_ = "noise";
    live_udp::Listener udp_;
};
