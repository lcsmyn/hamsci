/* iqfiles.h: what the recorders share. Writing I/Q files through a queue,
 * the checks on the storage, and a few helpers for threads and clocks.
 *
 * Included once by a recorder (plutosky/plutoddc.c, trxduo/trxrec.c), which
 * fills in iq_prog, iq_nch, iq_name[] and iq_rate[] before it starts the
 * writer thread.
 *
 * The files of a run, in run_dir (out/run_NNNN_<sdr>; the recorder adds its
 * own ending, so that runs of different boards can share a folder):
 *
 *   <channel>_<seq>.iq   int16 little-endian, I then Q; file_seconds of
 *                        samples each
 *   index.jsonl          one line per data file as it is opened: its name,
 *                        channel and the count of its first sample; and
 *                        one line per mark (see push)
 *   log.jsonl            the recorder's reports, and the reason it ended
 *   meta.json            written by the recorder
 *
 * A flash drive can hold a write for a second or more, so the threads that
 * take samples never touch the drive: data and log lines go through a
 * queue to the writer thread. The writer syncs every 10 s, so a power cut
 * or a pulled drive costs at most that much, and it stops the recording
 * before the drive is full.
 */
#ifndef IQFILES_H
#define IQFILES_H

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>
#ifdef __linux__
#include <sys/vfs.h>
#endif

#define IQ_MAX_CH 8
#define RESERVE_MB 64                 /* stop recording when less than this is free */
#define QUEUE_LIMIT_MB 96             /* give up when this much waits to be written */

#define IQ_LOG (-1)                   /* push: a line for log.jsonl */
#define IQ_MARK (-2)                  /* push: a line for index.jsonl that ends the open data files */

static const char *iq_prog = "recorder";    /* for messages */
static int iq_nch;
static const char *iq_name[IQ_MAX_CH];
static double iq_rate[IQ_MAX_CH];            /* samples per second of each channel */

struct item {
    struct item *next;
    int c, n;               /* channel and complex samples, or IQ_LOG / IQ_MARK and the bytes of a line */
    int16_t data[];
};

static pthread_mutex_t q_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t q_cv = PTHREAD_COND_INITIALIZER;
static struct item *q_head, *q_tail;
static size_t q_bytes, q_bytes_max;
static volatile int stop_flag, fatal_flag;
static const char *fatal_why = "";

static char run_dir[512];
static FILE *index_fp, *log_fp;
static volatile long storage_free_mb = -1;      /* as of the writer's last sync */
static int file_seconds = 3600;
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

static size_t item_bytes(const struct item *it) { return it->c < 0 ? (size_t)it->n : (size_t)it->n * 4; }

/* n complex samples of channel c; or (c = IQ_LOG) the n bytes of a line for
 * log.jsonl; or (c = IQ_MARK) the n bytes of a line for index.jsonl, before
 * which the writer closes every open data file, so that the samples pushed
 * after it start new files (a break in the samples). */
static void push(int c, const void *data, int n)
{
    size_t bytes = c < 0 ? (size_t)n : (size_t)n * 4;
    struct item *it = malloc(sizeof *it + bytes);
    if (!it) { fatal("out of memory"); return; }
    it->next = NULL; it->c = c; it->n = n;
    memcpy(it->data, data, bytes);
    pthread_mutex_lock(&q_mu);
    if (q_tail) q_tail->next = it; else q_head = it;
    q_tail = it;
    q_bytes += bytes;
    if (q_bytes > q_bytes_max) q_bytes_max = q_bytes;
    pthread_cond_signal(&q_cv);
    pthread_mutex_unlock(&q_mu);
    if (q_bytes > (size_t)QUEUE_LIMIT_MB << 20) fatal("storage too slow: the write queue is full");
}

/* MB free for the recording in the file system of the run, or -1 */
static long free_mb(void)
{
    struct statvfs v;
    if (statvfs(run_dir, &v) < 0) return -1;
    return (long)((uint64_t)v.f_bavail * v.f_frsize >> 20);
}

/* all of the bytes, or -1 with errno set */
static int write_all(int fd, const void *buf, size_t bytes)
{
    const char *p = buf;
    while (bytes > 0) {
        ssize_t w = write(fd, p, bytes);
        if (w < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (w == 0) { errno = ENOSPC; return -1; }
        p += w; bytes -= (size_t)w;
    }
    return 0;
}

static void storage_failed(void)
{
    fatal(errno == ENOSPC ? "storage full" : errno == EIO || errno == ENODEV || errno == ENOENT || errno == EROFS
          ? "storage failed or was removed" : "write failed");
}

static void *writer(void *arg)
{
    (void)arg;
    int fd[IQ_MAX_CH];
    uint64_t in_file[IQ_MAX_CH] = {0}, written[IQ_MAX_CH] = {0};
    unsigned seq[IQ_MAX_CH] = {0};
    time_t last_sync = time(NULL);
    int broken = 0;                           /* a write failed: take no more to the drive */
    int dir_fd = no_files ? -1 : open(run_dir, O_RDONLY | O_DIRECTORY);
    for (int c = 0; c < IQ_MAX_CH; c++) fd[c] = -1;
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
            q_bytes -= item_bytes(it);
        }
        pthread_mutex_unlock(&q_mu);
        if (!it) break;                       /* stopping and drained */
        int c = it->c;
        if (c == IQ_LOG) {
            if (log_fp && !broken) {
                fwrite(it->data, 1, (size_t)it->n, log_fp);
                if (fflush(log_fp)) { storage_failed(); broken = 1; }
            }
            free(it);
            continue;
        }
        if (c == IQ_MARK) {
            if (!no_files && !broken) {
                for (int k = 0; k < iq_nch; k++)
                    if (fd[k] >= 0) { fsync(fd[k]); close(fd[k]); fd[k] = -1; seq[k]++; }
                fwrite(it->data, 1, (size_t)it->n, index_fp);
                if (fflush(index_fp)) { storage_failed(); broken = 1; }
                else fsync(fileno(index_fp));
            }
            free(it);
            continue;
        }
        const int16_t *p = it->data;
        int left = it->n;
        uint64_t per_file = (uint64_t)file_seconds * (uint64_t)iq_rate[c];
        while (left > 0 && !no_files && !broken) {
            if (fd[c] < 0) {
                char path[640];
                snprintf(path, sizeof path, "%s/%s_%05u.iq", run_dir, iq_name[c], seq[c]);
                fd[c] = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
                if (fd[c] < 0) { storage_failed(); broken = 1; break; }
                in_file[c] = 0;
                struct timeval tv;
                gettimeofday(&tv, NULL);
                fprintf(index_fp, "{\"file\": \"%s_%05u.iq\", \"channel\": \"%s\", \"first_sample\": %llu, "
                        "\"unix_time_at_open\": %ld.%03ld}\n", iq_name[c], seq[c], iq_name[c],
                        (unsigned long long)written[c], (long)tv.tv_sec, (long)tv.tv_usec / 1000);
                fflush(index_fp);
                fsync(fileno(index_fp));
                if (dir_fd >= 0) fsync(dir_fd);   /* the new name, too, survives a power cut */
            }
            uint64_t room = per_file - in_file[c];
            int n = left < (int64_t)room ? left : (int)room;
            if (write_all(fd[c], p, (size_t)n * 4) < 0) { storage_failed(); broken = 1; break; }
            p += n * 2; left -= n; in_file[c] += n; written[c] += n;
            if (in_file[c] == per_file) {
                fsync(fd[c]); close(fd[c]); fd[c] = -1; seq[c]++;
            }
        }
        free(it);
        if (time(NULL) - last_sync >= 10 && !no_files && !broken) {
            for (int k = 0; k < iq_nch; k++)
                if (fd[k] >= 0 && fsync(fd[k]) < 0) { storage_failed(); broken = 1; break; }
            fsync(fileno(index_fp));
            if (log_fp) fsync(fileno(log_fp));
            long mb = free_mb();
            storage_free_mb = mb;
            if (mb >= 0 && mb < RESERVE_MB && !broken) fatal("storage full: less than the reserve is free");
            last_sync = time(NULL);
        }
    }
    for (int c = 0; c < iq_nch; c++) if (fd[c] >= 0) { if (!broken) fsync(fd[c]); close(fd[c]); }
    if (dir_fd >= 0) close(dir_fd);
    return NULL;
}

/* Is the file system of the run fit to record on? Says why not. */
static int storage_check(void)
{
    struct statvfs v;
    if (statvfs(run_dir, &v) < 0) { perror(run_dir); return -1; }
    long mb = (long)((uint64_t)v.f_bavail * v.f_frsize >> 20);
    storage_free_mb = mb;
    double mb_per_hour = 0, fastest = 0;
    for (int c = 0; c < iq_nch; c++) {
        mb_per_hour += iq_rate[c] * 4 * 3600 / 1048576.0;
        if (iq_rate[c] > fastest) fastest = iq_rate[c];
    }
    if (mb < RESERVE_MB + 16) {
        fprintf(stderr, "%s: only %ld MB free in %s (the last %d MB are kept free)\n", iq_prog, mb, run_dir, RESERVE_MB);
        return -1;
    }
    fprintf(stderr, "%s: %ld MB free, %.0f MB per hour: room for %.1f hours\n", iq_prog, mb, mb_per_hour,
            (mb - RESERVE_MB) / mb_per_hour);
#ifdef __linux__
    if (v.f_flag & ST_SYNCHRONOUS)
        fprintf(stderr, "%s: warning: %s is mounted sync, which is slow and wears a flash drive; "
                        "remount it async (the start script does)\n", iq_prog, run_dir);
    struct statfs f;
    uint64_t largest = (uint64_t)file_seconds * (uint64_t)fastest * 4;
    if (statfs(run_dir, &f) == 0 && f.f_type == 0x4d44 && largest > 0xffffffffull) {     /* FAT */
        fprintf(stderr, "%s: a file of %d s is over the 4 GB limit of FAT; use -f %d or less\n", iq_prog, file_seconds,
                (int)(0xffffffffull / ((uint64_t)fastest * 4)));
        return -1;
    }
#endif
    return 0;
}

/* the number for the next run_NNNN... in out, or -1; runs are counted
 * whatever follows their number */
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

/* ---- threads and clocks ------------------------------------------------ */

static void on_signal(int s) { (void)s; stop_flag = 1; }

static double now_mono(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec * 1e-9;
}

/* CPU seconds used by the calling thread */
static double my_cpu(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts);
    return ts.tv_sec + ts.tv_nsec * 1e-9;
}

/* keep a thread on one core and, with fifo_prio > 0, make it real-time */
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

#endif
