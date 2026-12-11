# PlutoSky recorder: second beacon at 21.125 MHz

2026-12-06. The second beacon moved from $10 \times 76/42 = 18.095238$ MHz
to 21.125 MHz exactly. The TRX-Duo recorder was changed the same day (one
frequency). This is the plan for `plutoddc` at station B.

## Why the present settings cannot work

Behind the 125 MHz upconverter the beacon is at 146.125 MHz. The radio
captures 16.25 MSPS centred on 136.25 MHz, so it sees $\pm 8.125$ MHz, and
its filter is flat over $\pm 7.0$ MHz only. The beacon is at $+9.875$ MHz.

The five tones now span

$$146.125 - 130 = 16.125\ \text{MHz},$$

more than the 14 MHz the present filter passes, so the sample rate has to
go up.

## The new frequency plan

20 MSPS, RX LO 137.5 MHz. Both are integer settings of the 40 MHz reference
(BBPLL $1280 = 32 \times 40$ MHz; LO $\times 64 = 8800 = 220 \times 40$ MHz).

| Channel | At the radio | Offset from LO | Fraction of the sample rate |
|---|---|---|---|
| wwv5 | 130.000 MHz | $-7.5$ MHz | $-3/8$ |
| wwv10 | 135.000 MHz | $-2.5$ MHz | $-1/8$ |
| b30 | 135.125 MHz | $-2.375$ MHz | $-19/160$ |
| wwv15 | 140.000 MHz | $+2.5$ MHz | $+1/8$ |
| b15 | 146.125 MHz | $+8.625$ MHz | $+69/160$ |

The channel `b17` is renamed `b15`, as in `trxrec`.

Why this plan:

- **Stage 1 keeps its shape.** It still decimates to 250 kSPS; a hop is now
  $80 = 5 \times 16$ samples, which fills the five 16-byte vectors of a row
  exactly (it was $5 \times 13$, padded).
- **The WWV tones** are multiples of $f_s/16$, so one fold of the window
  modulo 16 serves all three, as the fold modulo 13 did.
- **Both beacons** are odd multiples of $f_s/160$. With sample
  $n = 80 q + 16 k + r$ of the window at hop $j$, the oscillator of a
  beacon at $m/160$ is

  $$e^{-j 2\pi m (80 j + n)/160} = (-1)^j\,(-1)^q\,e^{-j 2\pi m k/10}\,e^{-j 2\pi m r/160}.$$

  For $m = 69$ the turn per sub-row is $e^{+j 2\pi k/10}$ and for $m = -19$
  it is $e^{-j 2\pi k/10}$: complex conjugates. So one pair of sums,

  $$p_a + j p_b = \sum_k d_k\, e^{+j 2\pi k/10},$$

  serves both beacons ($p_a + j p_b$ for b15, $p_a - j p_b$ for b30). The
  old beacon's special path (taken 29.762 kHz off a bin, a 42-hop table,
  complex stage 2 taps) is not needed: 21.125 MHz is a multiple of 125 kHz.
- **Output rates do not change**: beacons 50 kSPS, WWV 10 kSPS, and the WWV
  channels still start 60 beacon samples after the beacons.

```mermaid
flowchart LR
    R["AD9361<br/>20 MSPS, LO 137.5 MHz<br/>FIR flat to 8.7 MHz"] --> C["capture thread<br/>12 bits to 8 bits<br/>rows of 5 x 16"]
    C --> S1["stage 1<br/>window 320, hop 80<br/>to 250 kSPS"]
    S1 --> W["stage 2, WWV<br/>751 taps, to 10 kSPS"]
    S1 --> B["stage 2, beacons<br/>151 taps, to 50 kSPS"]
    W --> F["writer<br/>(iqfiles.h, unchanged)"]
    B --> F
```

## Changes

1. `design_filters.py`: 20 MSPS, hop 80; AD9361 FIR flat to 8.7 MHz and
   stopped from 11.3 MHz, with the clock chain for 20 MSPS in
   `ad9361_fir.ftr`; stage 1 window of 320; fold constants and 16-point
   kernels for the table above; one real stage 2 filter for both beacons.
2. `plutoddc.c`: the constants and channel table; stage 1 with the sums
   $G$, $p_a$, $p_b$ (the sum for the old beacon goes), in C and in the
   Cortex-A9 assembly; rows of 16 samples without padding; the complex
   stage 2 path removed.
3. `check_ddc.py`: the integer model and the definition for the new plan.
4. `radio_setup.sh`: 20 MSPS, LO 137.5 MHz, RF bandwidth 18 MHz.
5. Verify: the bit-exact check on the Mac (C path) and of the ARM build
   (assembly path) on a Cortex-A9; the benchmark.

## What can only be checked on the PlutoSky

- That the AD9361 takes the 128-tap filter and the clock chain at 20 MSPS.
- The load with the radio running: the capture thread has 23 % more
  samples to round and the kernel 23 % more to deliver.
- The upconverter's level and the noise at 146 MHz, and the radio's
  response at $+8.625$ MHz, 86 % of the way to the edge of the capture.

## Done on 2026-12-06 (without the PlutoSky)

Changes 1 to 4 are made. The PlutoSky and its stick were not connected, so
nothing has run on it and its stick still holds the old files.

| Check | Result |
|---|---|
| AD9361 FIR (128 taps at 40 MSPS) | ripple 0.002 dB to 8.7 MHz, $-79.7$ dB from 11.3 MHz |
| Stage 1 window (320 taps, 8 bits) | folding onto $\pm 55$ kHz of a bin at most $-61.9$ dB; droop $-0.47$ dB at 20 kHz |
| Stage 2, WWV (751 taps) | chain ripple 0.009 dB over $\pm 4$ kHz, stop $-118$ dB |
| Stage 2, beacons (151 taps) | chain ripple 0.008 dB over $\pm 20$ kHz, stop $-116$ dB |
| `check_ddc.py`, Mac build (C path) | every sample of all five channels equals the integer model |
| `check_ddc.py`, ARM build (assembly path) | the same; run from a file in RAM on the TRX-Duo, whose processor is also a Cortex-A9 |
| Against the definition (no intermediate rounding) | rms 0.5 to 0.7 counts, at most 1.7 |
| Test tones at the times in `meta.json` | within 0.15 mrad and 0.003 dB |

The benchmark (`-b 10`, noise from memory, no radio), old and new binary
on the same Cortex-A9 (the TRX-Duo's, not the PlutoSky's), twice each:

| | rounding to 8 bits | dsp |
|---|---|---|
| old, 16.25 MSPS | 21.6 % of a core | 54.9 %, 54.7 % |
| new, 20 MSPS | 26.0 %, 25.9 % | 52.6 %, 52.3 % |

The dsp thread does no more work than before (the hop rate is the same,
and one fold and the complex stage 2 are gone). The rounding costs 20 %
more. On the PlutoSky with the radio running the capture thread was at
38.5 % of its core (`run_0003`), which includes taking the blocks from the
kernel; that part is not in this benchmark.

`meta.json` keeps its layout (`format` is still `plutoddc 2`); the values
in it change: `input_rate_hz` 20 000 000, `lo_hz` 137 500 000, the
channels' `nco_num`/`nco_den`, `decimation` (400 and 2000) and
`first_sample_input_time` (6159.5 for the beacons, 30159.5 for WWV, in
20 MSPS samples). Output rates and file names are as before, except
`b15_*.iq` in place of `b17_*.iq`.

### To put on the PlutoSky's stick

| File | md5 |
|---|---|
| `plutoddc` | `ded67761eb1e53e2bf61162f2cab3396` |
| `radio_setup.sh` | `1813950d42313e1bb4039d6b91036f88` |
| `ad9361_fir.ftr` | `1d5e3500df2f905507918f87aa59edd4` |

All three must change together: the new `plutoddc` with the old radio
settings would record the wrong frequencies without any error.

### Still to do, on the PlutoSky

1. `radio_setup.sh`: check that the filter loads and that `rx_path_rates`
   reads back 20 MSPS with the FIR on.
2. A statistics run without files: no lost samples, the two threads' load.
3. A recording with the antenna: levels of the five channels, and b15's
   noise next to b30's.

The earlier refactoring of `plutoddc` (the shared writer, `run_NNNN_pluto`)
has not run on the PlutoSky either; these steps cover it too.

`docs/plans/pluto_fpga_ddc.md` still describes the old plan (16.25 MSPS,
136.25 MHz, the beacon at $+115/273$).

## On the PlutoSky (2026-12-06)

`run_0004` (old firmware) was stopped with the stop command and ended
cleanly. The stick now holds the new `plutoddc`, `radio_setup.sh` and
`ad9361_fir.ftr` (checksums as in the table above) and the comment-only
update of `record_usb.sh`; the old four files are in `old_16.25msps/` on
the stick.

| Step | Result |
|---|---|
| `radio_setup.sh` | accepted: `BBPLL:1280000000 ADC:320000000 R2:160000000 R1:80000000 RF:40000000 RXSAMP:20000000`, `FIR Rx: 128,2`, LO 137 500 000, bandwidth 18 000 000 |
| 30 s without files | no lost samples; capture thread 36.9 % of its core, dsp thread 52.2 % (old firmware in `run_0004`: 38.4 % and 54.9 %) |
| Recording | `run_0005_pluto` started with the stick's settings (gain 40 dB, station B); files for all five channels, `b15_00000.iq` among them |

### Observation: the input level, old settings against new

Back to back, same input (antenna without its LNA), gain 40 dB, 12 s each,
no files:

| | `adc_rms_8bit` | wwv5 | wwv10 | wwv15 | b30 | second beacon |
|---|---|---|---|---|---|---|
| old settings, old recorder | 1.68 | $-38.0$ | $-77.1$ | $-66.2$ | $-73.3$ | $-73.8$ dBFS |
| new settings, new recorder | 0.10 | $-94.0$ | $-93.9$ | $-93.5$ | $-87.4$ | $-88.7$ dBFS |

Interpretation (not tested further):

- **The 130 MHz line belongs to the old settings.** At $-38$ dBFS it is an
  amplitude of 26 counts on the 12-bit scale, which is the whole of the
  old `adc_rms` (1.68 eighth-bit steps = 27 counts). With the new settings
  it is gone. 130 MHz is the old clock chain's R2 rate ($8 \times 16.25$
  MHz); the new chain has 320, 160, 80, 40 and 20 MHz, none of them in the
  band, although $7 \times 20 = 140$ MHz is wwv15's frequency.
- **Without that line and without the LNA the input is below the 8-bit
  rounding.** The recorder rounds the 12-bit samples to 8 bits. The input
  after rounding is now 0.10 of an 8-bit step rms, which means about 1 % of
  the samples are $\pm 1$ and the rest are zero. The level before the
  rounding is not measured; Gaussian noise of about 0.2 of a step (3 counts
  of 12 bits) would give that. The levels in the second row are that, not the
  receiver's noise: the 50 kSPS channels sit 7 dB above the 10 kSPS ones,
  as white noise would. With the old settings the line carried the noise
  through the rounding.

So a recording at gain 40 dB without the LNA holds almost nothing. More
gain ahead of the rounding (the LNA, or a higher `GAIN` in `runme0.sh`)
should bring the noise to half a step or more; that has not been tried.

### Gain sweep with the new settings (2026-12-06)

`run_0005_pluto` was stopped after 730 s (clean, no lost samples). Then
12 s at each gain, no files, the radio otherwise as set by
`radio_setup.sh`:

| RF gain | `adc_rms_8bit` | `adc_peak_8bit` | wwv5 | wwv10 | wwv15 | b30 | b15 |
|---|---|---|---|---|---|---|---|
| 40 dB | 0.11 | 4 | $-93.0$ | $-92.6$ | $-91.9$ | $-86.3$ | $-87.7$ dBFS |
| 50 dB | 0.85 | 10 | $-70.5$ | $-75.0$ | $-67.6$ | $-69.0$ | $-70.5$ |
| 60 dB | 1.69 | 25 | $-63.7$ | $-68.7$ | $-58.7$ | $-62.9$ | $-63.9$ |
| 70 dB | 4.38 | 70 | $-54.4$ | $-60.5$ | $-47.5$ | $-54.6$ | $-55.7$ |

Repeated a minute later: 40 dB gave 0.12 and 60 dB gave 1.68. The 40 dB
figure is the same as before the LNA was to be powered (0.10 to 0.11), so
these rows look like the antenna without the LNA. For comparison,
`run_0003` (LNA on, old settings, 40 dB) logged `adc_rms_8bit` 4.76 and
peak 56.

Not explained: wwv15 is 5 to 13 dB above the other WWV channels at every
gain above 40 dB. It may be WWV on 15 MHz, or the radio's own
$7 \times 20$ MHz; a recording would tell (a line from the radio's clock
sits at exactly 0 Hz in the channel, WWV's carrier is offset by the
upconverter's error).

### Gain sweep with the LNA and upconverter connected correctly (2026-12-06)

The sweep above was made with the upconverter connected backwards (found
by the user afterwards), so it and the remark about wwv15 say nothing
about normal operation. Repeated after a power cycle, antenna with LNA,
upconverter the right way round, no stick: the three files loaded into RAM
over the console, `radio_setup.sh`, then 12 s at each gain without files.

| RF gain | `adc_rms_8bit` | `adc_peak_8bit` | wwv5 | wwv10 | wwv15 | b30 | b15 |
|---|---|---|---|---|---|---|---|
| 30 dB | 0.55 | 6 | $-80.6$ | $-78.1$ | $-81.5$ | $-76.0$ | $-67.6$ dBFS |
| 40 dB | 1.98 | 24 | $-68.8$ | $-62.4$ | $-64.9$ | $-67.1$ | $-55.3$ |
| 50 dB | 5.92 | 68 | $-58.3$ | $-52.7$ | $-51.6$ | $-58.1$ | $-45.8$ |
| 60 dB | 14.80 | 127 | $-50.8$ | $-44.8$ | $-53.6$ | $-50.8$ | $-38.4$ |

No lost samples at any gain. 40 dB, the value in `runme0.sh`, stays: the
input is 2 steps rms, well clear of the rounding, and the largest sample
in 12 s was 24 of 127. At 30 dB the input is at the edge of the rounding;
at 60 dB the samples reach the 8-bit limit.

Not explained: b15 is 9 to 13 dB above b30 at every gain. Both are 50 kSPS
channels. 146.125 MHz, where b15 sits at the radio, is inside the 2 m
amateur band, so a local VHF signal reaching the radio directly is one
possibility; more noise from the antenna, LNA or upconverter at 21 MHz is
another. A recording's spectrum would tell.
