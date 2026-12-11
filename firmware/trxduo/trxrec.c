/* trxrec: five I/Q channels from the TRX-Duo's FPGA receiver, recorded to files.
 *
 * Runs on a TRX-Duo (two Cortex-A9 cores, 16-bit ADC at 125 MSPS) booted
 * with the red-pitaya-notes image built for it (github.com/fventuri/
 * red-pitaya-notes, branch TRX-duo), with its sdr_receiver_trx_duo.bit
 * loaded. That is Pavel Demin's sdr_receiver with the ADC width changed
 * from 14 to 16 bits. The design has eight receivers on the 125 MHz
 * ADC clock, each an oscillator, a mixer and filters down to 48 kSPS, and a
 * FIFO of 2048 frames; a frame is one sample of all eight, I and Q as
 * 32-bit floats (64 bytes). The stock server sdr-receiver sends the FIFO
 * to a network client. This program takes its place and reads the FIFO
 * itself, for two reasons:
 *
 *   - when the FIFO fills, the FPGA drops frames. The stock server then
 *     resets the FIFO and carries on, and nothing tells the client. Here
 *     the same event is counted and marked in the files (a "gap");
 *   - the oscillators are set to the nearest step of 125 MHz / 2^32, and
 *     the setting is written to meta.json.
 *
 * Channels (receiver 0 to 4; receivers 5 to 7 are not used):
 *
 *   wwv5, wwv10, wwv15   5, 10, 15 MHz        filtered to 16 kSPS (decim.h)
 *   b30, b15             10.125, 21.125 MHz   as they come, 48 kSPS
 *
 * All samples become int16: file value = gain x the FPGA's float value,
 * rounded; samples beyond int16 are clipped and counted.
 *
 * Threads. The reader (this program's main thread: real-time priority, on
 * the second core) polls the FIFO's fill count, takes whole frames, filters
 * and converts them and queues the result. The writer thread (ordinary
 * priority) puts the queue into the files; see ../common/iqfiles.h. The
 * reader never touches the drive.
 *
 * Gaps. When the fill count reaches 2048 frames may have been dropped. The
 * reader then resets the FIFO (what was in it is lost too), ends the
 * current data files and restarts the WWV filter, so every data file holds
 * consecutive samples. A line in index.jsonl gives the count of input
 * frames kept before the gap and an estimate of the frames lost, from the
 * system's monotonic clock. The FPGA's oscillators and filters are not
 * reset, so the carriers' phases run on through a gap.
 *
 * Build: see build.sh. No libraries beyond libc. On another machine it
 * builds without the FPGA part, for check_trxrec.py (-i).
 */
#define _GNU_SOURCE
#include <math.h>
#include <signal.h>
#include <sys/mman.h>

#include "../common/iqfiles.h"
#include "decim.h"

#define ADC_HZ 125000000.0
#define FS_HZ 48000.0                 /* frames per second: 125 MHz / 1000 x 24/25 x 2/5 */
#define RX_RATE 1000                  /* the FPGA's setting for 48 kSPS */
#define NDDC 8
#define FRAME_FLOATS (2 * NDDC)
#define FIFO_FRAMES 2048
#define MAX_BATCH 1024                /* frames taken from the FIFO at once */
#define MIN_BATCH 24                  /* with fewer waiting, sleep a millisecond */
#define MAX_GAPS_PER_REPORT 20
#define NCH 5

struct channel {
    const char *name;
    double rf_hz;           /* nominal frequency at the antenna */
    int beacon;             /* recorded at 48 kSPS; otherwise through the decimating filter */
    int ddc;                /* which of the FPGA's receivers */
    uint32_t pinc;          /* its oscillator's phase increment: frequency = pinc x 125 MHz / 2^32 */
    /* decimating filter: the input samples not yet done with, I and Q interleaved */
    float *hist;
    int fill;
    /* output */
    int16_t *out;
    int out_n, out_cap;
    uint64_t n_out;         /* output samples made */
    /* since the last report */
    uint64_t clips, power_n;
    double power;           /* sum of |x|^2, FPGA float units */
    float peak;             /* largest |I| or |Q|, FPGA float units */
};

static struct channel ch[NCH] = {
    {.name = "wwv5",  .rf_hz = 5e6,         .ddc = 0},
    {.name = "wwv10", .rf_hz = 10e6,        .ddc = 1},
    {.name = "wwv15", .rf_hz = 15e6,        .ddc = 2},
    {.name = "b30",   .rf_hz = 10.125e6,    .ddc = 3, .beacon = 1},
    {.name = "b15",   .rf_hz = 21.125e6,    .ddc = 4, .beacon = 1},
};

/* File value per unit of the FPGA's float output. 2^20 puts the receiver's
 * noise floor at about 4 counts rms in I and in Q of a WWV channel (measured
 * with an antenna, 2026-12-05) and clips at a float value of 1/32. */
static double gain = 1048576.0;
static int input = 1;               /* ADC input, 1 or 2 */

static uint64_t in_count;           /* input frames kept */
static uint64_t gaps, lost_total;   /* gaps, and the estimate of the frames lost in them */

/* ---- conversion and filter ------------------------------------------- */

static inline int16_t to_int16(struct channel *c, double a)
{
    int32_t q = (int32_t)(a + (a >= 0 ? 0.5 : -0.5));
    if (q > 32767) { q = 32767; c->clips++; } else if (q < -32768) { q = -32768; c->clips++; }
    return (int16_t)q;
}

/* one output sample, in FPGA float units */
static inline void emit(struct channel *c, double re, double im)
{
    c->power += re * re + im * im;
    c->power_n++;
    float m = (float)fmax(fabs(re), fabs(im));
    if (m > c->peak) c->peak = m;
    c->out[2 * c->out_n] = to_int16(c, re * gain);
    c->out[2 * c->out_n + 1] = to_int16(c, im * gain);
    c->n_out++;
    if (++c->out_n == c->out_cap) {
        push((int)(c - ch), c->out, c->out_n);
        c->out_n = 0;
    }
}

/* n consecutive frames */
static void process(const float *frames, int n)
{
    for (int k = 0; k < NCH; k++) {
        struct channel *c = &ch[k];
        const float *x = frames + 2 * c->ddc;
        if (c->beacon) {
            for (int i = 0; i < n; i++, x += FRAME_FLOATS) emit(c, x[0], x[1]);
            continue;
        }
        float *h = c->hist + 2 * c->fill;
        for (int i = 0; i < n; i++, x += FRAME_FLOATS) { *h++ = x[0]; *h++ = x[1]; }
        c->fill += n;
        /* y[j] = sum_m decim_h[m] x[DECIM j + m], summed in double in this order */
        int pos = 0;
        for (; pos + DECIM_TAPS <= c->fill; pos += DECIM) {
            const float *p = c->hist + 2 * pos;
            double re = 0, im = 0;
            for (int m = 0; m < DECIM_TAPS; m++) {
                re += (double)decim_h[m] * p[2 * m];
                im += (double)decim_h[m] * p[2 * m + 1];
            }
            emit(c, re, im);
        }
        c->fill -= pos;
        memmove(c->hist, c->hist + 2 * pos, (size_t)c->fill * 2 * sizeof(float));
    }
    in_count += (uint64_t)n;
}

/* what is waiting in the channels' buffers goes to the queue */
static void flush_out(void)
{
    for (int k = 0; k < NCH; k++)
        if (ch[k].out_n) { push(k, ch[k].out, ch[k].out_n); ch[k].out_n = 0; }
}

/* A break in the frames after in_count of them, lost frames missing (an
 * estimate). The data files end here; the filter starts afresh. */
static void gap(long long lost, double uptime_s)
{
    if (lost < 0) lost = 0;
    flush_out();
    for (int k = 0; k < NCH; k++) ch[k].fill = 0;
    gaps++;
    lost_total += (uint64_t)lost;
    struct timeval tv;
    gettimeofday(&tv, NULL);
    char line[320];
    int n = snprintf(line, sizeof line,
        "{\"gap\": %llu, \"input_samples_before\": %llu, \"lost_input_samples_estimate\": %lld, "
        "\"uptime_s\": %.3f, \"unix_time\": %ld.%03ld}\n",
        (unsigned long long)gaps, (unsigned long long)in_count, lost, uptime_s, (long)tv.tv_sec, (long)tv.tv_usec / 1000);
    if (!no_files) push(IQ_MARK, line, n);
    fprintf(stderr, "trxrec: gap %llu after %llu input samples, about %lld lost\n",
            (unsigned long long)gaps, (unsigned long long)in_count, lost);
}

/* ---- metadata -------------------------------------------------------- */

static void write_meta(const char *station)
{
    char p[640];
    snprintf(p, sizeof p, "%s/meta.json", run_dir);
    FILE *f = fopen(p, "w");
    if (!f) { fatal("cannot write meta.json"); return; }
    struct timeval tv;
    gettimeofday(&tv, NULL);
    fprintf(f, "{\n  \"format\": \"trxrec 1\",\n  \"station\": \"%s\",\n", station);
    fprintf(f, "  \"hardware\": \"TRX-Duo, red-pitaya-notes sdr_receiver_trx_duo.bit, ADC input %d\",\n", input);
    fprintf(f, "  \"sample_format\": \"int16 little-endian, I then Q\",\n");
    fprintf(f, "  \"unix_time_at_start\": %ld.%03ld,\n", (long)tv.tv_sec, (long)tv.tv_usec / 1000);
    fprintf(f, "  \"clock_note\": \"all frequencies and rates are in units of the board's own 125 MHz ADC clock\",\n");
    fprintf(f, "  \"adc_clock_hz\": %.1f,\n  \"input_rate_hz\": %.1f,\n", ADC_HZ, FS_HZ);
    fprintf(f, "  \"input_note\": \"an input sample is one frame of the FPGA's FIFO: 48 kSPS, every receiver at once\",\n");
    fprintf(f, "  \"gain\": %.9g,\n  \"gain_note\": \"file value = gain x the FPGA's float output, "
               "unity filter gain in the passband\",\n", gain);
    fprintf(f, "  \"file_seconds\": %d,\n", file_seconds);
    fprintf(f, "  \"channels\": [\n");
    for (int k = 0; k < NCH; k++) {
        struct channel *c = &ch[k];
        int d = c->beacon ? 1 : DECIM;
        fprintf(f, "    {\"name\": \"%s\", \"rf_hz_nominal\": %.6f, \"receiver\": %d, \"nco_num\": %lu, \"nco_den\": 4294967296, "
                "\"nco_hz\": %.6f, \"f_ddc_hz\": %.6f, \"sample_rate_hz\": %.3f, \"decimation\": %d, "
                "\"first_sample_input_time\": %.1f, \"samples_per_file\": %llu}%s\n",
                c->name, c->rf_hz, c->ddc, (unsigned long)c->pinc, c->pinc * ADC_HZ / 4294967296.0,
                c->pinc * ADC_HZ / 4294967296.0, iq_rate[k], d, c->beacon ? 0.0 : (double)DECIM_DELAY,
                (unsigned long long)file_seconds * (unsigned long long)iq_rate[k], k < NCH - 1 ? "," : "");
    }
    fprintf(f, "  ],\n");
    fprintf(f, "  \"time_note\": \"sample k of a channel is centred on input sample first_sample_input_time + k x decimation, "
               "counted at input_rate_hz from the first frame of the capture. After a gap line in index.jsonl the count of "
               "every channel's samples goes on, and sample j after it is centred on input sample input_samples_before + "
               "(the lost samples) + first_sample_input_time + j x decimation. f_ddc_hz was removed by the FPGA's "
               "oscillator, which runs freely: its phase at input sample 0 is not known, and it runs on through gaps\"\n}\n");
    fflush(f); fsync(fileno(f)); fclose(f);
}

/* ---- main ------------------------------------------------------------ */

static void usage(void)
{
    fprintf(stderr,
        "trxrec [-o dir] [-t seconds] [-f file_seconds] [-g gain] [-s station] [-n input] [-r report_s]\n"
        "  -o dir      where to make run_NNNN_trx (default: no files, statistics only)\n"
        "  -t seconds  stop after this long (default: run until killed)\n"
        "  -f seconds  length of each data file (default 3600)\n"
        "  -g gain     file value per unit of the FPGA's float output (default 1048576)\n"
        "  -s station  station name for meta.json (default A)\n"
        "  -n input    ADC input, 1 or 2 (default 1)\n"
        "  -r seconds  statistics interval (default 10)\n"
        "  -i file     test: take frames (16 float32 each) from a file instead of the FPGA\n"
        "  -x n,lost   test, with -i: after n frames act as if the FIFO had overflowed and\n"
        "              the next lost frames of the file were lost\n");
    exit(2);
}

/* one report: a line on stdout and in log.jsonl */
static void report(double uptime, double span, double cpu, unsigned fifo_max, uint64_t in_period, int lost_now, int files)
{
    struct timeval tv;
    gettimeofday(&tv, NULL);
    char line[1200];
    uint64_t clips = 0;
    int n = snprintf(line, sizeof line,
        "{\"unix_time\": %ld.%03ld, \"uptime_s\": %.3f, \"input_samples\": %llu, \"rate_vs_system_clock\": %.7f, "
        "\"cpu_reader\": %.3f, \"fifo_max\": %u, \"lost_samples\": %s, \"gaps\": %llu, "
        "\"lost_input_samples_estimate\": %llu, \"queue_max_kb\": %lu, \"level_db\": {",
        (long)tv.tv_sec, (long)tv.tv_usec / 1000, uptime, (unsigned long long)in_count, in_period / FS_HZ / span,
        cpu / span, fifo_max, lost_now ? "true" : "false", (unsigned long long)gaps, (unsigned long long)lost_total,
        (unsigned long)(q_bytes_max >> 10));
    for (int k = 0; k < NCH; k++)
        n += snprintf(line + n, sizeof line - n, "%s\"%s\": %.1f", k ? ", " : "", ch[k].name,
                      10 * log10(ch[k].power / (ch[k].power_n ? ch[k].power_n : 1) + 1e-30));
    n += snprintf(line + n, sizeof line - n, "}, \"peak\": {");
    for (int k = 0; k < NCH; k++) {
        n += snprintf(line + n, sizeof line - n, "%s\"%s\": %.3g", k ? ", " : "", ch[k].name, ch[k].peak);
        clips += ch[k].clips;
        ch[k].power = 0; ch[k].power_n = 0; ch[k].peak = 0; ch[k].clips = 0;
    }
    n += snprintf(line + n, sizeof line - n, "}, \"file_clips\": %llu", (unsigned long long)clips);
    if (files) n += snprintf(line + n, sizeof line - n, ", \"storage_free_mb\": %ld", (long)storage_free_mb);
    n += snprintf(line + n, sizeof line - n, "}\n");
    fputs(line, stdout); fflush(stdout);
    if (log_fp) push(IQ_LOG, line, n);           /* the writer thread puts it in the file */
    q_bytes_max = 0;
}

int main(int argc, char **argv)
{
    const char *out = NULL, *station = "A", *in_file = NULL;
    double run_s = 0;
    int report_s = 10, o;
    long long x_at = -1, x_lost = 0;
    while ((o = getopt(argc, argv, "o:t:f:g:s:n:r:i:x:")) != -1) {
        switch (o) {
        case 'o': out = optarg; break;
        case 't': run_s = atof(optarg); break;
        case 'f': file_seconds = atoi(optarg); break;
        case 'g': gain = atof(optarg); break;
        case 's': station = optarg; break;
        case 'n': input = atoi(optarg); break;
        case 'r': report_s = atoi(optarg); break;
        case 'i': in_file = optarg; break;
        case 'x': if (sscanf(optarg, "%lld,%lld", &x_at, &x_lost) != 2) usage(); break;
        default: usage();
        }
    }
    if (file_seconds < 1 || report_s < 1 || (input != 1 && input != 2) || !(gain > 0)) usage();
    no_files = !out;
    iq_prog = "trxrec";
    iq_nch = NCH;
    for (int k = 0; k < NCH; k++) {
        struct channel *c = &ch[k];
        c->pinc = (uint32_t)llround(c->rf_hz / ADC_HZ * 4294967296.0);
        iq_name[k] = c->name;
        iq_rate[k] = c->beacon ? FS_HZ : FS_HZ / DECIM;
        c->hist = malloc((size_t)(DECIM_TAPS + MAX_BATCH) * 2 * sizeof(float));
        c->out_cap = (int)(iq_rate[k] / 4);              /* a quarter second */
        c->out = malloc((size_t)c->out_cap * 4);
        if (!c->hist || !c->out) return 1;
    }

    if (out) {
        int n = next_run(out);
        if (n < 0) { fprintf(stderr, "cannot read %s\n", out); return 1; }
        snprintf(run_dir, sizeof run_dir, "%s/run_%04d_trx", out, n);
        if (mkdir(run_dir, 0755) < 0) { perror(run_dir); return 1; }
        if (!in_file && storage_check() < 0) { rmdir(run_dir); return 1; }
        char p[640];
        snprintf(p, sizeof p, "%s/index.jsonl", run_dir);
        index_fp = fopen(p, "w");
        if (!index_fp) { perror(p); return 1; }
        write_meta(station);
        snprintf(p, sizeof p, "%s/log.jsonl", run_dir);
        log_fp = fopen(p, "w");
    }

    static float frames[MAX_BATCH * FRAME_FLOATS];
    pthread_t th;

    if (in_file) {
        /* frames from a file, in batches of uneven sizes */
        static const int sizes[] = {1, 7, 480, MAX_BATCH, 3, 96, 1000, 5, 250};
        FILE *f = fopen(in_file, "rb");
        if (!f) { perror(in_file); return 1; }
        pthread_create(&th, NULL, writer, NULL);
        for (unsigned b = 0;; b++) {
            int want = sizes[b % (sizeof sizes / sizeof *sizes)];
            if (x_at >= 0 && (long long)in_count < x_at && (long long)in_count + want > x_at) want = (int)(x_at - (long long)in_count);
            size_t n = fread(frames, sizeof(float) * FRAME_FLOATS, (size_t)want, f);
            if (n == 0) break;
            process(frames, (int)n);
            if (x_at >= 0 && (long long)in_count == x_at) {
                gap(x_lost, 0.0);
                fseek(f, (long)(x_lost * (long long)(sizeof(float) * FRAME_FLOATS)), SEEK_CUR);
                x_at = -1;
            }
        }
        fclose(f);
        flush_out();
        stop_flag = 1; pthread_cond_broadcast(&q_cv); pthread_join(th, NULL);
        if (index_fp) fclose(index_fp);
        if (log_fp) fclose(log_fp);
        return fatal_flag ? 3 : 0;
    }

#ifndef __linux__
    (void)run_s; (void)report; (void)on_signal; (void)now_mono; (void)my_cpu; (void)pin;
    fprintf(stderr, "trxrec: without -i this runs only on the board\n");
    return 1;
#else
    int fd = open("/dev/mem", O_RDWR);
    if (fd < 0) { perror("/dev/mem"); return 1; }
    long page = sysconf(_SC_PAGESIZE);
    volatile uint8_t *cfg = mmap(NULL, (size_t)page, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0x40000000);
    volatile uint8_t *sts = mmap(NULL, (size_t)page, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0x41000000);
    volatile uint32_t *fifo = mmap(NULL, (size_t)page, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0x42000000);
    if (cfg == MAP_FAILED || sts == MAP_FAILED || fifo == MAP_FAILED) { perror("mmap"); return 1; }
    volatile uint8_t *rx_rst = cfg + 0, *rx_sel = cfg + 1;
    volatile uint16_t *rx_rate = (volatile uint16_t *)(cfg + 2);
    volatile uint32_t *rx_freq = (volatile uint32_t *)(cfg + 4);
    volatile uint16_t *rx_cntr = (volatile uint16_t *)(sts + 0);

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    mlockall(MCL_CURRENT | MCL_FUTURE);

    /* The receivers, with the FIFO held in reset while their filters settle.
     * The three that are not recorded get the stock server's 600 kHz. */
    *rx_rst &= (uint8_t)~1;
    *rx_sel = input == 2 ? 0xff : 0x00;
    *rx_rate = RX_RATE;
    for (int i = 0; i < NDDC; i++) rx_freq[i] = (uint32_t)llround(600000.0 / ADC_HZ * 4294967296.0);
    for (int k = 0; k < NCH; k++) rx_freq[ch[k].ddc] = ch[k].pinc;
    usleep(200000);

    pthread_create(&th, NULL, writer, NULL);      /* the writer stays an ordinary thread */
    pin(pthread_self(), 1, 60);

    *rx_rst |= 1;
    double t_start = now_mono(), t_report = t_start + report_s, t_data = t_start;
    double cpu_last = my_cpu();
    uint64_t in_last = 0, lost_last = 0, gaps_last = 0;
    uint64_t seg_read = 0;                        /* frames taken since the FIFO's last reset */
    double ref_t = t_start, ref_p = 0;            /* at ref_t the FPGA had made ref_p frames since that reset */
    unsigned fifo_max = 0;

    while (!stop_flag) {
        unsigned n = *rx_cntr;
        double t = now_mono();
        if (n >= FIFO_FRAMES) {
            /* Full: frames may have been dropped. Start again from empty. */
            *rx_rst &= (uint8_t)~1;
            *rx_rst |= 1;
            double t_reset = now_mono();
            gap(llround(ref_p + FS_HZ * (t_reset - ref_t) - (double)seg_read), t_reset - t_start);
            seg_read = 0; ref_t = t_reset; ref_p = 0;
            fifo_max = FIFO_FRAMES;
            if (gaps - gaps_last > MAX_GAPS_PER_REPORT) { fatal("the FIFO keeps overflowing (the program does not keep up)"); break; }
            continue;
        }
        if (n > fifo_max) fifo_max = n;
        ref_t = t; ref_p = (double)(seg_read + n);
        if (n >= MIN_BATCH) {
            if (n > MAX_BATCH) n = MAX_BATCH;
            /* every read of the FIFO's address takes its next 32-bit word */
            uint32_t *w = (uint32_t *)frames;
            for (unsigned i = 0; i < n * FRAME_FLOATS; i++) w[i] = *fifo;
            process(frames, (int)n);
            seg_read += n;
            t_data = t;
        } else {
            if (t - t_data > 2.0) { fatal("no samples for 2 s (is sdr_receiver_trx_duo.bit loaded?)"); break; }
            usleep(1000);
        }

        if (t >= t_report) {
            double cpu = my_cpu(), span = t - (t_report - report_s);
            report(t - t_start, span, cpu - cpu_last, fifo_max, in_count - in_last + (lost_total - lost_last),
                   gaps != gaps_last, out != NULL);
            cpu_last = cpu; in_last = in_count; lost_last = lost_total; gaps_last = gaps; fifo_max = 0;
            t_report += report_s;
        }
        if (run_s > 0 && t - t_start >= run_s) break;
    }

    *rx_rst &= (uint8_t)~1;
    flush_out();
    stop_flag = 1;
    pthread_cond_broadcast(&q_cv);
    pthread_join(th, NULL);
    if (log_fp) {
        fprintf(log_fp, "{\"end\": \"%s\", \"input_samples\": %llu, \"gaps\": %llu, \"lost_input_samples_estimate\": %llu}\n",
                fatal_flag ? fatal_why : "stopped", (unsigned long long)in_count, (unsigned long long)gaps,
                (unsigned long long)lost_total);
        fsync(fileno(log_fp)); fclose(log_fp);
    }
    if (index_fp) { fsync(fileno(index_fp)); fclose(index_fp); }
    if (fatal_flag) { fprintf(stderr, "trxrec: %s\n", fatal_why); return 3; }
    return 0;
#endif
}
