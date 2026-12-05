/* plutoddc: five narrow I/Q channels from one AD9361 capture, recorded to files.
 *
 * Runs on the PlutoSky R2 (Zynq 7020, two Cortex-A9 cores, Linux, stock
 * Pluto firmware). The radio is set by radio_setup.sh: RX LO 136.25 MHz,
 * 16.25 MSPS, both integer settings of the 40 MHz reference. Behind a
 * 125 MHz upconverter the five tones sit at exact fractions of the sample
 * rate:
 *
 *   wwv5   130.000000 MHz   -5/13
 *   wwv10  135.000000 MHz   -1/13
 *   b30    135.125000 MHz   -9/130
 *   wwv15  140.000000 MHz   +3/13
 *   b17    143.095238 MHz   +115/273     (125 + 10*76/42 MHz)
 *
 * Two threads share the work, one per core:
 *
 *   capture  takes the blocks of 12-bit samples from the kernel and rounds
 *            them to 8 bits, I and Q apart. Each hop of 65 samples becomes
 *            a row of 5 x 13 samples, each 13 padded to 16, so that every
 *            vector the dsp thread loads is aligned;
 *   dsp      stage 1 and stage 2, below.
 *
 * Stage 1 (NEON, 8-bit samples, 8-bit window) decimates by 65 to 250 kSPS
 * with a window of 4 x 65 samples. With x0..x3 the four pieces of the
 * samples under the window and w0..w3 the pieces of the window, it forms
 *
 *   s = w0 x0 + w1 x1 + w2 x2 + w3 x3      (the window folded modulo 65)
 *   g = w0 x0 - w1 x1 + w2 x2 - w3 x3      (the same with alternating sign)
 *
 * as 16-bit integers. s folded modulo 13 gives the three WWV tones (bins
 * -5, -1, 3 of a 13-point transform). g gives b30 (-9/130, a 65-point
 * product) and, folded modulo 13 with alternating sign, the bin 11/26. b17
 * lies fs/546 = 29.762 kHz below that bin; it is turned to zero at 250 kSPS
 * and stage 2 flattens the bin's response across it.
 *
 * Stage 2 (NEON, float) is one FIR per channel, to 50 kSPS (beacons) or
 * 10 kSPS (WWV). Every filter is symmetric (b17: conjugate-symmetric), so
 * every delay is constant.
 *
 * The local oscillator of every channel is exp(-j 2 pi f n), n counted from
 * the first sample of the capture, so the channels are phase- and
 * sample-aligned with each other.
 *
 * Build: see build.sh. No libraries beyond libc. Needs NEON (ARMv7 or
 * arm64, so it also runs on an Apple-silicon Mac for check_ddc.py).
 */
#define _GNU_SOURCE
#include <arm_neon.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

#include "filters.h"

#define FS_HZ 16250000.0
#define LO_HZ 136250000.0
#define UPCONVERTER_HZ 125000000.0
#define D1 65
#define L1 260
#define PRE_ROWS 3                    /* rows of the previous slab ahead of a slab */
#define MAX_HOPS 4096
#define BATCH 256                     /* hops of stage 1 between runs of stage 2 */
#define NSLAB 4
#define NCH 5

#if STAGE1_LEN != L1 || ROW != 80
#error "stage 1 tables"
#endif

enum { WWV5, WWV10, WWV15, B30, B17 };

struct channel {
    const char *name;
    long num, den;          /* NCO frequency = num/den of the sample rate */
    double rf_hz;           /* nominal frequency at the antenna */
    int beacon;
    /* stage 2 */
    float *hr, *hi;         /* taps, scaled to file units, padded with zeros; hi only for b17 */
    int taps, taps8, d2;
    float *sr, *si;
    int fill, pos, cap;
    /* output */
    int16_t *out;
    int out_n, out_cap;
    uint64_t n_out;         /* output samples made */
    uint64_t clips;
    double power;           /* sum |y|^2 in file units since the last hand-over */
    uint64_t power_n;
};

static struct channel ch[NCH] = {
    [WWV5]  = {.name = "wwv5",  .num = -5,  .den = 13,  .rf_hz = 5e6},
    [WWV10] = {.name = "wwv10", .num = -1,  .den = 13,  .rf_hz = 10e6},
    [WWV15] = {.name = "wwv15", .num = 3,   .den = 13,  .rf_hz = 15e6},
    [B30]   = {.name = "b30",   .num = -9,  .den = 130, .rf_hz = 10.125e6,   .beacon = 1},
    [B17]   = {.name = "b17",   .num = 115, .den = 273, .rf_hz = 380e6 / 21, .beacon = 1},
};

/* ---- output queue and writer thread --------------------------------- */

struct item {
    struct item *next;
    int c, n;               /* channel, complex samples */
    int16_t data[];
};

static pthread_mutex_t q_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t q_cv = PTHREAD_COND_INITIALIZER;
static struct item *q_head, *q_tail;
static size_t q_bytes, q_bytes_max;
static volatile int stop_flag, fatal_flag;
static const char *fatal_why = "";

static char run_dir[512];
static int file_seconds = 3600;
static double gain = 16.0;          /* file value per 12-bit ADC count */
static int no_files;

static void fatal(const char *why)
{
    if (!fatal_flag) {
        fatal_why = why;
        fatal_flag = 1;
    }
    stop_flag = 1;
    pthread_cond_broadcast(&q_cv);
}

static void push(int c, const int16_t *data, int n)
{
    struct item *it = malloc(sizeof *it + (size_t)n * 4);
    if (!it) { fatal("out of memory"); return; }
    it->next = NULL; it->c = c; it->n = n;
    memcpy(it->data, data, (size_t)n * 4);
    pthread_mutex_lock(&q_mu);
    if (q_tail) q_tail->next = it; else q_head = it;
    q_tail = it;
    q_bytes += (size_t)n * 4;
    if (q_bytes > q_bytes_max) q_bytes_max = q_bytes;
    pthread_cond_signal(&q_cv);
    pthread_mutex_unlock(&q_mu);
    if (q_bytes > (size_t)96 << 20) fatal("storage too slow: 96 MB waiting to be written");
}

static FILE *index_fp;

static void *writer(void *arg)
{
    (void)arg;
    int fd[NCH];
    uint64_t in_file[NCH] = {0}, written[NCH] = {0};
    unsigned seq[NCH] = {0};
    time_t last_sync = time(NULL);
    for (int c = 0; c < NCH; c++) fd[c] = -1;
    for (;;) {
        pthread_mutex_lock(&q_mu);
        while (!q_head && !stop_flag) {
            struct timespec ts;
            clock_gettime(CLOCK_REALTIME, &ts);
            ts.tv_sec += 1;
            pthread_cond_timedwait(&q_cv, &q_mu, &ts);
        }
        struct item *it = q_head;
        if (it) {
            q_head = it->next;
            if (!q_head) q_tail = NULL;
            q_bytes -= (size_t)it->n * 4;
        }
        pthread_mutex_unlock(&q_mu);
        if (!it) break;                       /* stopping and drained */
        int c = it->c;
        const int16_t *p = it->data;
        int left = it->n;
        uint64_t per_file = (uint64_t)file_seconds * (uint64_t)(FS_HZ / D1 / ch[c].d2);
        while (left > 0 && !no_files) {
            if (fd[c] < 0) {
                char path[640];
                snprintf(path, sizeof path, "%s/%s_%05u.iq", run_dir, ch[c].name, seq[c]);
                fd[c] = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
                if (fd[c] < 0) { fatal("cannot create a data file"); break; }
                in_file[c] = 0;
                struct timeval tv;
                gettimeofday(&tv, NULL);
                fprintf(index_fp, "{\"file\": \"%s_%05u.iq\", \"channel\": \"%s\", \"first_sample\": %llu, "
                        "\"unix_time_at_open\": %ld.%03ld}\n", ch[c].name, seq[c], ch[c].name,
                        (unsigned long long)written[c], (long)tv.tv_sec, (long)tv.tv_usec / 1000);
                fflush(index_fp);
            }
            uint64_t room = per_file - in_file[c];
            int n = left < (int64_t)room ? left : (int)room;
            ssize_t w = write(fd[c], p, (size_t)n * 4);
            if (w != (ssize_t)n * 4) { fatal("write failed (storage full or removed?)"); break; }
            p += n * 2; left -= n; in_file[c] += n; written[c] += n;
            if (in_file[c] == per_file) {
                fsync(fd[c]); close(fd[c]); fd[c] = -1; seq[c]++;
            }
        }
        free(it);
        if (time(NULL) - last_sync >= 10 && !no_files) {
            for (int k = 0; k < NCH; k++) if (fd[k] >= 0) fsync(fd[k]);
            fsync(fileno(index_fp));
            last_sync = time(NULL);
        }
    }
    for (int c = 0; c < NCH; c++) if (fd[c] >= 0) { fsync(fd[c]); close(fd[c]); }
    return NULL;
}

/* ---- tables -------------------------------------------------------- */

/* 13-point kernels, padded to 16 with zeros: the WWV bins and bin 11/26 */
static float k13r[4][16] __attribute__((aligned(16))), k13i[4][16] __attribute__((aligned(16)));
static float rot42r[42], rot42i[42];

static void make_tables(void)
{
    static const int k13[3] = {-5, -1, 3};
    for (int c = 0; c < 3; c++)
        for (int r = 0; r < 13; r++) {
            double a = -2 * M_PI * (((k13[c] * r) % 13 + 13) % 13) / 13.0;
            k13r[c][r] = (float)cos(a);
            k13i[c][r] = (float)sin(a);
        }
    for (int r = 0; r < 13; r++) {
        double a = -2 * M_PI * ((11 * r) % 26) / 26.0;
        k13r[3][r] = (float)cos(a);
        k13i[3][r] = (float)sin(a);
    }
    /* b17 at hop j: the bin's own turn per hop, (-1)^j, and the remaining
     * -fs/546, removed with its phase counted at the window's centre:
     * exp(+j 2 pi (65 j + 129.5) / 546) */
    for (int j = 0; j < 42; j++) {
        double a = 2 * M_PI * ((130 * j + 259) % 1092) / 1092.0;
        double sgn = j & 1 ? -1.0 : 1.0;
        rot42r[j] = (float)(sgn * cos(a));
        rot42i[j] = (float)(sgn * sin(a));
    }
}

/* ---- stage 2 --------------------------------------------------------- */

static inline float hsum(float32x4_t v)
{
    float32x2_t s = vadd_f32(vget_low_f32(v), vget_high_f32(v));
    return vget_lane_f32(s, 0) + vget_lane_f32(s, 1);
}

static inline void emit(struct channel *c, float ar, float ai)
{
    c->power += (double)ar * ar + (double)ai * ai;
    c->power_n++;
    long qr = lrintf(ar), qi = lrintf(ai);
    if (qr > 32767) { qr = 32767; c->clips++; } else if (qr < -32768) { qr = -32768; c->clips++; }
    if (qi > 32767) { qi = 32767; c->clips++; } else if (qi < -32768) { qi = -32768; c->clips++; }
    c->out[2 * c->out_n] = (int16_t)qr;
    c->out[2 * c->out_n + 1] = (int16_t)qi;
    c->n_out++;
    if (++c->out_n == c->out_cap) {
        push((int)(c - ch), c->out, c->out_n);
        c->out_n = 0;
    }
}

static inline void stage2_put(struct channel *c, float re, float im)
{
    c->sr[c->fill] = re;
    c->si[c->fill] = im;
    c->fill++;
}

/* Every output the samples so far allow. Run once per BATCH hops, one
 * channel after the other, so that a channel's samples and taps stay in the
 * first-level cache while it is worked on. */
static void stage2_run(struct channel *c)
{
    const float *hr = c->hr, *hi = c->hi;
    const int taps8 = c->taps8;
    while (c->fill - c->pos >= c->taps) {
        const float *sr = c->sr + c->pos, *si = c->si + c->pos;
        float32x4_t r0 = vdupq_n_f32(0), r1 = r0, i0 = r0, i1 = r0;
        if (!hi) {
            for (int j = 0; j < taps8; j += 8) {
                float32x4_t h0 = vld1q_f32(hr + j), h1 = vld1q_f32(hr + j + 4);
                r0 = vmlaq_f32(r0, h0, vld1q_f32(sr + j));
                i0 = vmlaq_f32(i0, h0, vld1q_f32(si + j));
                r1 = vmlaq_f32(r1, h1, vld1q_f32(sr + j + 4));
                i1 = vmlaq_f32(i1, h1, vld1q_f32(si + j + 4));
            }
        } else {
            for (int j = 0; j < taps8; j += 4) {
                float32x4_t a = vld1q_f32(hr + j), b = vld1q_f32(hi + j);
                float32x4_t x = vld1q_f32(sr + j), y = vld1q_f32(si + j);
                r0 = vmlaq_f32(r0, a, x);
                r1 = vmlsq_f32(r1, b, y);
                i0 = vmlaq_f32(i0, a, y);
                i1 = vmlaq_f32(i1, b, x);
            }
        }
        emit(c, hsum(vaddq_f32(r0, r1)), hsum(vaddq_f32(i0, i1)));
        c->pos += c->d2;
    }
    int keep = c->fill - c->pos;
    memmove(c->sr, c->sr + c->pos, (size_t)keep * sizeof(float));
    memmove(c->si, c->si + c->pos, (size_t)keep * sizeof(float));
    c->fill = keep;
    c->pos = 0;
}

/* ---- stage 1 --------------------------------------------------------- */

static uint64_t hop_count;          /* stage 1 outputs made */
static uint64_t skip_hops = 3;      /* the first window must start at sample 0 */

/* 13 values (in 16 lanes) of: sum over the five sub-rows k of sign^k v[16 k + r], as float */
static inline void fold13(const int16_t *v, int alt, float32x4_t out[4])
{
    int16x8_t a0 = vld1q_s16(v), a1 = vld1q_s16(v + 8);
    int16x8_t b0 = vld1q_s16(v + 16), b1 = vld1q_s16(v + 24);
    int16x8_t c0 = vld1q_s16(v + 32), c1 = vld1q_s16(v + 40);
    int16x8_t d0 = vld1q_s16(v + 48), d1 = vld1q_s16(v + 56);
    int16x8_t e0 = vld1q_s16(v + 64), e1 = vld1q_s16(v + 72);
    int32x4_t t0, t1, t2, t3;
    if (alt) {
        t0 = vsubl_s16(vget_low_s16(a0), vget_low_s16(b0));
        t1 = vsubl_s16(vget_high_s16(a0), vget_high_s16(b0));
        t2 = vsubl_s16(vget_low_s16(a1), vget_low_s16(b1));
        t3 = vsubl_s16(vget_high_s16(a1), vget_high_s16(b1));
        t0 = vsubw_s16(vaddw_s16(t0, vget_low_s16(c0)), vget_low_s16(d0));
        t1 = vsubw_s16(vaddw_s16(t1, vget_high_s16(c0)), vget_high_s16(d0));
        t2 = vsubw_s16(vaddw_s16(t2, vget_low_s16(c1)), vget_low_s16(d1));
        t3 = vsubw_s16(vaddw_s16(t3, vget_high_s16(c1)), vget_high_s16(d1));
    } else {
        t0 = vaddl_s16(vget_low_s16(a0), vget_low_s16(b0));
        t1 = vaddl_s16(vget_high_s16(a0), vget_high_s16(b0));
        t2 = vaddl_s16(vget_low_s16(a1), vget_low_s16(b1));
        t3 = vaddl_s16(vget_high_s16(a1), vget_high_s16(b1));
        t0 = vaddw_s16(vaddw_s16(t0, vget_low_s16(c0)), vget_low_s16(d0));
        t1 = vaddw_s16(vaddw_s16(t1, vget_high_s16(c0)), vget_high_s16(d0));
        t2 = vaddw_s16(vaddw_s16(t2, vget_low_s16(c1)), vget_low_s16(d1));
        t3 = vaddw_s16(vaddw_s16(t3, vget_high_s16(c1)), vget_high_s16(d1));
    }
    out[0] = vcvtq_f32_s32(vaddw_s16(t0, vget_low_s16(e0)));
    out[1] = vcvtq_f32_s32(vaddw_s16(t1, vget_high_s16(e0)));
    out[2] = vcvtq_f32_s32(vaddw_s16(t2, vget_low_s16(e1)));
    out[3] = vcvtq_f32_s32(vaddw_s16(t3, vget_high_s16(e1)));
}

/* sum over r of (fi + j fq)[r] (kr + j ki)[r] */
static inline void dot13(const float32x4_t fi[4], const float32x4_t fq[4], int k, float *re, float *im)
{
    float32x4_t r0 = vdupq_n_f32(0), r1 = r0, i0 = r0, i1 = r0;
    for (int v = 0; v < 4; v++) {
        float32x4_t a = vld1q_f32(k13r[k] + 4 * v), b = vld1q_f32(k13i[k] + 4 * v);
        r0 = vmlaq_f32(r0, fi[v], a);
        r1 = vmlsq_f32(r1, fq[v], b);
        i0 = vmlaq_f32(i0, fi[v], b);
        i1 = vmlaq_f32(i1, fq[v], a);
    }
    *re = hsum(vaddq_f32(r0, r1));
    *im = hsum(vaddq_f32(i0, i1));
}

/* One plane of a window: x points at four rows, oldest first. s and g for
 * the 80 places of a row, and g into the b30 sums. Four sums, taken in
 * turn, so that no multiply-accumulate waits for the one before it. */
#define PLANE(x, S, G, c0, c1, s0, s1)                                                     \
    for (int m = 0; m < ROW; m += 16) {                                                    \
        int8x16_t x0 = vld1q_s8((x) + m), x1 = vld1q_s8((x) + ROW + m);                    \
        int8x16_t x2 = vld1q_s8((x) + 2 * ROW + m), x3 = vld1q_s8((x) + 3 * ROW + m);      \
        int8x16_t w0 = vld1q_s8(stage1_seg + m), w1 = vld1q_s8(stage1_seg + ROW + m);      \
        int8x16_t w2 = vld1q_s8(stage1_seg + 2 * ROW + m), w3 = vld1q_s8(stage1_seg + 3 * ROW + m); \
        int16x8_t ul = vmull_s8(vget_low_s8(w0), vget_low_s8(x0));                         \
        int16x8_t uh = vmull_s8(vget_high_s8(w0), vget_high_s8(x0));                       \
        int16x8_t vl = vmull_s8(vget_low_s8(w1), vget_low_s8(x1));                         \
        int16x8_t vh = vmull_s8(vget_high_s8(w1), vget_high_s8(x1));                       \
        ul = vmlal_s8(ul, vget_low_s8(w2), vget_low_s8(x2));                               \
        uh = vmlal_s8(uh, vget_high_s8(w2), vget_high_s8(x2));                             \
        vl = vmlal_s8(vl, vget_low_s8(w3), vget_low_s8(x3));                               \
        vh = vmlal_s8(vh, vget_high_s8(w3), vget_high_s8(x3));                             \
        int16x8_t cl = vld1q_s16(b30_cos + m), chh = vld1q_s16(b30_cos + m + 8);           \
        int16x8_t sl = vld1q_s16(b30_sin + m), sh = vld1q_s16(b30_sin + m + 8);            \
        int16x8_t gl = vsubq_s16(ul, vl), gh = vsubq_s16(uh, vh);                          \
        vst1q_s16((S) + m, vaddq_s16(ul, vl));                                             \
        vst1q_s16((S) + m + 8, vaddq_s16(uh, vh));                                         \
        vst1q_s16((G) + m, gl);                                                            \
        vst1q_s16((G) + m + 8, gh);                                                        \
        c0 = vmlal_s16(c0, vget_low_s16(gl), vget_low_s16(cl));                            \
        s0 = vmlal_s16(s0, vget_low_s16(gl), vget_low_s16(sl));                            \
        c1 = vmlal_s16(c1, vget_high_s16(gl), vget_high_s16(cl));                          \
        s1 = vmlal_s16(s1, vget_high_s16(gl), vget_high_s16(sl));                          \
        c0 = vmlal_s16(c0, vget_low_s16(gh), vget_low_s16(chh));                           \
        s0 = vmlal_s16(s0, vget_low_s16(gh), vget_low_s16(sh));                            \
        c1 = vmlal_s16(c1, vget_high_s16(gh), vget_high_s16(chh));                         \
        s1 = vmlal_s16(s1, vget_high_s16(gh), vget_high_s16(sh));                          \
    }

static void stage2_all(void)
{
    for (int c = 0; c < NCH; c++) stage2_run(&ch[c]);
}

/* hops windows; window h is the four rows from xi + ROW h */
static void process(const int8_t *xi, const int8_t *xq, int hops)
{
    int16_t si[ROW] __attribute__((aligned(16))), sq[ROW] __attribute__((aligned(16)));
    int16_t gi[ROW] __attribute__((aligned(16))), gq[ROW] __attribute__((aligned(16)));
    int pending = 0;
    for (int hop = 0; hop < hops; hop++, xi += ROW, xq += ROW) {
        if (skip_hops) { skip_hops--; continue; }
        int32x4_t ic0 = vdupq_n_s32(0), ic1 = ic0, is0 = ic0, is1 = ic0;
        int32x4_t qc0 = ic0, qc1 = ic0, qs0 = ic0, qs1 = ic0;
        PLANE(xi, si, gi, ic0, ic1, is0, is1)
        PLANE(xq, sq, gq, qc0, qc1, qs0, qs1)
        uint64_t j = hop_count++;
        /* b30: (gi + j gq)(cos + j sin), sign turning every hop */
        float sgn = j & 1 ? -1.0f : 1.0f;
        float b30r = sgn * hsum(vcvtq_f32_s32(vsubq_s32(vaddq_s32(ic0, ic1), vaddq_s32(qs0, qs1))));
        float b30i = sgn * hsum(vcvtq_f32_s32(vaddq_s32(vaddq_s32(is0, is1), vaddq_s32(qc0, qc1))));
        float32x4_t fi[4], fq[4];
        float re[3], im[3], br, bi;
        fold13(si, 0, fi);
        fold13(sq, 0, fq);
        dot13(fi, fq, 0, &re[0], &im[0]);
        dot13(fi, fq, 1, &re[1], &im[1]);
        dot13(fi, fq, 2, &re[2], &im[2]);
        fold13(gi, 1, fi);
        fold13(gq, 1, fq);
        dot13(fi, fq, 3, &br, &bi);
        int m = (int)(j % 42);
        stage2_put(&ch[WWV5], re[0], im[0]);
        stage2_put(&ch[WWV10], re[1], im[1]);
        stage2_put(&ch[WWV15], re[2], im[2]);
        stage2_put(&ch[B30], b30r, b30i);
        stage2_put(&ch[B17], br * rot42r[m] - bi * rot42i[m], br * rot42i[m] + bi * rot42r[m]);
        if (++pending == BATCH) { stage2_all(); pending = 0; }
    }
    if (pending) stage2_all();
}

/* ---- slabs: 8-bit samples from the capture thread to the dsp thread ---- */

struct slab {
    int8_t *i, *q;          /* PRE_ROWS + MAX_HOPS rows each; the slab's own rows start at PRE_ROWS */
    int hops;
};
static struct slab slab[NSLAB];
static pthread_mutex_t s_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t s_cv = PTHREAD_COND_INITIALIZER;
static int s_head, s_count, s_done;

static uint64_t in_count;           /* input samples taken (capture thread) */
static int adc_peak;                /* 8-bit, since the last report */
static double adc_sumsq;            /* 8-bit, from the head of each block */
static uint64_t adc_n;

/* shared statistics, handed over by the dsp thread after every slab */
static pthread_mutex_t st_mu = PTHREAD_MUTEX_INITIALIZER;
static double st_power[NCH];
static uint64_t st_power_n[NCH], st_clips;
static double st_dsp_cpu;           /* CPU seconds used by the dsp thread */

static double my_cpu(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts);
    return ts.tv_sec + ts.tv_nsec * 1e-9;
}

static struct slab *slab_next_free(void)
{
    pthread_mutex_lock(&s_mu);
    while (s_count == NSLAB && !stop_flag) pthread_cond_wait(&s_cv, &s_mu);
    struct slab *s = &slab[(s_head + s_count) % NSLAB];
    pthread_mutex_unlock(&s_mu);
    return s;
}

static void slab_post(void)
{
    pthread_mutex_lock(&s_mu);
    s_count++;
    pthread_cond_broadcast(&s_cv);
    pthread_mutex_unlock(&s_mu);
}

/* 12-bit samples in 16-bit words, I and Q interleaved, to rounded 8-bit
 * rows. Each 13 samples become 16 bytes; the last three are the next three
 * samples again (the window is zero there), or zero at the end of a block. */
static void narrow(const int16_t *iq, int hops, int8_t *di, int8_t *dq)
{
    int8x16_t pk = vdupq_n_s8(0);
    const int subs = hops * 5;
    const int8_t *i0 = di, *q0 = dq;
    for (int j = 0; j < subs; j++, iq += 26, di += 16, dq += 16) {
        int16_t tail[32];
        const int16_t *p = iq;
        if (j == subs - 1) {
            memcpy(tail, iq, 26 * sizeof(int16_t));
            memset(tail + 26, 0, 6 * sizeof(int16_t));
            p = tail;
        }
        int16x8x2_t a = vld2q_s16(p), b = vld2q_s16(p + 16);
        int8x16_t vi = vcombine_s8(vqrshrn_n_s16(a.val[0], 4), vqrshrn_n_s16(b.val[0], 4));
        int8x16_t vq = vcombine_s8(vqrshrn_n_s16(a.val[1], 4), vqrshrn_n_s16(b.val[1], 4));
        vst1q_s8(di, vi);
        vst1q_s8(dq, vq);
        pk = vmaxq_s8(pk, vmaxq_s8(vqabsq_s8(vi), vqabsq_s8(vq)));
    }
    int8_t p[16];
    vst1q_s8(p, pk);
    for (int v = 0; v < 16; v++) if (p[v] > adc_peak) adc_peak = p[v];
    int m = subs < 160 ? subs : 160;            /* the rms from the head of the block */
    long ss = 0;
    for (int j = 0; j < m; j++)
        for (int r = 0; r < 13; r++) ss += i0[16 * j + r] * i0[16 * j + r] + q0[16 * j + r] * q0[16 * j + r];
    adc_sumsq += (double)ss; adc_n += (uint64_t)m * 13;
    in_count += (uint64_t)hops * D1;
}

/* one block from the radio or from a file; samples beyond a whole number of hops are dropped */
static void submit(const int16_t *iq, int n)
{
    struct slab *s = slab_next_free();
    if (stop_flag && s_count == NSLAB) return;
    s->hops = n / D1;
    narrow(iq, s->hops, s->i + PRE_ROWS * ROW, s->q + PRE_ROWS * ROW);
    slab_post();
}

static void *dsp_thread(void *arg)
{
    (void)arg;
    static int8_t hi[PRE_ROWS * ROW], hq[PRE_ROWS * ROW];       /* the last rows of the previous slab */
    for (;;) {
        pthread_mutex_lock(&s_mu);
        while (s_count == 0 && !s_done) pthread_cond_wait(&s_cv, &s_mu);
        if (s_count == 0) { pthread_mutex_unlock(&s_mu); break; }
        struct slab *s = &slab[s_head];
        pthread_mutex_unlock(&s_mu);

        memcpy(s->i, hi, sizeof hi);
        memcpy(s->q, hq, sizeof hq);
        process(s->i, s->q, s->hops);
        memcpy(hi, s->i + s->hops * ROW, sizeof hi);
        memcpy(hq, s->q + s->hops * ROW, sizeof hq);

        double cpu = my_cpu();
        pthread_mutex_lock(&st_mu);
        st_dsp_cpu = cpu;
        for (int c = 0; c < NCH; c++) {
            st_power[c] += ch[c].power; st_power_n[c] += ch[c].power_n;
            st_clips += ch[c].clips;
            ch[c].power = 0; ch[c].power_n = 0; ch[c].clips = 0;
        }
        pthread_mutex_unlock(&st_mu);

        pthread_mutex_lock(&s_mu);
        s_head = (s_head + 1) % NSLAB;
        s_count--;
        pthread_cond_broadcast(&s_cv);
        pthread_mutex_unlock(&s_mu);
    }
    for (int c = 0; c < NCH; c++) if (ch[c].out_n) push(c, ch[c].out, ch[c].out_n);
    return NULL;
}

static void dsp_finish(pthread_t th)
{
    pthread_mutex_lock(&s_mu);
    s_done = 1;
    pthread_cond_broadcast(&s_cv);
    pthread_mutex_unlock(&s_mu);
    pthread_join(th, NULL);
}

static void pin(pthread_t th, int cpu, int fifo_prio)
{
#ifdef __linux__
    if (sysconf(_SC_NPROCESSORS_ONLN) > 1) {
        cpu_set_t set;
        CPU_ZERO(&set);
        CPU_SET(cpu, &set);
        pthread_setaffinity_np(th, sizeof set, &set);
    }
    if (fifo_prio > 0) {
        struct sched_param sp = {.sched_priority = fifo_prio};
        if (pthread_setschedparam(th, SCHED_FIFO, &sp)) fprintf(stderr, "SCHED_FIFO refused (continuing)\n");
    }
#else
    (void)th; (void)cpu; (void)fifo_prio;
#endif
}

/* ---- IIO ------------------------------------------------------------ */

struct block_alloc_req { uint32_t type, size, count, id; };
struct block {
    uint32_t id, size, bytes_used, type, flags;
    union { uint32_t offset; } data;
    uint64_t timestamp;
};
#define BLOCK_ALLOC_IOCTL   _IOWR('i', 0xa0, struct block_alloc_req)
#define BLOCK_FREE_IOCTL    _IO('i', 0xa1)
#define BLOCK_QUERY_IOCTL   _IOWR('i', 0xa2, struct block)
#define BLOCK_ENQUEUE_IOCTL _IOWR('i', 0xa3, struct block)
#define BLOCK_DEQUEUE_IOCTL _IOWR('i', 0xa4, struct block)

static char dev_sys[128], dev_node[64], dev_dbg[160];

static int find_device(const char *want)
{
    for (int i = 0; i < 16; i++) {
        char p[128], name[64] = "";
        snprintf(p, sizeof p, "/sys/bus/iio/devices/iio:device%d/name", i);
        FILE *f = fopen(p, "r");
        if (!f) continue;
        if (fgets(name, sizeof name, f)) name[strcspn(name, "\n")] = 0;
        fclose(f);
        if (!strcmp(name, want)) {
            snprintf(dev_sys, sizeof dev_sys, "/sys/bus/iio/devices/iio:device%d", i);
            snprintf(dev_node, sizeof dev_node, "/dev/iio:device%d", i);
            snprintf(dev_dbg, sizeof dev_dbg, "/sys/kernel/debug/iio/iio:device%d/direct_reg_access", i);
            return 0;
        }
    }
    return -1;
}

static int sys_write(const char *dir, const char *attr, const char *val)
{
    char p[256];
    snprintf(p, sizeof p, "%s/%s", dir, attr);
    int fd = open(p, O_WRONLY);
    if (fd < 0) return -1;
    ssize_t w = write(fd, val, strlen(val));
    close(fd);
    return w < 0 ? -1 : 0;
}

static int sys_read(const char *dir, const char *attr, char *out, size_t n)
{
    char p[256];
    snprintf(p, sizeof p, "%s/%s", dir, attr);
    int fd = open(p, O_RDONLY);
    if (fd < 0) { out[0] = 0; return -1; }
    ssize_t r = read(fd, out, n - 1);
    close(fd);
    if (r < 0) r = 0;
    out[r] = 0;
    out[strcspn(out, "\n")] = 0;
    return 0;
}

/* The DMA status register of the capture core: bit 2 is set when samples
 * were lost because no block was free. Writing the bit clears it. */
static long dma_status(int clear)
{
    int fd = open(dev_dbg, O_RDWR);
    if (fd < 0) return -1;
    char buf[64];
    long v = -1;
    if (write(fd, "0x80000088\n", 11) == 11) {
        lseek(fd, 0, SEEK_SET);
        ssize_t r = read(fd, buf, sizeof buf - 1);
        if (r > 0) { buf[r] = 0; v = strtol(buf, NULL, 0); }
    }
    if (clear && v > 0) {
        lseek(fd, 0, SEEK_SET);
        snprintf(buf, sizeof buf, "0x80000088 0x%lx\n", v);
        if (write(fd, buf, strlen(buf)) < 0) v = -1;
    }
    close(fd);
    return v;
}

static void on_signal(int s) { (void)s; stop_flag = 1; }

static double now_mono(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec * 1e-9;
}

/* ---- metadata -------------------------------------------------------- */

static void write_meta(const char *station)
{
    char p[640], a[128], phy[128] = "";
    snprintf(p, sizeof p, "%s/meta.json", run_dir);
    FILE *f = fopen(p, "w");
    if (!f) { fatal("cannot write meta.json"); return; }
    for (int i = 0; i < 16; i++) {
        char q[128], name[64] = "";
        snprintf(q, sizeof q, "/sys/bus/iio/devices/iio:device%d", i);
        if (sys_read(q, "name", name, sizeof name) == 0 && !strcmp(name, "ad9361-phy")) { strcpy(phy, q); break; }
    }
    struct timeval tv;
    gettimeofday(&tv, NULL);
    fprintf(f, "{\n  \"format\": \"plutoddc 2\",\n  \"station\": \"%s\",\n", station);
    fprintf(f, "  \"hardware\": \"PlutoSky R2 (AD9361), 125 MHz upconverter ahead of it\",\n");
    fprintf(f, "  \"sample_format\": \"int16 little-endian, I then Q\",\n");
    fprintf(f, "  \"unix_time_at_start\": %ld.%03ld,\n", (long)tv.tv_sec, (long)tv.tv_usec / 1000);
    fprintf(f, "  \"clock_note\": \"all frequencies and rates are in units of the Pluto's own 40 MHz reference\",\n");
    fprintf(f, "  \"input_rate_hz\": %.1f,\n  \"lo_hz\": %.1f,\n  \"upconverter_hz_nominal\": %.1f,\n",
            FS_HZ, LO_HZ, UPCONVERTER_HZ);
    fprintf(f, "  \"input_bits\": 8,\n  \"input_note\": \"the 12-bit ADC samples are rounded to 8 bits (divided by 16) before the DDC\",\n");
    fprintf(f, "  \"gain\": %.6g,\n  \"gain_note\": \"file value = gain x ADC counts on the 12-bit scale (full scale 2047), "
               "unity filter gain in the passband\",\n", gain);
    fprintf(f, "  \"file_seconds\": %d,\n", file_seconds);
    if (phy[0]) {
        fprintf(f, "  \"radio\": {");
        static const char *attrs[] = {"in_voltage_sampling_frequency", "out_altvoltage0_RX_LO_frequency",
            "in_voltage_rf_bandwidth", "in_voltage0_gain_control_mode", "in_voltage0_hardwaregain",
            "in_voltage0_rf_port_select", "in_voltage_filter_fir_en", "rx_path_rates", "xo_correction",
            "in_voltage_quadrature_tracking_en", "in_voltage_rf_dc_offset_tracking_en",
            "in_voltage_bb_dc_offset_tracking_en", "in_temp0_input"};
        for (unsigned i = 0; i < sizeof attrs / sizeof *attrs; i++) {
            sys_read(phy, attrs[i], a, sizeof a);
            fprintf(f, "%s\n    \"%s\": \"%s\"", i ? "," : "", attrs[i], a);
        }
        fprintf(f, "\n  },\n");
    }
    fprintf(f, "  \"channels\": [\n");
    for (int c = 0; c < NCH; c++) {
        struct channel *k = &ch[c];
        double nco = FS_HZ * k->num / k->den;
        double t0 = D1 * (k->taps - 1) / 2.0 + (L1 - 1) / 2.0;
        fprintf(f, "    {\"name\": \"%s\", \"rf_hz_nominal\": %.6f, \"nco_num\": %ld, \"nco_den\": %ld, "
                "\"nco_hz\": %.6f, \"f_ddc_hz\": %.6f, \"sample_rate_hz\": %.3f, \"decimation\": %d, "
                "\"first_sample_input_time\": %.1f, \"samples_per_file\": %llu}%s\n",
                k->name, k->rf_hz, k->num, k->den, nco, LO_HZ + nco, FS_HZ / D1 / k->d2, D1 * k->d2, t0,
                (unsigned long long)file_seconds * (unsigned long long)(FS_HZ / D1 / k->d2), c < NCH - 1 ? "," : "");
    }
    fprintf(f, "  ],\n");
    fprintf(f, "  \"time_note\": \"sample k of a channel is centred on input sample first_sample_input_time + k x decimation, "
               "counted at input_rate_hz from the first sample of the capture; f_ddc_hz was removed with phase zero at input sample 0\"\n}\n");
    fflush(f); fsync(fileno(f)); fclose(f);
}

static int next_run(const char *out)
{
    int best = -1;
    DIR *d = opendir(out);
    if (!d) return -1;
    struct dirent *e;
    while ((e = readdir(d))) {
        int n;
        if (sscanf(e->d_name, "run_%d", &n) == 1 && n > best) best = n;
    }
    closedir(d);
    return best + 1;
}

/* ---- main ------------------------------------------------------------ */

static void usage(void)
{
    fprintf(stderr,
        "plutoddc [-o dir] [-t seconds] [-f file_seconds] [-g gain] [-s station] [-r report_s] [-b seconds]\n"
        "  -o dir      where to make run_NNNN (default: no files, statistics only)\n"
        "  -t seconds  stop after this long (default: run until killed)\n"
        "  -f seconds  length of each data file (default 3600)\n"
        "  -g gain     file value per 12-bit ADC count (default 16)\n"
        "  -r seconds  statistics interval (default 10)\n"
        "  -B hops     capture block, in units of 65 samples (default 1024, at most %d)\n"
        "  -N blocks   capture blocks in the kernel's queue (default 64)\n"
        "  -b seconds  benchmark: process this much noise from memory, no radio\n"
        "  -i file     test: take int16 I/Q from a file instead of the radio\n", MAX_HOPS);
    exit(2);
}

static float *padded(const float *h, int n, int n8, double scale)
{
    float *p = calloc((size_t)n8, sizeof(float));
    if (p) for (int i = 0; i < n; i++) p[i] = (float)(h[i] * scale);
    return p;
}

int main(int argc, char **argv)
{
    const char *out = NULL, *station = "B", *in_file = NULL;
    double run_s = 0, bench_s = 0;
    int report_s = 10, o, block_hops = 1024, n_blocks = 64;
    while ((o = getopt(argc, argv, "o:t:f:g:s:r:b:i:B:N:")) != -1) {
        switch (o) {
        case 'o': out = optarg; break;
        case 't': run_s = atof(optarg); break;
        case 'f': file_seconds = atoi(optarg); break;
        case 'g': gain = atof(optarg); break;
        case 's': station = optarg; break;
        case 'r': report_s = atoi(optarg); break;
        case 'b': bench_s = atof(optarg); break;
        case 'i': in_file = optarg; break;
        case 'B': block_hops = atoi(optarg); break;
        case 'N': n_blocks = atoi(optarg); break;
        default: usage();
        }
    }
    if (file_seconds < 1 || report_s < 1 || block_hops < 8 || block_hops > MAX_HOPS || n_blocks < 4 || n_blocks > 1024) usage();
    const int block = block_hops * D1;          /* samples */
    no_files = !out;
    make_tables();
    /* 8-bit sample x window sum -> file units: one 8-bit count is 16 on the 12-bit scale */
    const double unit = gain * 16.0 / STAGE1_SUM;
    for (int c = 0; c < NCH; c++) {
        struct channel *k = &ch[c];
        k->taps = k->beacon ? STAGE2_BEACON_LEN : STAGE2_WWV_LEN;
        k->taps8 = (k->taps + 7) & ~7;
        k->d2 = k->beacon ? 5 : 25;
        if (c == B30) k->hr = padded(stage2_b30, k->taps, k->taps8, unit / B30_SCALE);
        else if (c == B17) {
            k->hr = padded(stage2_b17_re, k->taps, k->taps8, unit);
            k->hi = padded(stage2_b17_im, k->taps, k->taps8, unit);
            if (!k->hi) return 1;
        } else if (c == WWV5) k->hr = padded(stage2_wwv, k->taps, k->taps8, unit);
        else k->hr = ch[WWV5].hr;                       /* one copy for the three */
        k->cap = k->taps8 + BATCH;
        k->sr = calloc((size_t)k->cap + 8, sizeof(float));
        k->si = calloc((size_t)k->cap + 8, sizeof(float));
        k->out_cap = (int)(FS_HZ / D1 / k->d2 / 4);      /* a quarter second */
        k->out = malloc((size_t)k->out_cap * 4);
        if (!k->hr || !k->sr || !k->si || !k->out) return 1;
    }
    for (int i = 0; i < NSLAB; i++) {
        size_t bytes = (PRE_ROWS + MAX_HOPS) * ROW;
        if (posix_memalign((void **)&slab[i].i, 32, bytes) || posix_memalign((void **)&slab[i].q, 32, bytes)) return 1;
        memset(slab[i].i, 0, bytes);
        memset(slab[i].q, 0, bytes);
    }

    if (bench_s > 0) {
        int16_t *buf = malloc((size_t)block * 4);
        unsigned s = 1;
        for (int i = 0; i < 2 * block; i++) { s = s * 1103515245u + 12345u; buf[i] = (int16_t)((s >> 16) % 801) - 400; }
        no_files = 1;
        pthread_t th, dth;
        pthread_create(&th, NULL, writer, NULL);
        pthread_create(&dth, NULL, dsp_thread, NULL);
        pin(dth, 1, 0);
        pin(pthread_self(), 0, 0);
        long blocks = (long)(bench_s * FS_HZ / block);
        double sig = blocks * (double)block / FS_HZ;
        double t0 = now_mono(), c0 = my_cpu();
        for (long b = 0; b < blocks; b++) submit(buf, block);
        double cap = my_cpu() - c0;
        dsp_finish(dth);
        double dt = now_mono() - t0;
        stop_flag = 1; pthread_cond_broadcast(&q_cv); pthread_join(th, NULL);
        printf("benchmark: %.2f s of signal in %.2f s; rounding to 8 bits %.1f %% of a core, dsp %.1f %% of a core\n",
               sig, dt, 100 * cap / sig, 100 * st_dsp_cpu / sig);
        return 0;
    }

    if (!in_file && find_device("cf-ad9361-lpc") < 0) { fprintf(stderr, "capture device not found\n"); return 1; }
    if (out) {
        int n = next_run(out);
        if (n < 0) { fprintf(stderr, "cannot read %s\n", out); return 1; }
        snprintf(run_dir, sizeof run_dir, "%s/run_%04d", out, n);
        if (mkdir(run_dir, 0755) < 0) { perror(run_dir); return 1; }
        char p[640];
        snprintf(p, sizeof p, "%s/index.jsonl", run_dir);
        index_fp = fopen(p, "w");
        if (!index_fp) { perror(p); return 1; }
        write_meta(station);
    }
    char p[640];
    FILE *log_fp = NULL;
    if (out) {
        snprintf(p, sizeof p, "%s/log.jsonl", run_dir);
        log_fp = fopen(p, "w");
    }

    if (in_file) {
        FILE *f = fopen(in_file, "rb");
        if (!f) { perror(in_file); return 1; }
        int16_t *buf = malloc((size_t)block * 4);
        size_t n;
        pthread_t th, dth;
        pthread_create(&th, NULL, writer, NULL);
        pthread_create(&dth, NULL, dsp_thread, NULL);
        while ((n = fread(buf, 4, (size_t)block, f)) > 0) submit(buf, (int)n);
        fclose(f);
        dsp_finish(dth);
        stop_flag = 1; pthread_cond_broadcast(&q_cv); pthread_join(th, NULL);
        if (index_fp) fclose(index_fp);
        return fatal_flag ? 3 : 0;
    }

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    mlockall(MCL_CURRENT | MCL_FUTURE);

    /* capture: RX1 I and Q only */
    char scan[160], bufdir[160];
    snprintf(scan, sizeof scan, "%s/scan_elements", dev_sys);
    snprintf(bufdir, sizeof bufdir, "%s/buffer", dev_sys);
    sys_write(bufdir, "enable", "0");
    if (sys_write(scan, "in_voltage0_en", "1") || sys_write(scan, "in_voltage1_en", "1")) {
        fprintf(stderr, "cannot enable the capture channels\n"); return 1;
    }
    sys_write(scan, "in_voltage2_en", "0");
    sys_write(scan, "in_voltage3_en", "0");
    char len[32];
    snprintf(len, sizeof len, "%d", block);
    sys_write(bufdir, "length", len);

    int fd = open(dev_node, O_RDWR | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) { perror(dev_node); return 1; }
    ioctl(fd, BLOCK_FREE_IOCTL, 0);
    struct block_alloc_req req = {.type = 0, .size = (uint32_t)block * 4, .count = (uint32_t)n_blocks};
    if (ioctl(fd, BLOCK_ALLOC_IOCTL, &req) < 0) { perror("block alloc"); return 1; }
    void **maps = calloc((size_t)n_blocks, sizeof *maps);
    for (int i = 0; i < n_blocks; i++) {
        struct block b = {.id = (uint32_t)i};
        if (ioctl(fd, BLOCK_QUERY_IOCTL, &b) < 0) { perror("block query"); return 1; }
        maps[i] = mmap(NULL, b.size, PROT_READ, MAP_SHARED, fd, b.data.offset);
        if (maps[i] == MAP_FAILED) { perror("mmap"); return 1; }
        if (ioctl(fd, BLOCK_ENQUEUE_IOCTL, &b) < 0) { perror("block enqueue"); return 1; }
    }

    /* the writer stays an ordinary thread; capture on core 0, dsp on core 1 */
    pthread_t th, dth;
    pthread_create(&th, NULL, writer, NULL);
    pthread_create(&dth, NULL, dsp_thread, NULL);
    pin(dth, 1, 50);
    pin(pthread_self(), 0, 60);

    dma_status(1);
    if (sys_write(bufdir, "enable", "1")) { fprintf(stderr, "cannot start the capture\n"); return 1; }
    double t_start = now_mono(), t_report = t_start + report_s;
    double cap_last = my_cpu(), dsp_last = 0;
    uint64_t in_last = 0;

    while (!stop_flag) {
        struct pollfd pfd = {.fd = fd, .events = POLLIN};
        int r = poll(&pfd, 1, 2000);
        if (r < 0) { if (errno == EINTR) continue; fatal("poll failed"); break; }
        if (r == 0) { fatal("no samples for 2 s"); break; }
        struct block b;
        memset(&b, 0, sizeof b);
        if (ioctl(fd, BLOCK_DEQUEUE_IOCTL, &b) < 0) {
            if (errno == EAGAIN) continue;
            fatal("block dequeue failed"); break;
        }
        if (b.bytes_used != (uint32_t)block * 4) { fatal("short block"); break; }
        submit(maps[b.id], block);
        if (ioctl(fd, BLOCK_ENQUEUE_IOCTL, &b) < 0) { fatal("block enqueue failed"); break; }

        double t = now_mono();
        if (t >= t_report) {
            long st = dma_status(1);
            int lost = st > 0 && (st & 4);
            double span = t - (t_report - report_s), cap = my_cpu();
            double pw[NCH], dsp;
            uint64_t clips;
            pthread_mutex_lock(&st_mu);
            for (int c = 0; c < NCH; c++) {
                pw[c] = st_power[c] / (st_power_n[c] ? st_power_n[c] : 1);
                st_power[c] = 0; st_power_n[c] = 0;
            }
            clips = st_clips; st_clips = 0;
            dsp = st_dsp_cpu;
            pthread_mutex_unlock(&st_mu);
            struct timeval tv;
            gettimeofday(&tv, NULL);
            char line[1024];
            int n = snprintf(line, sizeof line,
                "{\"unix_time\": %ld.%03ld, \"uptime_s\": %.3f, \"input_samples\": %llu, \"rate_vs_system_clock\": %.7f, "
                "\"cpu_capture\": %.3f, \"cpu_dsp\": %.3f, \"adc_peak_8bit\": %d, \"adc_rms_8bit\": %.2f, \"lost_samples\": %s, "
                "\"queue_max_kb\": %lu, \"dbfs\": {",
                (long)tv.tv_sec, (long)tv.tv_usec / 1000, t - t_start, (unsigned long long)in_count,
                (in_count - in_last) / FS_HZ / span, (cap - cap_last) / span, (dsp - dsp_last) / span,
                adc_peak, sqrt(adc_sumsq / (adc_n ? adc_n : 1)), lost ? "true" : "false",
                (unsigned long)(q_bytes_max >> 10));
            double full = 127.0 * 16.0 * gain;
            for (int c = 0; c < NCH; c++)
                n += snprintf(line + n, sizeof line - n, "%s\"%s\": %.1f", c ? ", " : "", ch[c].name,
                              10 * log10(pw[c] / (full * full) + 1e-30));
            n += snprintf(line + n, sizeof line - n, "}, \"file_clips\": %llu}\n", (unsigned long long)clips);
            fputs(line, stdout); fflush(stdout);
            if (log_fp) { fputs(line, log_fp); fflush(log_fp); }
            adc_peak = 0; adc_sumsq = 0; adc_n = 0; q_bytes_max = 0;
            cap_last = cap; dsp_last = dsp; in_last = in_count;
            t_report += report_s;
            if (lost) { fatal("samples were lost (the program did not keep up)"); break; }
        }
        if (run_s > 0 && t - t_start >= run_s) break;
    }

    sys_write(bufdir, "enable", "0");
    stop_flag = 1;
    dsp_finish(dth);
    pthread_cond_broadcast(&q_cv);
    pthread_join(th, NULL);
    if (log_fp) {
        fprintf(log_fp, "{\"end\": \"%s\", \"input_samples\": %llu}\n", fatal_flag ? fatal_why : "stopped",
                (unsigned long long)in_count);
        fsync(fileno(log_fp)); fclose(log_fp);
    }
    if (index_fp) { fsync(fileno(index_fp)); fclose(index_fp); }
    for (int i = 0; i < n_blocks; i++) munmap(maps[i], (size_t)block * 4);
    ioctl(fd, BLOCK_FREE_IOCTL, 0);
    close(fd);
    if (fatal_flag) { fprintf(stderr, "plutoddc: %s\n", fatal_why); return 3; }
    return 0;
}
