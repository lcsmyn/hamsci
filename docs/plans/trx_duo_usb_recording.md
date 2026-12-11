# Plan: recording to a USB drive on the TRX-Duo (station A)

Status: plan only, nothing started. Written 2026-12-05. Nothing in it has
been tried on the TRX-Duo; the board was not connected when it was written.

Station B (PlutoSky R2) now records its five channels to a USB stick by
itself after power-up (`firmware/plutosky/`). This plan does the same for
station A, a TRX-Duo running Pavel Demin's `sdr_receiver` from his Alpine
SD card image, with the same files on the stick so that one reader handles
both stations.

## What the image gives us

Read from the red-pitaya-notes sources and from the released image
`red-pitaya-alpine-3.22-armv7-20251012.zip` itself (kernel configuration,
device tree and boot scripts extracted from it). Pavel Demin has no
TRX-Duo-specific image or page and says he has never tested on one, so all
of this is for the Red Pitaya 125-14 build that the TRX-Duo runs.

**The receiver.** Eight identical DDCs on the 125 MHz clock, each a 32-bit
NCO, a CIC and two FIR filters, to 48, 96 or 192 kSPS. One FIFO word is one
sample of all eight channels: 64 bytes, I and Q as 32-bit floats. The FIFO
holds 2048 words, which at 48 kSPS is

$$\frac{2048}{48000\ \text{s}^{-1}} = 42.7\ \text{ms}.$$

The server `sdr-receiver` (159 lines of C) maps the FPGA registers through
`/dev/mem`, waits for a TCP client on port 1001, and copies 1024 words at a
time from the FIFO to the socket. All eight channels are always sent:

$$8 \times 8\ \text{B} \times 48000\ \text{s}^{-1} = 3.07\ \text{MB/s}.$$

**The server loses samples silently.** When the FIFO is full it pulses the
FIFO's reset and carries on:

```c
if(*rx_cntr >= 2048)
{
  *rx_rst &= ~1;
  *rx_rst |= 1;
}
```

There is no counter, no message and no mark in the stream; the FPGA side
never waits, so samples that arrive at a full FIFO are gone. A client sees
only that time has jumped by at least 42.7 ms. For this experiment the
sample count is the time axis, so a recorder must know about every such
jump.

**Tuning.** The control message carries whole hertz, and the server turns
them into the NCO's phase increment with $2^{32}-1$ where $2^{32}$ belongs:

$$p = \left\lfloor \operatorname{frac}\!\left(\frac{f}{f_s}\right)(2^{32}-1) + \tfrac12 \right\rfloor,
\qquad f_\text{tuned} = \frac{p\, f_s}{2^{32}},
\qquad \frac{f_s}{2^{32}} = 29.1\ \text{mHz}.$$

| Channel | Wanted (Hz) | Through the server: $p$, error | Written directly, $p = \operatorname{round}(2^{32} f / f_s)$, error |
|---|---|---|---|
| wwv5 | 5 000 000 | 171 798 692, $+4.7$ mHz | the same |
| wwv10 | 10 000 000 | 343 597 384, $+9.3$ mHz | the same |
| wwv15 | 15 000 000 | 515 396 075, $-15.1$ mHz | 515 396 076, $+14.0$ mHz |
| b30 | 10 125 000 | 347 892 351, $+0.7$ mHz | the same |
| b17 | 18 095 238.095 | 621 747 643, $-106.5$ mHz | 621 747 647, $+9.9$ mHz |

Either way the recorder writes $p$ itself into `meta.json`, so the tuned
frequency is known exactly in units of the board's clock.

**The system.**

- Alpine 3.22, Linux 6.12, root file system in RAM. The SD card is mounted
  read-only at `/media/mmcblk0p1`; `rw` and `ro` remount it; changes to
  `/etc` and `/root` persist only after `lbu commit -d`.
- **Boot hook.** `/etc/local.d/apps.start` runs
  `/media/mmcblk0p1/start.sh` at every boot. That file is on the card's FAT
  partition, so installing an autostart needs no `lbu commit` and can even
  be done by putting the card in a computer.
- **USB.** The device tree sets the port to `dr_mode = "host"` with
  `drv-vbus`, so there is no role to switch as on the PlutoSky. USB
  storage, FAT32 and ext4 are built into the kernel. exFAT and NTFS are
  not.
- **No automounter.** `mdev` only creates `/dev/sda1` and a `/dev/usbdisk`
  link; the recorder's start script has to mount the drive.
- **Compiler.** None installed at boot. A static ARM binary built on the
  Mac with the same `zig cc -target arm-linux-musleabihf` as `build.sh`
  runs as it is.
- **Time.** `chronyd` runs but needs a network or a GPS; the device tree
  has no clock chip. Without either, the wall clock at boot is not real
  time, as on station B.
- Login: `root` / `changeme` over SSH (DHCP, else 192.168.1.100) or the
  serial console `ttyPS0` at 115200 baud.

**Existing recorders, looked for before proposing a new one.**

- `projects/sdr_receiver/client/record.py` is a PC-side client: it writes
  the raw stream of all eight channels to one file until interrupted. Run
  on the board it would write 11 GB an hour into a single file (FAT32 stops
  a file at 4 GB, 22 minutes), cannot see lost samples, and needs Python
  installed.
- The FT8 and WSPR applications write files on the board, reading the FIFO
  directly through `/dev/mem` without the server, but as fixed one-minute
  captures into RAM.
- Nothing in red-pitaya-notes records `sdr_receiver` continuously, to a USB
  drive, or with lost-sample detection.

**Not known, and to be read off the board first (step 0):** which release
of the image is on the card; how many USB sockets the TRX-Duo has, which
one is the host, whether it supplies 5 V, and whether the same socket is
the power input. Vendor pages say only "Type-C USB 2.0 (power supply, USB
host and client)". No report of a flash drive on a TRX-Duo was found.

## Design

```mermaid
flowchart LR
    subgraph FPGA["FPGA (Pavel Demin's sdr_receiver.bit, unchanged)"]
        ADC["ADC, 125 MSPS"] --> DDC["8 DDCs<br/>48 kSPS, float"]
        DDC --> FIFO["FIFO<br/>2048 frames"]
    end
    subgraph REC["trxrec (new, one program)"]
        RD["reader thread<br/>core 1, real-time<br/>FIFO via /dev/mem<br/>counts overflows"]
        DSP["keep 5 channels<br/>WWV: FIR, 48 to 16 kSPS<br/>float to int16"]
        Q["queue in RAM"]
        WR["writer thread<br/>sync every 10 s<br/>stops before the drive is full"]
        RD --> DSP --> Q --> WR
    end
    FIFO --> RD
    WR --> USB["USB stick<br/>data/run_NNNN_trx"]
```

### 1. Take the samples from the FIFO directly

The recorder takes the place of `sdr-receiver`: it maps the same three
register pages (`0x40000000` configuration, `0x41000000` status,
`0x42000000` FIFO) and reads the FIFO itself, as the server and the FT8
writer do. The bitstream is not touched.

Why not connect to the stock server over TCP on the board:

- **Lost samples become visible.** The recorder is the one that sees the
  FIFO full, so it can count the event and mark where it happened. Through
  the server it could only guess from a dip in the sample rate.
- **Fewer ways to lose them.** The stock server runs at ordinary priority
  and reads only when the FIFO is half full, which leaves 21 ms of margin
  while a USB write may be stalling the system. The recorder's reader runs
  at real-time priority on its own core, with memory locked, and reads
  earlier.
- **Exact tuning**, as in the table above, and no 3 MB/s through the
  loopback network stack.

The cost: while the recorder runs, nothing can connect to port 1001, so
`wwvdsp.adc.sdr_receiver` cannot be used on that board at the same time.
The FIFO has one reader. Stopping the recorder and starting the stock
application from the web interface brings the server back.

If that cost is not acceptable, the fallback is the same recorder as a TCP
client of the stock server, with the server started at real-time priority
and lost samples inferred from the sample count against the system clock.
That is a weak test: a loss is at least 42.7 ms, and station B's reports
scatter by up to about 16 ms against its system clock, so a single loss
stands out by less than three times the scatter. That is decision 1 below.

### 2. What is recorded

The same five tones as station B, on input 1, at 48 kSPS from the FPGA:

| Channel | Recorded rate | Processing on the board |
|---|---|---|
| b30, b15 | 48 kSPS | float to int16 only |
| wwv5, wwv10, wwv15 | 16 kSPS | one symmetric FIR with an odd number of taps, decimating by 3, then int16 |

$$2 \times 48000 \times 4\ \text{B} + 3 \times 16000 \times 4\ \text{B} = 576\ \text{kB/s}
= 2.07\ \text{GB/h} = 49.8\ \text{GB/day},$$

about 15 hours on a 32 GB stick (station B: 17 hours). With the WWV
channels left at 48 kSPS it would be 960 kB/s and 9 hours, with no
filter on the board at all (decision 2: first 9.6 kSPS, changed to
16 kSPS on 2026-12-05).

- **Why 16 kSPS.** The station's pilot tones sit at
  $\pm 10\ \text{MHz} / 2048 = \pm 4882.8125$ Hz from each WWV carrier.
  The first choice, 9.6 kSPS with a filter flat to $\pm 3$ kHz, put them
  beyond the channel's edge at $\pm 4800$ Hz: in `run_0000_trx` they
  appear folded to $\mp 4717$ Hz, and that filter's response at their
  frequency is $-11.7$ dB. At 16 kSPS the filter is flat to $\pm 6$ kHz,
  1.1 kHz beyond the pilots.
- **Why a division by an odd number.** The processing (`SteeredReceiver`)
  measures each channel's phase at the centre of a block and compares WWV
  with the beacons, so the blocks of all channels must be centred at the
  same instants. A block of $N$ samples at rate $f_s$ that starts at $t_0$
  is centred at

  $$t_c = t_0 + \frac{N - 1}{2 f_s}.$$

  For 1 s blocks that is $t_0 + 23999.5$ samples of the 48 kSPS clock for
  a beacon, and $t_0 + 23998.5$ of them for a 16 kSPS channel. A
  symmetric filter with an odd number of taps $L$ delays the WWV channel
  by a whole number of 48 kSPS samples, $(L - 1)/2$, so the centres differ
  by a whole number of them, and dropping a few samples at the start of
  the beacon channels makes them coincide exactly. Dividing by an even
  number (12 or 8 kSPS) with such a filter leaves the centres half a
  48 kSPS sample, 10.4 µs, apart whatever is dropped; it would need an
  even number of taps and a delay of a half sample. The receiver works the
  samples to drop out from each channel's first-sample time and refuses a
  set of channels whose centres cannot be brought within 1 ns.
- **The decimating filter** is designed by the least-squares routine
  already in `design_filters.py` (pass $\pm 6$ kHz, stop from 10 kHz, so
  that nothing folds into the passband), with an odd number of taps. Its
  delay goes into `first_sample_input_time` in `meta.json`, as at
  station B; the processing needs it for the alignment above. Designed
  (`firmware/trxduo/design_decim.py`): 77 taps, 0.003 dB ripple over
  $\pm 6$ kHz, $+0.0002$ dB at the pilots, $-110.8$ dB from 10 kHz, a
  delay of 38 samples at 48 kSPS (792 µs). Its cost: 7.4 million
  multiply-adds a second (the 9.6 kSPS filter: 4.9 million).
- **Block length in the processing.** A block must be a whole number of
  samples in every channel. 1.024 s, which puts the pilots on exact nulls
  of the carrier's block (5000 cycles), is whole at 16 and 48 kSPS (16384
  and 49152 samples) and at station B's 10 and 50 kSPS; so is 1 s. With
  either, the receiver drops the first 37 samples of station A's beacon
  channels and none of the WWV channels.
- **float to int16.** The scale of the FPGA's float output is not
  documented (`wwvdsp/adc/sdr_receiver.py` says so too). Step 2 measures
  it; the recorder then multiplies by a constant `gain`, written to
  `meta.json`, chosen so that ADC full scale lands just inside int16, and
  counts clipped samples as `plutoddc` does.
- **The three spare DDCs** are left unrecorded (decision 5).

### 3. The files

Identical in layout to station B's, written by the same code:
`data/run_NNNN_trx/` (station B: `run_NNNN_pluto/`) with `meta.json`, `index.jsonl`, `log.jsonl` and
`<channel>_<seq>.iq`, hourly files, int16 I then Q.

- `meta.json` gains what is particular to this board: `"format":
  "trxrec 1"`, the clock (125 MHz), $p$ and $2^{32}$ as `nco_num` and
  `nco_den`, the input, the image release, `gain`.
- **Gaps.** When the FIFO overflows, the recorder closes the current files
  and starts the next ones, and writes to `index.jsonl` the sample count
  before the gap and the length of the gap as measured by the system's
  monotonic clock (good to a few milliseconds). The NCOs keep running
  through a FIFO reset, so the carriers' phases continue; only the sample
  count is broken, and the beacon bursts can restore it exactly offsite.
- The storage behaviour is station B's, already tested there: the reader
  never touches the drive, the writer syncs every 10 s, the run stops
  cleanly with 64 MB left, a write error stops it with a reason, and a
  FAT file can never pass 4 GB.

To have one writer and not two, the queue, the writer thread and the
`meta`/`index`/`log` helpers move out of `plutoddc.c` into a file both
programs include, and `plutoddc` is re-verified afterwards with
`check_ddc.py` and the FAT-image tests (decision 4).

### 4. Where the software lives, and autostart

On the SD card, not on the stick: the card is this board's permanent
storage, the stock applications already live there, and then any blank
FAT32 stick works (decision 3).

```
/media/mmcblk0p1/
    start.sh                    boot hook: runs apps/hamsci_rec/start.sh
    apps/sdr_receiver_trx_duo/  the image's own, unchanged (the bitstream is used from here)
    apps/hamsci_rec/
        trxrec                  the recorder, static ARM binary
        start.sh                load the bitstream, mount the stick, start trxrec
        stop.sh                 stop trxrec cleanly, sync, unmount
```

```mermaid
flowchart TD
    A["power-up"] --> B["Alpine boots from the SD card"]
    B --> C["/etc/local.d/apps.start runs<br/>/media/mmcblk0p1/start.sh"]
    C --> D["apps/hamsci_rec/start.sh"]
    D --> E["stop other applications,<br/>load sdr_receiver.bit"]
    E --> F{"/dev/sda1 within 30 s?"}
    F -- no --> G["log it; start the stock server instead,<br/>so the board is still usable over the network"]
    F -- yes --> H["mount it read-write, noatime"]
    H --> I["trxrec -o /media/usb/data"]
    I --> J["recording; log.jsonl on the stick"]
```

- `apps/hamsci_rec/stop.sh` exists so that starting any other application
  from the web interface, which runs every application's `stop.sh`, stops
  the recording cleanly first.
- As on station B, the stick has to be in at power-up, and without a
  console the way to stop is to cut the power, which costs at most the
  last 10 s.
- What happened at boot goes to a log file on the SD card's RAM side
  (`/tmp`) and, once the stick is mounted, to `autostart.log` on the stick.

### 5. New files in the project

| File | What |
|---|---|
| `firmware/common/iqfiles.h` | the queue, writer thread and file helpers, moved out of `plutoddc.c` |
| `firmware/trxduo/trxrec.c` | FIFO reader, channel selection, decimator, float to int16 |
| `firmware/trxduo/design_decim.py` | designs the decimating filter, writes its header |
| `firmware/trxduo/check_trxrec.py` | synthetic frames in, files out, compared with a numpy model |
| `firmware/trxduo/build.sh` | the same cross-build as `firmware/plutosky/build.sh` |
| `firmware/trxduo/start.sh`, `stop.sh` | for `apps/hamsci_rec/` on the SD card |
| `firmware/trxduo/sd_start.sh` | the top-level `start.sh` of the SD card |

`trxrec` gets the same test hooks as `plutoddc`: `-i file` to take frames
from a file instead of the FIFO (so it runs on the Mac under
`check_trxrec.py`), and `-o` to any directory (so it can be run against
RAM on the board before a stick is involved).

## Status

2026-12-05: step 3 is done on the Mac; nothing has run on the board yet.

- `firmware/common/iqfiles.h` holds the shared queue, writer and storage
  checks. `plutoddc.c` now includes it; on the Mac it still equals its
  integer model exactly and writes the same files as before the change. It
  has not been rerun on the PlutoSky, and the binary there is the earlier
  one.
- `firmware/trxduo/trxrec.c` with `check_trxrec.py`: every output sample
  equals the numpy model, the times in `meta.json` and the gain hold to
  0.1 mrad and 0.002 dB, files roll over, and a simulated gap ends and
  restarts the files where it should.
- `start.sh`, `stop.sh` and `sd_start.sh` are written and not yet run.
- `gain` is set from the measurement in "Step 2 results".
- On a FIFO overflow `trxrec` resets the FIFO as the stock server does, so
  a gap is at least the 42.7 ms that were in it.

## Step 0 results (2026-12-05)

Read over SSH on the direct Ethernet cable (the board answers on its IPv6
link-local address; `root` / `changeme`). Nothing on the board was changed.

**The image is not the one this plan was written against.** The card holds
a TRX-Duo build of red-pitaya-notes from the fork
<https://github.com/fventuri/red-pitaya-notes>, branch `TRX-duo` (files
dated 2026-08-03), not Pavel Demin's release 20251012.

| | Assumed above | Found |
|---|---|---|
| Alpine / Linux | 3.22 / 6.12 | 3.24.1 / 6.18.38-xilinx |
| Receiver application | `apps/sdr_receiver/` | `apps/sdr_receiver_trx_duo/` (`sdr_receiver_trx_duo.bit`, `sdr-receiver`) |
| ADC bits used | 14 | 16 (`hw_rev` is `STEM_125-16_v1.0`) |
| Start scripts | plain | refuse to load a design if `/tmp/needs-reboot` exists (set by the HPSDR2 receivers) |

**What is the same**, checked against the fork's source: `rx.tcl` differs
from Pavel Demin's only in the ADC width and in how the cores are named;
the filter coefficients, `axi_hub.v`, `axis_fifo.v` and the server
`sdr-receiver.c` are identical, and the server source on the card equals
the fork's. So the registers, the 2048-frame FIFO, the frame layout, the
48 kSPS rate and the silent reset are as described above, and `trxrec`
needs no change.

Other findings:

- Two cores, 494 MB of memory (423 MB available), root and `/tmp` in RAM
  with 198 MB free.
- The SD card is 29 GB, mounted read-only at `/media/mmcblk0p1`; it has no
  top-level `start.sh` yet, and `/etc/local.d/apps.start` runs one at boot
  as expected. `apps/stop.sh` runs every application's `stop.sh`.
- USB: the host controller is up (USB3320 PHY, EHCI); nothing is attached.
  `usb-storage`, vfat and ext4 are in the kernel; exFAT is not.
- No `chrt`, `taskset`, `fsck.vfat`, Python or compiler. `trxrec` sets its
  own priority and is a static binary, so none is needed.
- The clock is wrong: the board says 2026-06-14, and `chronyd` has no
  source.
- No recording or server is running.

The board is powered through its own connector, and the USB socket is for
peripherals only (from the user).

## Step 1 results (2026-12-05)

A 128 GB Lexar stick, FAT32, plugged in while the board was running.

- Seen at once as `/dev/sda`, with no reset of the board and no errors in
  the kernel log.
- It has two partitions, as a Mac makes them: `sda1`, a 200 MB EFI
  partition, and `sda2`, the 119 GB data partition. `start.sh` therefore
  mounts the largest partition, not `sda1`.
- Mounted by hand (`mount -o rw,noatime /dev/sda2 /media/usb`): 200 MB
  written and synced in 9.9 s (20.2 MB/s), read back at 24.3 MB/s. The
  recording needs 0.5 MB/s. The test file was removed and the stick
  unmounted.
- 119 GB is room for about 66 hours.

Not measured: how long a single write can stall (the board's `dd` has no
synchronous mode). Step 5 measures what matters, the FIFO's fill while
recording.

## Step 2 results (2026-12-05)

Done with `trxrec` itself and the antenna on input 1, not with a signal
generator: the experiment needs phase and timing, not absolute power, so
what has to be known is where the noise floor and the strongest signals lie
in the FPGA's float units. One minute to the board's RAM, at night, at a
trial gain of $2^{19}$; the files were copied to the Mac and analysed.

**The recorder on the board.** 48 000 frames a second against the system
clock, no gaps, the FIFO never above 73 of 2048 frames, the reader thread
at 17 % of a core, 2 880 066 frames in and exactly that many samples in
each beacon file (and $\lfloor (2\,880\,066 - 85)/5 \rfloor + 1 = 575\,997$
in each WWV file).

**Levels, in dB relative to a float value of 1:**

| Channel | Total | Noise floor (per Hz) | Noise floor over the channel, counts rms at $2^{19}$ |
|---|---|---|---|
| wwv5 | $-93.6$ | $-140.6$ | 4.8 |
| wwv10 | $-83.3$ | $-145.0$ | 2.9 |
| wwv15 | $-105.5$ | $-145.4$ | 2.8 |
| b30 | $-97.7$ | $-144.9$ | 6.5 |
| b17 | $-96.3$ | $-143.2$ | 8.0 |

The largest sample in any channel was a float value of $9 \times 10^{-5}$.

**Gain: $2^{20} = 1\,048\,576$.** The noise floor of the quietest channel
is then 5.5 counts rms (3.9 in I and in Q), so rounding adds under 0.1 dB
of noise, and int16 clips at a float value of $1/32$ ($-30$ dB), 51 dB
above the largest sample seen. It is the default of `trxrec` and of
`start.sh`.

Not known: what float value the ADC's full scale corresponds to, and how
strong the beacons will be at this station (they were not on the air
during the run). A beacon stronger than $-30$ dB would clip; the reports
count clipped samples.

**What the channels held.**

- The board's clock is 0.63 ppm slow: WWV's carriers are at $+3.13$ Hz
  (5 MHz), $+6.35$ Hz (10 MHz) and $+9.6$ Hz (15 MHz), each with WWV's
  600 Hz tone either side.
- **A steady line that is not WWV**, at $+2.95$ Hz in the 10 MHz channel,
  26 dB stronger than WWV's carrier there and constant to 0.1 dB over the
  minute. Weaker lines at $+1.45$ Hz in the 5 MHz channel and $+4.43$ Hz
  in the 15 MHz channel are at half and at one and a half times its
  offset. That is the pattern of one local source and its harmonics, at
  $10\ \text{MHz} - 3.4$ Hz in true frequency. Its origin is not known.
  It is 3.4 Hz from WWV's 10 MHz carrier, close enough to disturb a
  carrier-phase measurement there.
- No line at the centre of either beacon channel.

## First recording to the stick (2026-12-05)

Five minutes by hand (`trxrec -t 300 -o /media/usb/data`, the stick's data
partition mounted `rw,noatime`), a short form of step 5.

- No gaps; the FIFO never above 72 of 2048 frames; the reader at 17 % of a
  core; no clipped samples at the gain of $2^{20}$.
- The write queue peaked at 562 kB in every 30 s report, about 1.1 s of
  data: the writer waits that long at its 10 s sync. The limit is 96 MB.
- `data/run_0000` holds `meta.json`, `index.jsonl`, `log.jsonl` and one
  file per channel, the layout of station B. 14 400 324 frames in; each
  beacon file has exactly that many samples and each WWV file 2 880 048,
  as the filter's length and the division by 5 give.
- Synced and unmounted without errors.

Still to do from step 5: the full hour, a full drive, pulling the stick,
and cutting the power. `start.sh` and `stop.sh` have not been run.

## Autostart as built (2026-12-05)

This replaces the flow chart in "Where the software lives, and autostart":
the user asked for a recording to start whenever a drive is connected, with
no computer.

```mermaid
flowchart TD
    A["power-up"] --> B["/etc/local.d/apps.start runs<br/>/media/mmcblk0p1/start.sh (sd_start.sh)"]
    B --> C["apps/hamsci_rec/start.sh:<br/>stop other applications,<br/>load sdr_receiver_trx_duo.bit,<br/>start watch.sh from RAM"]
    C --> D{"a USB drive present?"}
    D -- no --> D
    D -- yes --> E["mount its largest partition<br/>at /media/usb"]
    E --> F["trxrec -o /media/usb/data"]
    F --> G["recording ends: time up, drive full,<br/>drive pulled or failed"]
    G --> H["copy the logs to the drive, unmount"]
    H --> I{"drive taken out?"}
    I -- no --> I
    I -- yes --> D
```

- `apps/hamsci_rec/` holds `trxrec`, `start.sh`, `watch.sh` and `stop.sh`.
- `stop.sh` (run by the image before any other application starts) ends
  the recording and the watcher; recording then stays off until the next
  power-up or until `start.sh` is run again.
- Without a drive the stock server is no longer started. The board's web
  page and its applications work as before.
- The board has no light the scripts can use, so nothing shows whether a
  recording is running.

Tested from the board's RAM first: the watcher starts, waits with no drive
in, and stops within 2 s at `stop.sh`; a stick plugged in while it waited
was recorded to 4 s later, for the 20 s then set, and unmounted.

**Installed on the SD card on 2026-12-05** (`apps/hamsci_rec/` and the
top-level `start.sh`, checksums verified), with no time limit, and the
board rebooted with the stick in: `start.sh` ran at 34.6 s of uptime, the
watcher was waiting at 35.3 s, and a recording started in `run_0002_trx`
at 95.7 s. The kernel reported the stick at 90.3 s because the user had
taken it out and plugged it in again then, so this was a plug-in while the
watcher waited; a boot with the stick already in has not been tested.

Run folders are now `run_NNNN_trx` here and `run_NNNN_pluto` at station B;
the numbers still count every run on the drive.

`stop.sh` during that recording, 158 s in: it returned after 3.1 s with the
recorder ended (`"end": "stopped"`, 7 561 944 frames, no gaps, no clipped
samples), the stick unmounted and the watcher gone. Mounted again
read-only, the files are complete and the kernel gives no file-system
warning. Over the run the FIFO peaked at 73 frames and the write queue at
2.1 MB (about 4 s of data, once).

Not tested: a power-up with the stick already in, pulling the stick during
a recording, and a full drive.

The board makes new SSH host keys at every boot (its root is in RAM), so a
client that remembers the old key refuses to connect after a reboot.

## WWV channels widened to 16 kSPS (2026-12-05)

Everything above this section was measured with the first filter: WWV
channels at 9.6 kSPS, flat to $\pm 3$ kHz. The runs `run_0000_trx` to
`run_0002_trx` are in that layout; their `meta.json` says so
(`sample_rate_hz` 9600, `decimation` 5, `first_sample_input_time` 42).

- In `run_0000_trx` (300 s) the strongest lines beyond 3.5 kHz in the
  5 MHz channel are at $+4719.8$ and $-4714.6$ Hz, 3 to 4 dB above the
  noise in 0.1 Hz bins, and in the 15 MHz channel at $+4725.0$ and
  $-4709.2$ Hz, 6 dB above it. Unfolded (minus or plus 9600 Hz) these are
  $-4880.2$, $+4885.4$, $-4875.0$ and $+4890.8$ Hz: the pilots, folded.
  The 10 MHz channel shows no line there above 2.3 dB.
- `trxrec` now divides by 3 with the 77-tap filter of section 2. Nothing
  else in the program changed; `format` is still `trxrec 1`, and
  `meta.json` gives `sample_rate_hz` 16000, `decimation` 3 and
  `first_sample_input_time` 38.
- `check_trxrec.py` now puts its test tones at $-4882.8125$ Hz (5 MHz
  channel) and $+4882.8125$ Hz (10 MHz channel). On the Mac, and with the
  ARM binary run on the board from files in RAM (`-i`, no FPGA): every
  sample equals the model, the pilot-offset tones come out at $+0.000$ dB
  and within 0.04 mrad at the times `meta.json` gives, and a tone at
  11 kHz (which folds to $-5$ kHz) is down 101 to 108 dB, the limit of the
  test's own noise.
- Installed on the SD card: `apps/hamsci_rec/trxrec`, 80 828 bytes, md5
  `6d471c16704afec6aa679e5725e6efe6`. The scripts are unchanged.
- Not done yet: a recording with this binary. So the reader's load with
  the longer filter (17 % of a core before, with 1.5 times the filter work
  now) and the pilots' level in a real recording are not measured.

## Second beacon moved to 21.125 MHz (2026-12-06)

The beacon that was at $10 \times 76/42 = 18.095238$ MHz is now at
21.125 MHz exactly. In `trxrec` its channel, receiver 4, is tuned there
and renamed from `b17` to `b15` (21.125 MHz is in the 15 m band; `wwv15` is
the 15 MHz WWV channel, a different frequency). Tables and results above
this section that say `b17` are for the old frequency.

- Oscillator setting: $725\,849\,473 / 2^{32} \times 125$ MHz, which is
  21.125 MHz $- 0.7$ mHz; `meta.json` gives it as before.
- Nothing else changed: 48 kSPS, the same files (`b15_00000.iq` in place of
  `b17_00000.iq`), the same format.
- `check_trxrec.py` passes on the Mac and with the ARM binary run on the
  board from files in RAM.
- Installed on the SD card: `apps/hamsci_rec/trxrec`, 80 828 bytes, md5
  `baaa19a8bf0bef0d2aea41f3ee63f768`; the copy in RAM that the waiting
  watcher runs was replaced with it too.
- Not done yet: a recording with this binary, and so the noise level of
  the channel at 21.125 MHz.
- `plutoddc` (station B) needed a new sample rate and frequency plan for
  this: see `pluto_21125_beacon.md`.

## The LEDs (2026-12-06)

The board does have lights the scripts can use. The two green LEDs beside
the USB port, `led8` and `led9`, are on the processor's pins MIO0 and MIO7.
The image's device tree does not declare them (which is why only the SD
controller's `mmc0::` showed up under `/sys/class/leds`), but they can be
driven as plain outputs, GPIO 512 and 519. Found from two other TRX-Duo
device trees that declare them, then tested: MIO0 blinked slowly and MIO7
fast, and the user saw `led8` slow, `led9` fast and `led0` steady. MIO7
reads back 0 whatever is written to it, so its state cannot be checked
from the board.

`watch.sh` now shows the same pattern on both:

| Pattern | Meaning |
|---|---|
| two short flashes and a pause | watcher running, waiting for a drive |
| fast blink, 5 a second | recording |
| steady on | the recording ended as asked; drive unmounted, safe to remove |
| slow blink, 1 s on and 1 s off | it ended with a problem, or the drive could not be mounted or unmounted |
| off | watcher not running (before `start.sh`, or after `stop.sh`) |

The blinking is a loop in the script (the pins are not LED devices, so the
kernel's timer trigger is not available). Waiting, it used 0.9 % of a core.

Tested without a drive: after `start.sh` the waiting pattern is driven
(seen on MIO0's read-back), and `stop.sh` ends the watcher and the loop and
leaves the pins at 0. Not tested yet: the recording, steady and slow
patterns, which need a drive, and all of them by eye.

Also fixed: `start.sh` opened the log without appending, so the last line
of an earlier watcher could be half overwritten.

Installed on the SD card: `watch.sh` `99a2d0f01fe5e3b00fecad26e9d579c9`,
`stop.sh` `243938bee46490f3e0562dafe7cbcaeb`, `start.sh`
`aef2654b808da0533c98cf469f22515c`.

## The board's clock (2026-12-06)

The board has no battery clock: every boot starts at 2026-06-14, about
11:40 UTC, and `unix_time_at_start` in `meta.json` and the `unix_time` of
every report count from there. `chronyd` runs, but on the direct Ethernet
cable it has no server.

Set from the Mac over SSH on 2026-12-06 at 23:22:49 UTC (`date -u -s
@epoch`, the epoch sent on a whole second after the connection was up).
Checked with a file's timestamp, four readings: the board was between
$-0.03$ and $+0.34$ s from the Mac's clock. The Mac's own clock was not
checked against anything. The setting is lost at power-off.

## Steps

Each step ends with something observed on the board; nothing is assumed
from the Red Pitaya.

0. **Survey, read-only.** Over SSH or the serial console: `cat
   /etc/alpine-release`, `uname -r`, `ls /media/mmcblk0p1/apps` (is
   `sdr_receiver` there, and which release), `nproc`, `free -m`, whether
   `chrt` exists, `date` and `chronyc tracking`. Look at the board: the USB
   sockets and their labels, and how it is powered.
1. **The stick, before any software.** Plug in a FAT32 stick; read `dmesg`
   and `ls /dev/sd*`; mount it by hand; write 200 MB with `dd` and time it;
   watch for resets (the PlutoSky reset once when a stick was hot-plugged).
   If the stick is not seen, the cause is hardware (5 V on the socket, the
   adapter) and the plan stops here until that is solved.
2. **The float scale.** With the stock server and
   `wwvdsp.adc.sdr_receiver`, record a strong tone of known level and the
   noise floor; fix `gain`.
3. **Write `trxrec` and its check** on the Mac. Pass: the files equal the
   numpy model sample for sample.
4. **On the board, to RAM** (`/dev/shm`), 10 minutes. Pass: no overflow,
   both threads' CPU load reported and well under one core each, and a
   tone's frequency and amplitude equal to what the stock server and
   `wwvdsp.adc.sdr_receiver` give for the same tone.
5. **To the stick.** One hour with no overflow; then, as on station B, the
   full-drive stop (on a small partition), pulling the stick, and cutting
   the power, each leaving readable files and a stated reason.
6. **Autostart.** Install `apps/hamsci_rec/` and the top-level `start.sh`;
   three cold power-ups with the stick in, one without. Pass: recording
   starts each time with the stick, and the stock server comes up without
   it.
7. **A day.** 24 hours unattended. Pass: zero overflows, hourly files
   complete.

## Risks

- **USB on the TRX-Duo is unverified.** Everything about the socket, its
  power and adapters is unknown until step 1. A single Type-C that is both
  power input and host would need a powered adapter or another power feed.
- **The board itself.** Pavel Demin relays reports that TRX-Duos are
  "quite unreliable", and warns that if the ADC clock stops, the processor
  can hang on its next access to the FPGA. The recorder cannot defend
  against that; a hang shows as a recording that simply ends.
- **Real-time margin.** 42.7 ms of FIFO is not much on Linux while a flash
  drive is being written. Steps 4, 5 and 7 measure it. If overflows do
  occur, they are recorded, not hidden; the remedy would be a deeper FIFO
  in the FPGA, which is outside this plan.
- **ADC width.** The board's design (`sdr_receiver_trx_duo`) uses all 16
  bits of the ADC; only Pavel Demin's original keeps 14 (step 0 results).
- **Wall-clock time** is wrong without a network or GPS at the station.
  The reference-link method takes time from the beacons, so this affects
  only the labels on the files.

## Decisions needed before starting

1. **FIFO directly or TCP client of the stock server?** Decided on
   2026-12-05: directly. Lost samples are detected and marked, but the
   stock server and the Python client cannot be used while recording.
2. **WWV channels decimated or everything at 48 kSPS?** Decided on
   2026-12-05: 9.6 kSPS (decimating by 5). Changed later the same day to
   16 kSPS (decimating by 3), because the pilots at $\pm 4882.8$ Hz were
   outside the 9.6 kSPS channel. It still lets the blocks of the WWV and
   beacon channels be centred at the same instants (section 2); the
   alternative offered, 12 kSPS, would have left the pilots 117 Hz inside
   the flat part of a longer filter.
3. **Software on the SD card or on the stick as at station B?** Decided
   on 2026-12-05: on the SD card.
4. **Share the writer code with `plutoddc` or copy it?** Decided on
   2026-12-05: share it. That touches the tested `plutoddc.c`; it is
   re-verified afterwards.
5. **Which channels?** Decided on 2026-12-05: the same five as station B
   (WWV 5, 10 and 15 MHz and the two beacons). Three DDCs stay free.

## Sources

- Notes: <https://pavel-demin.github.io/red-pitaya-notes/sdr-receiver/>,
  <https://pavel-demin.github.io/red-pitaya-notes/alpine/>
- Source, release tag 20251012:
  <https://github.com/pavel-demin/red-pitaya-notes>
  (`projects/sdr_receiver/server/sdr-receiver.c`, `projects/sdr_receiver/rx.tcl`,
  `projects/sdr_receiver/client/record.py`, `alpine/etc/local.d/apps.start`,
  `dts/common.dts`, `scripts/alpine.sh`,
  `projects/sdr_transceiver_ft8/app/write-c2-files.c`)
- Image:
  <https://github.com/pavel-demin/red-pitaya-notes/releases/tag/20251012>
- Pavel Demin on the TRX-Duo:
  <https://github.com/pavel-demin/red-pitaya-notes/issues/1111>,
  <https://github.com/pavel-demin/red-pitaya-notes/issues/1088>
- TRX-Duo vendor page:
  <https://opensourcesdrlab.com/products/trx-duo-compatible-with-red-pitaya-sdr-dual-16bit-adc-zynq7010>
