/* plutoddc: five narrow I/Q channels from one AD9361 capture, recorded to files.
 *
 * Runs on the PlutoSky R2 (Zynq 7020, two Cortex-A9 cores, Linux, stock
 * Pluto firmware). The radio is set by radio_setup.sh: RX LO 137.5 MHz,
 * 20 MSPS, both integer settings of the 40 MHz reference. Behind a
 * 125 MHz upconverter the five tones sit at exact fractions of the sample
 * rate:
 *
 *   wwv5   130.000 MHz   -3/8
 *   wwv10  135.000 MHz   -1/8
 *   b30    135.125 MHz   -19/160
 *   wwv15  140.000 MHz   +1/8
 *   b15    146.125 MHz   +69/160      (125 + 21.125 MHz)
 *
 * (Until 2026-12-06 the second beacon was at 10*76/42 MHz and the capture
 * was 16.25 MSPS at 136.25 MHz, which does not reach 146.125 MHz; see
 * docs/plans/pluto_21125_beacon.md.)
 *
 * Two threads share the work, one per core:
 *
 *   capture  takes the blocks of 12-bit samples from the kernel and rounds
 *            them to 8 bits, I and Q apart. Each hop of 80 samples is a
 *            row of 5 x 16 samples, so that every vector the dsp thread
 *            loads is aligned;
 *   dsp      stage 1 and stage 2, below.
 *
 * Everything is integer arithmetic in NEON. On this processor a vector
 * load or store costs about as much as three multiplies, so the work is
 * arranged to keep its sums in registers and to load each byte once.
 *
 * Stage 1 (8-bit samples, 8-bit window) decimates by 80 to 250 kSPS with a
 * window of 4 x 80 samples. With x0..x3 the four rows of samples under the
 * window and w0..w3 the pieces of the window, it forms, 16 bits wide,
 *
 *   s = w0 x0 + w1 x1 + w2 x2 + w3 x3      (the window folded modulo 80)
 *   g = w0 x0 - w1 x1 + w2 x2 - w3 x3      (the same with alternating sign)
 *
 * and folds both modulo 16 over the five sub-rows k of a row, each term
 * divided by 8 and rounded so that the sums stay in 16 bits:
 *
 *   G = sum s_k                             the three WWV tones (bins -6, -2, 2 of 16)
 *   P = sum g_k e^(+j 2 pi k / 10)          b15 (+69/160); its conjugate
 *                                           fold serves b30 (-19/160)
 *
 * A 16-point product with a table then gives each channel. All of this is
 * linear, so it is done for the I samples and for the Q samples apart, the
 * same code for both, and the two results are added as D(I) + j D(Q). The
 * rounding adds noise about 25 dB below the rounding of the samples to
 * 8 bits themselves.
 *
 * Stage 2 (16-bit samples and taps, 32-bit sums) is one FIR per channel, to
 * 50 kSPS (beacons) or 10 kSPS (WWV). Every filter is symmetric, so every
 * delay is constant.
 *
 * The local oscillator of every channel is exp(-j 2 pi f n), n counted from
 * the first sample of the capture, so the channels are phase- and
 * sample-aligned with each other.
 *
 * Storage. The files can go to a USB drive (see record_usb.sh). A flash
 * drive can hold a write for a second or more, and the kernel keeps only a
 * quarter second of samples, so the capture and dsp threads never touch the
 * drive: data and log lines go through a queue to the writer thread. The
 * writer syncs every 10 s, so a power cut or a pulled drive costs at most
 * that much, and it stops the recording cleanly before the drive is full.
 * That part is shared with the TRX-Duo recorder: ../common/iqfiles.h.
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
#include <sys/statvfs.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>
#ifdef __linux__
#include <sys/vfs.h>
#endif

#include "filters.h"
#include "../common/iqfiles.h"

#define FS_HZ 20000000.0
#define LO_HZ 137500000.0
#define UPCONVERTER_HZ 125000000.0
#define D1 80
#define L1 320
#define PRE_ROWS 3                    /* rows of the previous slab ahead of a slab */
#define MAX_HOPS 4096
#define BATCH 256                     /* hops of stage 1 between runs of stage 2 */
#define NSLAB 4
#define NCH 5

#if STAGE1_LEN != L1 || ROW != 80 || DOT_SCALE != 2048
#error "stage 1 tables"
#endif

enum { WWV5, WWV10, WWV15, B30, B15 };

struct channel {
    const char *name;
    long num, den;          /* NCO frequency = num/den of the sample rate */
    double rf_hz;           /* nominal frequency at the antenna */
    int beacon;
    /* stage 2 */
    const int16_t *hr;      /* taps, padded with zeros to taps8 */
    int taps, taps8, d2;
    double scale;           /* sum of taps x samples, over 32 -> file units */
    int16_t *z;             /* stage 1 output, re and im interleaved: sample / 128 */
    int fill, pos, cap;
    /* output */
    int16_t *out;
    int out_n, out_cap;
    uint64_t n_out;         /* output samples made */
    uint64_t clips;
    uint64_t power;         /* sum |y|^2 in file units since the last hand-over */
    uint64_t power_n;
};

static struct channel ch[NCH] = {
    [WWV5]  = {.name = "wwv5",  .num = -3,  .den = 8,   .rf_hz = 5e6},
    [WWV10] = {.name = "wwv10", .num = -1,  .den = 8,   .rf_hz = 10e6},
    [WWV15] = {.name = "wwv15", .num = 1,   .den = 8,   .rf_hz = 15e6},
    [B30]   = {.name = "b30",   .num = -19, .den = 160, .rf_hz = 10.125e6, .beacon = 1},
    [B15]   = {.name = "b15",   .num = 69,  .den = 160, .rf_hz = 21.125e6, .beacon = 1},
};

static double gain = 16.0;          /* file value per 12-bit ADC count */

/* ---- stage 2 --------------------------------------------------------- */

/* one output: re, im are the sums of taps x samples over 32 */
static inline void emit(struct channel *c, int32_t re, int32_t im)
{
    double ar = re * c->scale, ai = im * c->scale;
    int32_t qr = (int32_t)(ar + (ar >= 0 ? 0.5 : -0.5)), qi = (int32_t)(ai + (ai >= 0 ? 0.5 : -0.5));
    if (qr > 32767) { qr = 32767; c->clips++; } else if (qr < -32768) { qr = -32768; c->clips++; }
    if (qi > 32767) { qi = 32767; c->clips++; } else if (qi < -32768) { qi = -32768; c->clips++; }
    c->power += (uint64_t)(qr * qr) + (uint64_t)(qi * qi);
    c->power_n++;
    c->out[2 * c->out_n] = (int16_t)qr;
    c->out[2 * c->out_n + 1] = (int16_t)qi;
    c->n_out++;
    if (++c->out_n == c->out_cap) {
        push((int)(c - ch), c->out, c->out_n);
        c->out_n = 0;
    }
}

/* Eight 32-bit lanes, each over 32 and rounded, summed: it fits 32 bits. */
static inline int32x4_t over32(int32x4_t a, int32x4_t b)
{
    return vaddq_s32(vrshrq_n_s32(a, 5), vrshrq_n_s32(b, 5));
}

/* [sum of the lanes of a, sum of the lanes of b] */
static inline int32x2_t sums(int32x4_t a, int32x4_t b)
{
    return vpadd_s32(vadd_s32(vget_low_s32(a), vget_high_s32(a)), vadd_s32(vget_low_s32(b), vget_high_s32(b)));
}

/* Every output the samples so far allow. Run once per BATCH hops, one
 * channel after the other, so that a channel's samples and taps stay in the
 * first-level cache while it is worked on. The taps are scaled so that no
 * 32-bit lane can overflow (design_filters.py); each lane takes every
 * eighth tap. */
static void stage2_run(struct channel *c)
{
    const int16_t *hr = c->hr;
    const int taps8 = c->taps8;
    const int32x4_t zero = vdupq_n_s32(0);
    while (c->fill - c->pos >= c->taps) {
        const int16_t *z = c->z + 2 * c->pos;
        int32x4_t r0 = zero, r1 = zero, i0 = zero, i1 = zero;
        for (int j = 0; j < taps8; j += 8) {
            int16x8_t h = vld1q_s16(hr + j);
            int16x8x2_t v = vld2q_s16(z + 2 * j);
            r0 = vmlal_s16(r0, vget_low_s16(h), vget_low_s16(v.val[0]));
            i0 = vmlal_s16(i0, vget_low_s16(h), vget_low_s16(v.val[1]));
            r1 = vmlal_s16(r1, vget_high_s16(h), vget_high_s16(v.val[0]));
            i1 = vmlal_s16(i1, vget_high_s16(h), vget_high_s16(v.val[1]));
        }
        int32x2_t ri = sums(over32(r0, r1), over32(i0, i1));
        emit(c, vget_lane_s32(ri, 0), vget_lane_s32(ri, 1));
        c->pos += c->d2;
    }
    int keep = c->fill - c->pos;
    memmove(c->z, c->z + 2 * c->pos, (size_t)keep * 2 * sizeof(int16_t));
    c->fill = keep;
    c->pos = 0;
}

static void stage2_all(void)
{
    for (int c = 0; c < NCH; c++) stage2_run(&ch[c]);
}

/* ---- stage 1 --------------------------------------------------------- */

static uint64_t hop_count;          /* stage 1 outputs made */
static unsigned skip_hops = 3;      /* the first window must start at sample 0 */

#define INLINE static inline __attribute__((always_inline))
#define LO(v) vget_low_s16(v)
#define HI(v) vget_high_s16(v)

/* [sum f c, sum f s] over the 16 places of f, for the I plane; for the Q
 * plane, whose samples count as j times themselves, [-sum f s, sum f c] */
INLINE int32x2_t dot_real(int16x8_t fl, int16x8_t fh, const int16_t *t, int q)
{
    int16x8_t cl = vld1q_s16(t), chh = vld1q_s16(t + 8), sl = vld1q_s16(t + 16), sh = vld1q_s16(t + 24);
    int32x4_t c0 = vmull_s16(LO(fl), LO(cl)), s0 = vmull_s16(LO(fl), LO(sl));
    int32x4_t c1 = vmull_s16(HI(fl), HI(cl)), s1 = vmull_s16(HI(fl), HI(sl));
    c0 = vmlal_s16(c0, LO(fh), LO(chh));
    s0 = vmlal_s16(s0, LO(fh), LO(sh));
    c1 = vmlal_s16(c1, HI(fh), HI(chh));
    s1 = vmlal_s16(s1, HI(fh), HI(sh));
    int32x4_t c = vaddq_s32(c0, c1), s = vaddq_s32(s0, s1);
    return q ? sums(vnegq_s32(s), c) : sums(c, s);
}

/* the same for the complex sums pa + j pb: (pa + j pb)(c + j s), or with
 * conj set (pa - j pb)(c + j s) */
INLINE int32x2_t dot_complex(int16x8_t al, int16x8_t ah, int16x8_t bl, int16x8_t bh, const int16_t *t, int q, int conj)
{
    int16x8_t cl = vld1q_s16(t), chh = vld1q_s16(t + 8), sl = vld1q_s16(t + 16), sh = vld1q_s16(t + 24);
    int32x4_t r0 = vmull_s16(LO(al), LO(cl)), i0 = vmull_s16(LO(al), LO(sl));
    int32x4_t r1 = vmull_s16(HI(al), HI(cl)), i1 = vmull_s16(HI(al), HI(sl));
    r0 = vmlal_s16(r0, LO(ah), LO(chh));
    i0 = vmlal_s16(i0, LO(ah), LO(sh));
    r1 = vmlal_s16(r1, HI(ah), HI(chh));
    i1 = vmlal_s16(i1, HI(ah), HI(sh));
    if (conj) {
        r0 = vmlal_s16(r0, LO(bl), LO(sl));
        i0 = vmlsl_s16(i0, LO(bl), LO(cl));
        r1 = vmlal_s16(r1, HI(bl), HI(sl));
        i1 = vmlsl_s16(i1, HI(bl), HI(cl));
        r0 = vmlal_s16(r0, LO(bh), LO(sh));
        i0 = vmlsl_s16(i0, LO(bh), LO(chh));
        r1 = vmlal_s16(r1, HI(bh), HI(sh));
        i1 = vmlsl_s16(i1, HI(bh), HI(chh));
    } else {
        r0 = vmlsl_s16(r0, LO(bl), LO(sl));
        i0 = vmlal_s16(i0, LO(bl), LO(cl));
        r1 = vmlsl_s16(r1, HI(bl), HI(sl));
        i1 = vmlal_s16(i1, HI(bl), HI(cl));
        r0 = vmlsl_s16(r0, LO(bh), LO(sh));
        i0 = vmlal_s16(i0, LO(bh), LO(chh));
        r1 = vmlsl_s16(r1, HI(bh), HI(sh));
        i1 = vmlal_s16(i1, HI(bh), HI(chh));
    }
    int32x4_t re = vaddq_s32(r0, r1), im = vaddq_s32(i0, i1);
    return q ? sums(vnegq_s32(im), re) : sums(re, im);
}

/* one [re, im] pair of v (lane 0 or 1) to a channel's stage 2 input */
#define put2(c, v, lane)                                                                   \
    do {                                                                                   \
        vst1_lane_s32((int32_t *)(void *)((c)->z + 2 * (c)->fill), vreinterpret_s32_s16(v), lane); \
        (c)->fill++;                                                                       \
    } while (0)

/* A channel's sum from one plane. The I plane's is set aside; the Q plane's
 * is added to it and the total goes to stage 2. The totals are 256 x the
 * windowed samples; 1/128 of those is kept, in 16 bits. */
INLINE void finish(int c, int32x2_t d, int q, int32_t part[NCH][2])
{
    if (!q) {
        vst1_s32(part[c], d);
        return;
    }
    d = vadd_s32(d, vld1_s32(part[c]));
    int16x4_t z = vqrshrn_n_s32(vcombine_s32(d, d), 15);
    put2(&ch[c], z, 0);
}

/* One plane of one window: its share of the five channels' sums.
 * x: four rows, oldest first; w: the window, [sub-row][piece][16];
 * fk: the constants of the fold, [sub-row][4]; q: 0 for the I plane, 1 for
 * the Q plane. The loops are kept as loops on purpose: unrolled, the
 * compiler mixes the sub-rows and runs out of registers. */
INLINE void plane(const int8_t *x, const int8_t *w, const int16_t *fk, const int16_t *twwv, const int16_t *t30,
                  const int16_t *t15, int q, int32_t part[NCH][2])
{
    int16x8_t gl = vdupq_n_s16(0), gh = gl, pal = gl, pah = gl, pbl = gl, pbh = gl;
#if defined(__arm__)
    /* The loop below in assembly, for the Cortex-A9: left to itself the
     * compiler loads all eight vectors first and then has no registers left
     * for the sums. The order also keeps each result away from its first
     * use by as long as the NEON pipeline needs. q0-q7 are scratch. */
    {
        const int8_t *x0 = x, *x1 = x + ROW, *x2 = x + 2 * ROW, *x3 = x + 3 * ROW;
        int n = 5;
        __asm__ volatile(
            "1:\n"
            "vld1.8   {d0, d1}, [%[w]:128]!\n"          /* w0 */
            "vld1.8   {d2, d3}, [%[x0]:128]!\n"
            "vld1.8   {d4, d5}, [%[w]:128]!\n"          /* w1 */
            "vld1.8   {d6, d7}, [%[x1]:128]!\n"
            "vmull.s8 q4, d0, d2\n"                     /* ul */
            "vmull.s8 q5, d1, d3\n"                     /* uh */
            "vld1.8   {d0, d1}, [%[w]:128]!\n"          /* w2 */
            "vld1.8   {d2, d3}, [%[x2]:128]!\n"
            "vmull.s8 q6, d4, d6\n"                     /* vl */
            "vmull.s8 q7, d5, d7\n"                     /* vh */
            "vld1.8   {d4, d5}, [%[w]:128]!\n"          /* w3 */
            "vld1.8   {d6, d7}, [%[x3]:128]!\n"
            "vmlal.s8 q4, d0, d2\n"
            "vmlal.s8 q5, d1, d3\n"
            "vld1.16  {d0}, [%[fk]:64]!\n"              /* the fold constants of this sub-row */
            "vmlal.s8 q6, d4, d6\n"
            "vmlal.s8 q7, d5, d7\n"
            "vsub.i16 q2, q4, q6\n"                     /* dl */
            "vadd.i16 q1, q4, q6\n"                     /* sl */
            "vsub.i16 q3, q5, q7\n"                     /* dh */
            "vadd.i16 q4, q5, q7\n"                     /* sh */
            "vqrdmulh.s16 q5, q2, d0[0]\n"
            "vqrdmulh.s16 q6, q3, d0[0]\n"
            "vrsra.s16 %q[gl], q1, #3\n"
            "vrsra.s16 %q[gh], q4, #3\n"
            "vqrdmulh.s16 q2, q2, d0[1]\n"
            "vqrdmulh.s16 q3, q3, d0[1]\n"
            "vadd.i16 %q[pal], %q[pal], q5\n"
            "vadd.i16 %q[pah], %q[pah], q6\n"
            "vadd.i16 %q[pbl], %q[pbl], q2\n"
            "vadd.i16 %q[pbh], %q[pbh], q3\n"
            "subs     %[n], %[n], #1\n"
            "bne      1b\n"
            : [gl] "+w"(gl), [gh] "+w"(gh), [pal] "+w"(pal), [pah] "+w"(pah), [pbl] "+w"(pbl), [pbh] "+w"(pbh),
              [w] "+r"(w), [fk] "+r"(fk), [x0] "+r"(x0), [x1] "+r"(x1), [x2] "+r"(x2), [x3] "+r"(x3), [n] "+r"(n)
            :
            : "q0", "q1", "q2", "q3", "q4", "q5", "q6", "q7", "cc");
    }
#else
#pragma clang loop unroll(disable)
    for (int k = 0; k < 5; k++, x += 16, w += 64, fk += 4) {
        /* u = w0 x0 + w2 x2, v = w1 x1 + w3 x3 for the 16 places of sub-row k */
        int8x16_t w0 = vld1q_s8(w), x0 = vld1q_s8(x);
        int16x8_t ul = vmull_s8(vget_low_s8(w0), vget_low_s8(x0));
        int16x8_t uh = vmull_s8(vget_high_s8(w0), vget_high_s8(x0));
        int8x16_t w1 = vld1q_s8(w + 16), x1 = vld1q_s8(x + ROW);
        int16x8_t vl = vmull_s8(vget_low_s8(w1), vget_low_s8(x1));
        int16x8_t vh = vmull_s8(vget_high_s8(w1), vget_high_s8(x1));
        int8x16_t w2 = vld1q_s8(w + 32), x2 = vld1q_s8(x + 2 * ROW);
        ul = vmlal_s8(ul, vget_low_s8(w2), vget_low_s8(x2));
        uh = vmlal_s8(uh, vget_high_s8(w2), vget_high_s8(x2));
        int8x16_t w3 = vld1q_s8(w + 48), x3 = vld1q_s8(x + 3 * ROW);
        vl = vmlal_s8(vl, vget_low_s8(w3), vget_low_s8(x3));
        vh = vmlal_s8(vh, vget_high_s8(w3), vget_high_s8(x3));
        int16x4_t t = vld1_s16(fk);
        int16x8_t dl = vsubq_s16(ul, vl), dh = vsubq_s16(uh, vh);
        gl = vrsraq_n_s16(gl, vaddq_s16(ul, vl), 3);
        gh = vrsraq_n_s16(gh, vaddq_s16(uh, vh), 3);
        pal = vaddq_s16(pal, vqrdmulhq_lane_s16(dl, t, 0));
        pah = vaddq_s16(pah, vqrdmulhq_lane_s16(dh, t, 0));
        pbl = vaddq_s16(pbl, vqrdmulhq_lane_s16(dl, t, 1));
        pbh = vaddq_s16(pbh, vqrdmulhq_lane_s16(dh, t, 1));
    }
#endif
#pragma clang loop unroll(disable)
    for (int c = WWV5; c <= WWV15; c++, twwv += 32) finish(c, dot_real(gl, gh, twwv, q), q, part);
    finish(B30, dot_complex(pal, pah, pbl, pbh, t30, q, 1), q, part);
    finish(B15, dot_complex(pal, pah, pbl, pbh, t15, q, 0), q, part);
}

/* hops windows; window h is the four rows from xi + ROW h */
static void process(const int8_t *xi, const int8_t *xq, int hops)
{
    /* The tables are constants, and the compiler, seeing their contents,
     * rearranges the vector code around the zeros in them and runs out of
     * registers. Hide the contents from it. */
    const int8_t *w = stage1_w;
    const int16_t *fk = fold_k, *twwv = dot_wwv, *tb30 = dot_b30, *tb15 = dot_b15;
    __asm__ volatile("" : "+r"(w), "+r"(fk), "+r"(twwv), "+r"(tb30), "+r"(tb15));
    int pending = 0;
    for (int hop = 0; hop < hops; hop++, xi += ROW, xq += ROW) {
        if (skip_hops) { skip_hops--; continue; }
        const int16_t *t30 = tb30 + 32 * (hop_count & 1), *t15 = tb15 + 32 * (hop_count & 1);
        hop_count++;
        int32_t part[NCH][2] __attribute__((aligned(16)));
        plane(xi, w, fk, twwv, t30, t15, 0, part);
        plane(xq, w, fk, twwv, t30, t15, 1, part);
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
static uint64_t st_power[NCH], st_power_n[NCH], st_clips;
static double st_dsp_cpu;           /* CPU seconds used by the dsp thread */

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
 * rows: each 16 samples become 16 bytes of I and 16 bytes of Q. */
static void narrow(const int16_t *iq, int hops, int8_t *di, int8_t *dq)
{
    int8x16_t pk = vdupq_n_s8(0);
    const int subs = hops * 5;
    const int8_t *i0 = di, *q0 = dq;
    for (int j = 0; j < subs; j++, iq += 32, di += 16, dq += 16) {
        int16x8x2_t a = vld2q_s16(iq), b = vld2q_s16(iq + 16);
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
    for (int j = 0; j < 16 * m; j++) ss += i0[j] * i0[j] + q0[j] * q0[j];
    adc_sumsq += (double)ss; adc_n += (uint64_t)m * 16;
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

/* ---- main ------------------------------------------------------------ */

static void usage(void)
{
    fprintf(stderr,
        "plutoddc [-o dir] [-t seconds] [-f file_seconds] [-g gain] [-s station] [-r report_s] [-b seconds]\n"
        "  -o dir      where to make run_NNNN_pluto (default: no files, statistics only);\n"
        "              for a USB drive use record_usb.sh, which also remounts it\n"
        "  -t seconds  stop after this long (default: run until killed)\n"
        "  -f seconds  length of each data file (default 3600)\n"
        "  -g gain     file value per 12-bit ADC count (default 16)\n"
        "  -r seconds  statistics interval (default 10)\n"
        "  -B hops     capture block, in units of 80 samples (default 1024, at most %d)\n"
        "  -N blocks   capture blocks in the kernel's queue (default 64)\n"
        "  -b seconds  benchmark: process this much noise from memory, no radio\n"
        "  -i file     test: take int16 I/Q from a file instead of the radio\n", MAX_HOPS);
    exit(2);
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
    /* Stage 2 sees the windowed 8-bit samples over 128, times its taps'
     * scale, and hands on its sums over 32. One 8-bit count is 16 on the
     * 12-bit scale, and the window's sum is STAGE1_SUM. */
    const double unit = gain * 16.0 * 128.0 * 32.0 / STAGE1_SUM;
    iq_prog = "plutoddc";
    iq_nch = NCH;
    for (int c = 0; c < NCH; c++) {
        struct channel *k = &ch[c];
        k->d2 = k->beacon ? 5 : 25;
        iq_name[c] = k->name;
        iq_rate[c] = FS_HZ / D1 / k->d2;
        if (k->beacon) { k->hr = stage2_beacon; k->taps = STAGE2_BEACON_LEN; k->scale = unit / STAGE2_BEACON_SCALE; }
        else { k->hr = stage2_wwv; k->taps = STAGE2_WWV_LEN; k->scale = unit / STAGE2_WWV_SCALE; }
        k->taps8 = (k->taps + 7) & ~7;
        k->cap = k->taps8 + BATCH;
        k->z = calloc(((size_t)k->cap + 8) * 2, sizeof(int16_t));
        k->out_cap = (int)(FS_HZ / D1 / k->d2 / 4);      /* a quarter second */
        k->out = malloc((size_t)k->out_cap * 4);
        if (!k->z || !k->out) return 1;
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
        snprintf(run_dir, sizeof run_dir, "%s/run_%04d_pluto", out, n);
        if (mkdir(run_dir, 0755) < 0) { perror(run_dir); return 1; }
        if (!in_file && storage_check() < 0) { rmdir(run_dir); return 1; }
        char p[640];
        snprintf(p, sizeof p, "%s/index.jsonl", run_dir);
        index_fp = fopen(p, "w");
        if (!index_fp) { perror(p); return 1; }
        write_meta(station);
    }
    char p[640];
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
                pw[c] = (double)st_power[c] / (st_power_n[c] ? st_power_n[c] : 1);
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
            n += snprintf(line + n, sizeof line - n, "}, \"file_clips\": %llu", (unsigned long long)clips);
            if (out) n += snprintf(line + n, sizeof line - n, ", \"storage_free_mb\": %ld", (long)storage_free_mb);
            n += snprintf(line + n, sizeof line - n, "}\n");
            fputs(line, stdout); fflush(stdout);
            if (log_fp) push(IQ_LOG, line, n);       /* the writer thread puts it in the file */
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
