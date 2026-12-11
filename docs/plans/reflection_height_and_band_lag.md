# Plan: reflection height, then the lag $\tau_{12}$ between bands

Status: plan, in progress. Written 2026-12-06. `TickTimer` and the
pilot-delay correction of the band difference are written and tested on
simulated samples (see "Tick timer results"). `band_lag` is written and
tested on synthetic series (see "Band lag results"). `iono/geometry.py`
and `iono/profile.py` are written and reproduce the report's tables (see
"Geometry and profile results"). The height fit is not started.

Sources: `reports/SUMMARY_REPORT.tex`, Section 7 (vertical wave number),
Section 8 (virtual height from the second ticks), Section 9 (virtual height
from elevation), Section 10 (error budget, `profile_err.py`) and Section 11
(20 MHz); and the existing `wwvdsp` modules.

## Goal

Two measurements at one station, on one path, for two WWV bands that both
reflect in F2:

1. **Reflection heights** $h_1 < h_2$ of the two bands, and above all their
   difference $\Delta h = h_2 - h_1$ with its standard deviation. The report
   asks for a few km on $\Delta h$.
2. **The lag $\tau_{12}$** between the two bands' band-passed Doppler
   records, with its standard deviation.

Together they give the vertical wave number (report, Section 7):

$$
k_z = \frac{\omega\,\tau_{12}}{h_2 - h_1}, \qquad
\left(\frac{\sigma_{k_z}}{k_z}\right)^2 \approx
\left(\frac{\sigma_{\tau}}{\tau_{12}}\right)^2 +
\left(\frac{\sigma_{\Delta h}}{\Delta h}\right)^2 .
$$

Band pairs (report, Sections 10 and 11): 5/10 MHz at night
($\Delta h \approx 36$ km), 10/15 MHz by day (about 15 km, marginal),
10/20 MHz by day when $f_oF_2 \gtrsim 9$ MHz (20 to 35 km).

## Overview

```mermaid
flowchart TD
    IQ["IQ, one channel per band<br/>(same ADC, same decimating filter)"]
    IQ --> INT["CoherentIntegrator (existing)<br/>raw phasors: carrier and two pilots"]
    IQ --> TT["TickTimer per band<br/>(new, dsp/tick.py)"]
    INT -- "carrier phase at each tick" --> TT
    INT --> CI["PilotReference, KalmanDoppler<br/>(existing)"]
    TT --> DT["tick arrival per band, per minute<br/>minus pilot_delay_s<br/>difference between bands: t2 - t1"]
    CI -- "pilot_delay_s" --> DT
    SONDE["Ionosonde prior<br/>foF2, hmF2, H, foE, foF1"] --> FIT
    DT --> FIT["Profile fit<br/>(new, iono/height.py)"]
    GEO["Path geometry<br/>(new, iono/geometry.py)"] --> FIT
    FIT --> DH["h1, h2, delta h, sigma"]
    CI --> PH["station_phase, align, pieces<br/>(existing, tid/series.py)"]
    PH --> LAG["band_lag<br/>(new, tid/vertical.py)"]
    LAG --> TAU["tau_12, sigma, coherence"]
    DH --> KZ["k_z"]
    TAU --> KZ
```

The two halves share only the samples and the existing phasor stages, so
they can be built and tested separately. Part 1 is the larger piece of
work.

## What exists and is reused

| Existing | Used for |
|---|---|
| `dsp/burst.py` `BurstTimer` | The model for the tick timer: replica built in the frequency domain, delay of any fraction of a sample, Newton fit of delay with the carrier's amplitude and phase, noise from the residual, acquire then track. |
| `dsp/coherent.py`, `dsp/pilot.py`, `dsp/reference.py`, `dsp/kalman.py` | The carrier phase of each band, unchanged. The raw integrator output also gives `TickTimer` the carrier phase at each tick. |
| `dsp/pilot.py` `pilot_delay_s` | The analogue chain's group delay per band, subtracted from the tick times (Section 1.3). |
| `dsp/doppler.py` `DopplerAnalyzer` (`n_lines`, `line_fraction`), `kalman_nis` | Mode-mixing flags for both parts. |
| `tid/series.py` `station_phase`, `align`, `pieces` | Two bands of one station on one grid, cut at gaps and segment changes. `align([ph, ph], [col_1, col_2])` already does it. |
| `tid/velocity.py` | Its per-piece processing (average to 10 s, zero-phase Butterworth band-pass, trim) is what $\tau_{12}$ needs too. |
| `sim/samples.py` `Component.envelope`, `channel_samples` | Samples of a carrier with ticks at a known delay. |
| `profile_err.py` (repository root) | The profile model and fits A, B, C of Section 10: a script that runs at import. Becomes a library. |

Nothing in `wwvdsp` times the WWV ticks today, and nothing compares two
bands of one station.

## Decisions to make before starting

1. **How tick times travel through the pipeline.** `BurstTimer` returns a
   list of `BurstTime` and `SteeredReceiver` collects them. The rule for
   `wwvdsp.dsp` is samples or `Phasors` in, `Phasors` out, extras in
   `info`. **Decided 2026-12-06: `TickTimer` returns `Phasors`.** It takes
   the channel's samples and raw phasors (Section 1.2) and returns those
   phasors, unchanged, with its results added to `info` per tone
   (`tick_time_s`, `tick_sigma_s`, `tick_snr_db`, `tick_drift_s`,
   `tick_flags`), in the block that holds each stack's time, NaN
   elsewhere and in the pilot columns. It sits between the integrator and
   `PilotReference`, so downstream code reads only `Phasors` and
   `pilot_delay_s` arrives in the same `info`. It holds blocks back by one
   stack; `flush` releases the rest, the last partial stack without a tick
   time.
2. **Share code with `BurstTimer` or copy it.** The Newton fit of delay
   against a replica spectrum is the same problem. **Decided 2026-12-06:
   shared.** The fit is `fit_delay` in `wwvdsp/dsp/_delayfit.py`, with the
   edge taper; `BurstTimer` calls it with the frequency free, `TickTimer`
   with it fixed. `BurstTimer`'s outputs are bit for bit what they were
   (compared on three noisy runs) and its tests pass unchanged.
3. **Where the new analysis lives.** Recommended: a new sub-package
   `wwvdsp/iono` for geometry, the profile model and the height fit (they
   are not sample processing and not network analysis), and
   `wwvdsp/tid/vertical.py` for the lag. `profile_err.py` at the root then
   becomes a short script that calls the library.
   **Decided 2026-12-06** (the user asked for `iono/geometry.py` and
   `iono/profile.py`): the sub-package exists. `profile_err.py` is
   untouched for now; it becomes a script over the library when the fit
   (`iono/height.py`) is written.
4. **Move the per-piece band-pass out of `tid_velocity`** into a helper in
   `tid/series.py`, so that the lag and the velocity use the same filter
   (they must use the same period band for one TID). It touches tested
   code. Alternative: duplicate about 15 lines.
   **State 2026-12-06:** the helper exists, `band_passed` in
   `tid/series.py`, and `band_lag` uses it. `tid_velocity` is untouched and
   still has its own copy of the same steps; switching it over is still to
   decide.

## Part 1: reflection height

### 1.1 The observable

A tick is 5 ms of 1000 Hz at the start of each second, absent on seconds 29
and 59. It measures group delay. Per band,
$t_i = t_\mathrm{emit} + \delta^\mathrm{tx}_i + P'_i/c + \delta^\mathrm{rx}_i$,
and the difference between two bands cancels $t_\mathrm{emit}$:

$$
t_2 - t_1 = \frac{P'_2 - P'_1}{c}
 + (\delta^\mathrm{tx}_2 - \delta^\mathrm{tx}_1)
 + (\delta^\mathrm{rx}_2 - \delta^\mathrm{rx}_1).
$$

- Receiver term: both bands come from one ADC stream. In the TRX-Duo
  recorder `wwv5`, `wwv10` and `wwv15` go through the same symmetric
  decimating FIR (16 kSPS, flat to $\pm 6$ kHz; the one existing run is at
  9.6 kSPS, flat to $\pm 3$ kHz), and `meta.json` gives each channel's
  `first_sample_input_time`, the same for the three. The digital delays
  cancel. The tick needs about $\pm 1.2$ kHz, so either rate passes it.
- Analogue chain: the station's WWV antenna is broadband and there is no
  preselector (confirmed 2026-12-06), so the difference between bands
  should be a few ns (my estimate). It is removed with the pilots all the
  same (decided 2026-12-06): each band's `pilot_delay_s` is subtracted
  from its tick time (Section 1.3).
- Transmitter term: unknown, constant. It biases $\Delta h'$, not its
  variation. One configuration number, zero until calibrated.
- 1 µs of $t_2 - t_1$ is about 0.48 km of virtual-height difference by
  the report's flat-Earth formula. **On the sphere it is 0.41 km** at
  $h' = 250$ km and 0.36 km at 300 km (`iono/geometry.py`, 2026-12-06;
  see "Geometry and profile results"). Figures elsewhere in this plan
  that use 0.48 km per µs are about 15 % too large in km.

Expected precision from noise alone, at $-90$ dBm and $-129$ dBm/Hz
(39 dB-Hz): tick energy over noise density
$E/N_0 = 39 + 10\log_{10}(0.5 \times 0.005) = 13$ dB, which gives 25 µs per
tick from the phase of the 1 kHz tone, 3.3 µs per band per minute, about
5 µs on the difference, about $\pm 2$ km. This agrees with the report.

### 1.2 `TickTimer` (`wwvdsp/dsp/tick.py`)

One timer per band, fed that band's channel samples and the raw phasors
that the band's `CoherentIntegrator` made from the same samples:
`process(x, ph) -> Phasors`, `flush() -> Phasors`, `reset()`. It returns
the phasors it was given with the tick results in `info` (decision 1).

**Signal model.** In the carrier's frame, in a window from 10 ms before a
second to 30 ms after it, the signal is carrier plus tick only:

$$
x(t) = A\,e^{j\theta}\,\bigl[1 + m\,s(t - t_a)\bigr] + \text{noise},
\qquad s(t) = \sin(2\pi \cdot 1000\,t),\ 0 \le t < 5\ \mathrm{ms}.
$$

WWV silences its other modulation from 10 ms before each second to 25 ms
after it, and the time-code pulses start 30 ms after the second. (From
memory of NIST SP 432; to be confirmed.) The replica is the whole
bracket, carrier guards included, as in `BurstTimer`.

**Carrier phase from the phasors** (decided 2026-12-06). The phase
$\theta$ at each tick is not estimated from the window. It is taken from
the carrier column of the raw phasors:

- **Raw means before any correction:** `steer_phase` plus the phasor's
  angle, as the integrator returns it. `PilotReference` and
  `LineReference` remove the chain and clock phase, which the samples
  still carry, so their output is the wrong phase here.
- **Interpolated to the tick.** Blocks are 1.024 s, ticks 1.000 s apart,
  so a tick is up to half a block from a block centre. The unwrapped phase
  is interpolated linearly between the two neighbouring block centres
  (under 1 mrad of error at 1 mHz/s of Doppler rate). A second without two
  valid neighbouring blocks is skipped.
- **One sample counter.** Block centres are at
  $(k + \tfrac12) N - \tfrac12$ samples of the same stream the timer
  cuts its windows from.

**The pilots are subtracted first.** They sit 4.9 kHz either side of the
carrier, inside the window's band, and are not part of the tick's model.
Each other tone in the phasors is subtracted from the samples at the
amplitude and phase its own column gives, interpolated like the carrier's
(`remove`, default every other column). In simulation, pilots 10 dB below
the carrier and left in moved the fitted time by about 0.5 µs; at or above
the carrier's level they stopped the timer finding the tick at all.
Subtracted, they make no difference up to 30 dB above the carrier.

Turning each window by $-\theta$ puts the carrier on the real axis and the
tick with it, which is what removes the half-cycle ambiguity of the 1 kHz
tone. At 39 dB-Hz the phasor phase is good to 7.9 mrad, against about
42 mrad from 35 ms of carrier in the window, and it holds up about 15 dB
further down, so the timer also works on weak bands. A phase error
$\varepsilon$ does not bias the delay; it scales the tick by
$\cos\varepsilon$.

**Why stack before fitting.** The correlation of a tick with its replica
has peaks 1 ms apart under a 5 ms triangle, so the neighbouring cycle's
peak is 80 % of the right one. At 13 dB per tick I estimate about 5 % of
single ticks would be timed a whole cycle (1 ms) off. So:

1. **Acquire.** Fold the channel at the 1 s period and correlate with the
   tick over the whole second, summed over 10 to 20 s, to find the tick
   position on the sample counter (16000 samples per second at 16 kSPS,
   9600 at 9.6 kSPS: whole numbers).
2. **Per second.** Cut the 40 ms window at the predicted position and
   turn it by the carrier phase interpolated from the phasors. The
   window's own mean (the tick is five whole cycles, so the mean is the
   carrier) is kept as a diagnostic only: its angle after turning should
   be near zero.
3. **Stack.** Sum the turned windows over `stack_s` (default 60 s),
   weighted by the carrier amplitude from the phasors. The noise is taken
   as steady over a stack (the median of `noise_density`). Weighting each
   second by its own block's noise estimate was tried and dropped: that
   estimate is good to about 15 %, and next to a strong carrier it varied
   by 11 dB from block to block, which moved the stack's effective time
   by several seconds. Skip seconds 29 and 59 (no tick) and second 0 (the
   0.8 s minute tone does not match the replica), labelled from `epoch_s`
   (`skip_seconds`; with an epoch that is not UTC, skip none). Stacks are
   cut on a grid of `stack_s` from `epoch_s`, so all bands of a board
   stack the same seconds. Two half stacks, the first and the second
   30 s, are fitted alongside the full one. Not done: flagging a stack
   that lacks the two gaps where the labels put them.
4. **Fit the stack.** Coarse: the peak of the correlation with the replica
   selects the cycle (58 ticks give 31 dB, so the 20 % margin is about
   15 standard deviations). Fine: Newton steps on the delay, with
   amplitude fitted, on the full replica spectrum, tapered at the channel
   edge as `BurstTimer` does. The two half stacks are fitted the same way,
   starting from the full stack's delay.
5. **Report** per stack, in `info` of the block that holds the stack's
   time: arrival of the tick's start in seconds on the channel's sample
   clock, its standard deviation from the residual, $E/N_0$, the number of
   seconds used, the drift between the half stacks, and flags.
   The stack's time is the weighted mean time of the seconds used, with
   the stacking weights: with a steady drift the fitted arrival is the
   arrival at that time.
6. **Track.** The next stack is searched around the last position. After
   `max_misses` empty stacks, acquire again.

**Flags (reject the stack).** A second correlation peak more than 0.3 ms
from the first above a threshold (two hops or two layers); residual
$\chi^2$ well above 1 (a widened or distorted tick); per-second amplitudes
that fade below a floor for most of the stack; and, from the phasor side,
more than one Doppler line in `DopplerSpectra` or high `kalman_nis` in the
same minute.

**Half-stack drift flag.** The arrival fitted to the second half minus
that of the first half, over the time between their weighted mean times,
is the drift rate. Expected: under 4 µs per minute from the ionosphere
(0.6 µs quiet, about 2 µs in a TID, about 3.5 µs at sunrise or sunset; my
estimates) and 0.6 µs from an MV89A $10^{-8}$ off. Each half is good to
about 4.7 µs at 39 dB-Hz, so their difference to about 6.6 µs. The flag is
set when the difference exceeds `drift_sigma` (default 4) of its own
standard deviation, or when the halves disagree by more than a quarter
cycle (250 µs: a mode change inside the stack, or one half on the wrong
cycle). A jump of half a cycle (0.5 ms) is a special case: the two halves
cancel in the stack, so the stack gives no tick time at all.

**Polarity.** Whether WWV's tick starts by raising or by lowering the
carrier is not known to me. The two look alike half a cycle (0.5 ms)
apart, at 90 % of the correlation. `polarity` is +1 (default), -1, or
None to take the better fit and report it as the sign of `tick_depth`.
The first run on a recording should use None. It is the same on every
band, so the band difference does not depend on it.

**Carrier diagnostic.** The rms angle of the per-second window means after
turning. Where it is well above its noise value, the carrier phase moved
within the blocks (multipath); reported, and a flag above a threshold.

**Clock rate.** At the base the fold period is the nominal 1 s on the
MV89A's counter. On a crystal-clocked station a 1 ppm error moves the tick
by 60 µs across a one-minute stack. It is the same for both bands, so the
difference is unbiased, but the stack blurs: the fold period should follow
the tick positions already found. First version: base station only.

**Points to watch.**

- **WWVH.** It shares 5, 10 and 15 MHz and sends its tick (1200 Hz, 5 ms)
  at the same instant. From the Bay Area its path is about 3990 km against
  1508 km, so its tick should arrive about 8 ms after WWV's (my estimate),
  inside the window treated as plain carrier. The 1200 Hz tone is
  orthogonal to 1000 Hz over 5 ms and does not overlap in time, so the
  delay fit should hardly move, but the noise estimate and the carrier
  guard do see it. Either shorten the window's tail when WWVH is present
  or add its tick to the model. Its carrier is a separate, existing
  problem for the phase.
- **Tick shape.** The transmitter's audio chain and the channel filter
  shape the tick. The replica is the ideal one. A wrong shape shows as a
  larger residual, hence a pessimistic sigma, and cancels in the band
  difference if the bands' chains are alike. A measured template (a long
  stack on a strong, quiet night) is a later option.
- **Whether the 1 kHz tone is phase-locked to the second** is listed as
  not verified in the report. The band difference needs only that all
  bands carry the same audio.

### 1.3 Analogue chain delay from the pilots

Decided 2026-12-06: the pilots' delay cancels the analogue chain in the
tick times.

`PilotReference` already reports `pilot_delay_s` per block: the slope of
phase between the two pilots, 9765.625 Hz apart, smoothed over `window_s`
(100 s). That is the chain's group delay at the band, the same quantity a
tick sees, for everything after the point where the pilots are coupled
in. Per band and per stack,

$$
t_i^\mathrm{corr} = t_i - \overline{d_i},
$$

where $\overline{d_i}$ is the mean of `pilot_delay_s` over the stack's
blocks, and the band difference uses $t^\mathrm{corr}$. A flag (`pilot_delay`)
turns the correction off, so the two results can be compared.

What has to be handled:

- **How the pilots are made** (stated by the user, 2026-12-06): a
  4882.8 Hz signal is mixed with the 10 MHz reference, so the two pilots
  are the sidebands of one modulation and keep a fixed phase relation. A
  mixer gives sidebands with phases $\beta \pm \alpha$ for a carrier phase
  $\beta$ and a modulating phase $\alpha$, so their difference is
  $2\alpha$ whatever the carrier's phase: `pilot_delay_s` is the chain's
  group delay plus the time origin of the 4882.8 Hz signal.
- **The constant.** `pilot_delay_s` is meaningful only up to a constant
  (its docstring says so): each pilot's phase is unwrapped from its first
  block, so each band's value is off by an unknown multiple of
  $1 / 9765.625\ \mathrm{Hz} = 102.4$ µs, plus the time origin above. So
  the difference $\overline{d_2} - \overline{d_1}$ is taken modulo 102.4 µs
  and folded to within $\pm 51.2$ µs of a calibration constant (zero at
  first). The true difference is ns, so the fold is safe.
- **One 4882.8 Hz signal for all bands** (stated by the user, 2026-12-06:
  the same signal is mixed with the 5, 10 and 15 MHz references). Its
  time origin is therefore the same in every band and drops out of the
  difference: no constant per band has to be calibrated for the generator.
  What is left in `calibration_s` is only a difference between the bands'
  pilot injection paths, if there is one.
- **The recording's start time.** The pilots' phase difference at sample
  zero contains $2\pi \cdot 9765.625\ \mathrm{Hz} \cdot t_0$, with $t_0$
  the start of the run. All bands have the same pilot spacing and the same
  first sample, so this term is the same in every band and cancels in the
  difference (my derivation; a test checks it).
- **What this assumes of the two bands.** Their channels start at the
  same sample of one sample clock, and their phasors carry the same
  `epoch_s`. If one band's channel started $\Delta$ later, its pilot delay
  would be off by $\Delta$ (modulo 102.4 µs) and so would the corrected
  difference. `tick_difference` refuses phasors with different epochs; it
  cannot see a start offset that the epochs do not record. Whether the
  recordings in `data/` meet this has not been checked.
- **What is covered.** The pilots go in after the antenna (stated by the
  user, 2026-12-06), so the correction covers the chain from there to the
  ADC. Not covered: the antenna itself, which is broadband (a few ns
  between bands, my estimate), and any difference between bands in the
  pilots' own injection path, which adds to the constant.
- **Sign.** `PilotReference`'s `sign` sets the sign of the delay. A test
  with a simulated chain delay fixes it: adding a delay to one band's
  chain must leave $t^\mathrm{corr}_2 - t^\mathrm{corr}_1$ unchanged.
- **Noise added.** With pilots at 30 dB-Hz or better, about 50 ns or less
  after the 100 s smoothing (my estimate), against 3.3 µs on the tick.
- **Latency.** `PilotReference` releases blocks half a window (50 s) late;
  the corrected tick time of a stack is available once its blocks are.

Absolute tick times (the fit's `absolute` mode) keep a constant per band
from the pilots, lumped with the others (Section 1.7).

Built (2026-12-06), in `wwvdsp/dsp/tick.py`: `stacks(ph)` gives one row
per stack with the pilot delay averaged around it; `tick_difference(lower,
upper)` gives the corrected difference, the plain one, and what was
removed (`chain_s`). The pilots' delay holds the channel's digital filters
too, so those cancel even if two bands' filters differ.

### 1.4 Geometry (`wwvdsp/iono/geometry.py`)

Spherical throughout (the surface drops 44 km over 750 km). With Earth
radius $R$, ground range $D$ and $\varphi = D / 2R$:

$$
P' = 2\sqrt{R^2 + (R + h')^2 - 2R(R + h')\cos\varphi}, \qquad
R + h' = \frac{R\cos\varepsilon}{\cos(\varepsilon + \varphi)} .
$$

Functions: path from two coordinates (range, midpoint, bearing);
`group_path(h_virtual)` and its inverse; `incidence(h_virtual)` (the
`cos_inc` of `profile_err.py`); `virtual_height(elevation)` and its
inverse. Checks from the report: 1508 km and the midpoint at 39.5°N,
113.8°W; $\mathrm{d}h'/\mathrm{d}P' \approx 1.6$ at 250 km; 14.6° for
250 km and 18° for 303 km; 15 km per degree.

### 1.5 Profile model (`wwvdsp/iono/profile.py`)

Ported from `profile_err.py`, same physics: Chapman F2, Chapman E by day,
optional F1 ledge; vertical virtual height by integrating the group index;
oblique paths by Martyn's theorem with the curved-Earth incidence angle,
iterated; no magnetic field. Changes: no work at import, no global random
generator, a `Profile` dataclass, and a fixed quadrature in place of
`quad` so that a fit takes milliseconds (a day at one fit per minute is
1440 fits).

Functions: `reflection_height(f, profile)`, `virtual_height(f, profile)`,
`oblique(f, profile, path)` returning $h'$, $h_r$ and $P'$, and `muf`.
Checks from the report: day, 10 MHz at 186 km and 15 MHz at 201 km; night,
5 MHz at 212 km and 10 MHz at 248 km; the 20 MHz table of Section 11.

**As built (2026-12-06)**, both modules, in km, MHz and degrees:

- `geometry.py`: `Path` (made with `Path.between(tx, rx)` or from a
  range) with `group_path_km`, `group_delay_s`,
  `virtual_height_from_group_path_km`, `dh_dgroup_path`, `cos_incidence`,
  `incidence_deg`, `elevation_deg`, `virtual_height_from_elevation_km`,
  `dh_delevation`; and `great_circle_km`, `midpoint`, `bearing_deg`.
- `profile.py`: `Profile` (F2's three numbers, $f_oE$, $f_oF_1$; the E
  and F1 heights and thicknesses are fields with the script's values as
  defaults), `reflection_height`, `virtual_height`, `oblique` (returns an
  `Oblique`: $h'$, $h_r$, $P'$, group delay, vertical frequency,
  elevation, layer) and `muf(profile, path, layer)`.
- The integral is a fixed Gauss-Legendre rule (24 panels of 16 points)
  after the substitution $h = h_r - s^2$.
- The oblique equation $h' = h'_v(f\cos i(h'))$ is solved by the script's
  damped iteration until it is within 1 km, then by secant steps to
  $10^{-7}$ km, so that a fit can take derivatives. The script stopped at
  0.01 km.
- **Which solution.** The equation can have several: an E-layer one by
  day, the low ray in F2, the high ray near the MUF. `oblique` returns the
  one reached from `start_km` (default 250, the script's start: the F2 low
  ray in every case of the report).
- The MUF is found from the other side: every vertical frequency $f_v$
  that reflects in the layer asked for is the equivalent of the oblique
  frequency $f_v / \cos i(h'_v(f_v))$, and the MUF is the largest.

### 1.6 Height fit (`wwvdsp/iono/height.py`)

Input per fit interval (default 5 min, a weighted mean of the unflagged
tick stacks): the tick time of each band with its sigma, and a prior
profile ($f_oF_2$, $h_mF_2$, $H$, $f_oE$, $f_oF_1$) with sigmas, from the
ionosonde.

Fit $f_oF_2$, $h_mF_2$ and $H$ by least squares with the prior as extra
residuals, as `fit` in `profile_err.py` does, with two changes:

- **Residuals in time, not height.** The model predicts $P'_i/c$ per band
  and is compared with the measured tick times directly. Converting
  $t_2 - t_1$ to $\Delta h'$ first needs an assumed $h'$ (the factor
  $\mathrm{d}h'/\mathrm{d}P'$ goes from 1.6 at 250 km to about 1.35 at
  300 km).
- **Any number of bands.** Two give method C. A third F2 band (20 MHz)
  adds a residual.

Modes, as flags: `difference` (method C: only differences between bands,
no calibration of absolute time; the default) and `absolute` (method B:
needs the constant of Section 1.7). An F1 term is fitted whenever the
prior reports one; the report finds the daytime result unusable without
it.

Output per interval: $h_r$ of each band, $\Delta h$ of each pair, their
standard deviations (from the fit's covariance, carried to the heights by
finite differences), the fitted profile, and flags: a band within 10 % of
the MUF, a band predicted to reflect in E, the fit pinned at a bound.

Check: a Monte Carlo with the report's assumptions reproduces its table
(night 5/10: B 4 and 2.8 km, C 33 and 3.3 km; day 10/15: B 13 and 6.6 km,
C 27 and 4.4 km), and the fit's own sigma agrees with the scatter.

### 1.7 Absolute height from elevation (later; needs an antenna pair)

Section 9: the phase of a baseline pointing at WWV,
$\phi_b = kB\cos\varepsilon$, gives $\varepsilon$ and so $h'$ with no
knowledge of the emission time. Averaged over quiet hours it fixes the
constant in the tick times, which mode `absolute` needs; calibrated, the
difference between the two heights is the layer's tilt. It is limited by
antenna phase calibration (about 10 km per degree of phase on 30 m) and by
tilts, not by noise. The geometry functions of 1.4 cover it. The
measurement needs two antennas along the WWV bearing on the two ADC
channels, which is not part of this plan's first pass.

## Part 2: the lag $\tau_{12}$

### 2.1 Definition and sign

Band 1 is the lower frequency and reflects lower. $\tau_{12}$ is the time
by which band 2's record follows band 1's:

$$
x_2(t) \approx a\,x_1(t - \tau_{12}) .
$$

For a perturbation $\propto \cos(\omega t - k_z z)$ this gives
$\omega\tau_{12} = k_z (h_2 - h_1)$: positive for upward phase motion,
negative for downward phase motion (upward energy flow, the usual case, in
which the higher band leads). The sign is to be fixed against the
simulator of Section "Tests", as was done for the velocity.

The quantity that enters $k_z$ is the phase lag
$\Delta\psi = \omega\tau_{12}$. It is unambiguous only for
$|\Delta\psi| < \pi$, that is $\Delta h < \lambda_z / 2$. With
$\lambda_z$ of 100 to 250 km and $\Delta h$ of 15 to 36 km, $\Delta\psi$
is 0.4 to 2.3 rad, so the peak nearest zero lag is the right one, with the
least margin at night on short vertical wavelengths.

### 2.2 Input

The two bands' phases from one station's `Phasors`, after the pilot (or
reference-link) correction and `KalmanDoppler`:
`align([ph, ph], [col_1, col_2])`, then `pieces`. The lag between two
Doppler records equals the lag between the two phase records (the same
derivative on both), so the phase is used directly, as `tid_velocity`
does.

Use `station_phase`'s phase (the filter's phase state, or the measured
phase), not `kalman_freq_hz`. The Kalman filter is causal, its Doppler
estimate lags, and the lag depends on `rate_noise` and on C/N0, both of
which differ between bands: a delay difference between the bands that
would add straight to $\tau_{12}$. The phase state lags far less. A test
measures what is left.

### 2.3 `band_lag` (`wwvdsp/tid/vertical.py`)

Per continuous piece, the same processing as the velocity: average to
`resample_s` (10 s), zero-phase band-pass in one period band (default 10
to 90 min; the same band as the velocity, so each TID gets its own
$k_z$), trim the ends. The filter is identical for both bands and adds no
lag between them.

Estimator, recommended: the **cross-spectrum**.

1. Multitaper (DPSS) cross-spectrum
   $S_{12}(f) = \langle X_2(f)\,X_1^*(f) \rangle$ and coherence
   $\gamma^2(f)$ of the two filtered series, averaged over tapers and
   pieces.
2. Phase lag per frequency in the band, $\Delta\psi(f) = -\arg S_{12}(f)$,
   with variance $(1 - \gamma^2) / (2 n\,\gamma^2)$ for $n$ averages.
3. $\tau_{12}$ from a weighted fit of $\Delta\psi(f) = 2\pi f\,\tau_{12}$
   through the origin over the bins with coherence above a threshold.

It gives $\Delta\psi$ where the power is (no separate estimate of the
period), a sigma from the coherence, and shows when a single delay does
not fit (several waves with different $k_z$: the phase is not a straight
line through the origin). Cross-check: the peak of the time-domain
cross-correlation nearest zero lag, interpolated; the two must agree
within their errors.

Result, a `BandLag` dataclass in the style of `TIDVelocity`: `tau_s`,
`sigma_tau_s`, `phase_rad` and `period_s` at the power-weighted mean
frequency, `coherence`, the per-frequency arrays, `tau_xcorr_s`, the time
span and the two RF frequencies. Options: `band_s`, `segments`,
`resample_s`, `trim_s`, and `window_s` with a hop for a lag that changes
through a wave packet (default: all pieces together).

**As built (2026-12-06)**, where it differs from the above:

- **Align first.** The time-domain cross-correlation is not only a
  cross-check: its peak within half the mean period of zero lag is taken
  first, band 2 is shifted by it (a fraction of a sample by linear
  interpolation), and the cross-spectrum is taken of the aligned records.
  The fit then gives the remainder, which is added to the shift and the
  step repeated until it is under a hundredth of a sample. Two reasons.
  The tapers average over a band $2W$ wide, across which a lag of minutes
  turns the phase by a radian or more. And a fit of a remainder is off by
  a fraction of it, because a bin's phase is taken at the bin's centre
  while the power may sit to one side: with the shift only to the nearest
  10 s sample the lag came out up to 1 s wrong.
- **Tapers.** Every piece gets the same $W$ in Hz, `time_bandwidth`
  ($NW$, default 8) over the longest piece's length, so a longer piece
  gives more tapers; $2W$ is cut down to the band's width for short
  records. Bins are $2W$ apart, so nearly independent: 3 bins for a 12 h
  record, 7 for 24 h.
- **Sigma.** The variance $(1 - \gamma^2) / (2 n \gamma^2)$ alone gave a
  sigma 10 to 50 % too small (the weights come from the same few tapers
  as the phases). `sigma_tau_s` is the larger of that and a jackknife over
  the tapers; both are in the result.
- **`phase_rad` and `period_s`** use the mean frequency of the cross-power
  on a grid finer than the bins.
- **`ambiguous`** is set when the phase lag is within `margin_rad`
  (0.5 rad) of $\pi$, or the correlation's maximum is at the edge of its
  search. A lag beyond half a period reads as the one a period less and
  is not flagged unless it lands near $\pi$.
- **No result** (`tau_s` NaN) when no bin reaches `min_coherence` (0.5).
- **Windows** are a second function, `band_lag_windows(phases, dt_s,
  window_s, hop_s)`, returning a list.

### 2.4 What biases the lag

- **Mode content.** Both bands must be one-hop F2 for the whole window.
  Use the tick flags, the Doppler line count and the MUF flag of 1.6 to
  cut the record before filtering.
- **Path weighting.** The higher band's phase also integrates the
  perturbation at the heights where the lower band reflects, a common part
  at zero lag, so the mirror formula probably underestimates $|k_z|$ (my
  reading; the end-to-end test measures it). See "Combining".
- **A common term at zero lag from the clock.** The MV89A's wander scales
  with frequency as the TID does, but in a 10 to 90 min band I estimate it
  at a small fraction of a radian, against several to tens of radians of
  TID. Negligible at the base; at a crystal station the reference-link
  correction must be on.
- **What the band-pass leaves of a slow trend** (measured 2026-12-06,
  not dealt with). After the default trim of one longest period, a
  constant Doppler offset of 0.1 Hz (a ramp in phase) leaves up to 7.5 rad
  at the start of a piece, 4 rad at the first sample kept; an 800 rad
  daily sine leaves 0.7 rad, a 5000 rad one 2.6 rad. Trimming two longest
  periods cuts these by 8. The remainder has the same shape in both bands
  at zero lag, so it pulls the lag toward zero where the TID is weak. The
  same filter is in `tid_velocity`. Removing a straight line from each
  piece before filtering, which I first proposed, is not a general cure
  (measured 2026-12-06 on 12 h pieces, largest remainder after the
  default trim):

  | Trend | As now | Line removed | Parabola removed |
  |---|---|---|---|
  | Constant 0.1 Hz offset | 7.6 rad | 0 | 0 |
  | 800 rad daily sine | 0.70 rad | 0.70 rad | 0.25 rad |
  | 5000 rad daily sine (other phase) | 2.6 rad | 5.4 rad | 2.2 rad |
  | 5000 rad daily sine and 0.1 Hz offset | 10.1 rad | 5.4 rad | 2.2 rad |

  It removes the part due to a constant frequency offset and can make
  the part due to a curved trend larger. My reading: the remainder is set
  by the record's slope at its ends, where the filter starts as if the
  record had been constant before, and a fitted line changes those slopes
  either way. Nothing is applied yet. The measured remedy so far is the
  longer trim (two longest periods: 8 times less, at 3 h more lost per
  piece).
- **A bin with no signal in it.** Without any noise, a bin that holds only
  leakage and rounding still shows a coherence of 1 and gets a full
  weight; on test series made of a few sinusoids this moved the lag by
  1.3 s. With 0.1 rad of white noise per sample it did not. Not expected
  in real records (the TID fills the band), but the reason the synthetic
  tests carry noise.
- **The Kalman filter.** Measured: see "Band lag results". The fear of
  Section 2.2 is not borne out; the filter's own lag is well under a
  second for either the phase state or the Doppler.
- **Noise** pulls nothing but lowers the coherence. The report expects
  only 0.6 rad of lag by day on 10/15 MHz, so the daytime sigma matters.

### 2.5 Notes: the DPSS (multitaper) cross-spectrum

Written 2026-12-06 to explain what `band_lag` does and why. The code is
`_spectra`, `_fit` and `_estimate` in `wwvdsp/tid/vertical.py`.

```mermaid
flowchart LR
    A["two band-passed<br/>records, per piece"] --> B["cross-correlation<br/>peak near zero lag"]
    B --> C["shift band 2<br/>by that lag"]
    C --> D["multiply by each<br/>DPSS taper, transform"]
    D --> E["sum over tapers:<br/>S11, S22, S12 per bin"]
    E --> F["coherence and<br/>phase per bin"]
    F --> G["fit one delay<br/>through the origin"]
    G -->|"remainder"| C
    G --> H["tau, sigma<br/>(formal, jackknife)"]
```

**Why one transform is not enough.** The cross-spectrum is an
expectation, $S_{12}(f) = \mathrm{E}[X_2(f)\,X_1^*(f)]$. One transform of
each record gives one complex number per frequency. Its phase is an
estimate of the phase lag, but there is nothing to judge it by: the
coherence

$$
\gamma^2(f) = \frac{|S_{12}(f)|^2}{S_{11}(f)\,S_{22}(f)}
$$

computed from a single product $X_2 X_1^*$ is 1 at every frequency,
whatever the data. Several independent products have to be averaged. The
usual way (Welch) cuts the record into segments; here the longest period
is 90 min and a piece is 9 h after trimming, so segments long enough to
resolve the band would be few. The multitaper method gets the independent
products from the whole record instead.

**The tapers.** For a record of $N$ samples at spacing $\Delta$ and a
chosen half-bandwidth $W$ (Hz), the discrete prolate spheroidal sequences
(DPSS, Slepian sequences) $v_k[n]$, $k = 0, 1, \ldots$ are the windows
whose energy is most concentrated in $|f| \le W$. They are the
eigenvectors of

$$
\sum_{m=0}^{N-1} \frac{\sin 2\pi W \Delta (n - m)}{\pi (n - m)}\, v_k[m] = \lambda_k\, v_k[n] ,
$$

and the eigenvalue $\lambda_k$ is the fraction of $v_k$'s energy inside
$|f| \le W$. The first $2NW - 1$ of them, with $NW = N \Delta W$ the
time-bandwidth product, have $\lambda_k$ close to 1; the rest leak. They
are orthonormal, $\sum_n v_k[n]\, v_j[n] = \delta_{kj}$. $v_0$ is a
bell-shaped window; each further one has one more sign change, so
together they weight all parts of the record, where a single bell-shaped
window discards its ends.

**The estimate.** Each record is multiplied by each taper and
transformed (the "eigencoefficients"), $i = 1, 2$:

$$
Y_k^{(i)}(f) = \sum_{n=0}^{N-1} v_k[n]\, x_i[n]\, e^{-j 2\pi f n \Delta} ,
$$

and the spectra are sums over the $K$ tapers (and over pieces):

$$
\hat S_{11} = \sum_k |Y_k^{(1)}|^2, \qquad
\hat S_{22} = \sum_k |Y_k^{(2)}|^2, \qquad
\hat S_{12} = \sum_k Y_k^{(2)}\, Y_k^{(1)*} .
$$

Because the tapers are orthogonal and confined to $\pm W$, the $K$
products at one frequency are nearly uncorrelated when the spectrum does
not change much within $f \pm W$, and each is the true cross-spectrum
averaged over $f \pm W$. So the method trades frequency resolution $2W$
for $K \approx 2NW - 1$ averages. Then

$$
\hat\gamma^2 = \frac{|\hat S_{12}|^2}{\hat S_{11}\, \hat S_{22}}, \qquad
\Delta\hat\psi = -\arg \hat S_{12}, \qquad
\mathrm{var}\,\Delta\hat\psi \approx \frac{1 - \gamma^2}{2 n\, \gamma^2}
$$

for $n$ averages. With $x_2(t) = a\,x_1(t - \tau)$,
$X_2 = a X_1 e^{-j 2\pi f \tau}$, so $\arg S_{12} = -2\pi f \tau$ and
$\Delta\psi = 2\pi f \tau$: the sign convention of Section 2.1.

Two properties of $\hat\gamma^2$ matter. It is biased upward by about
$(1 - \gamma^2)^2 / n$: two unrelated records show $\hat\gamma^2 \approx
1/n$, not 0. And for unrelated records the chance that it exceeds $c$ is
$(1 - c)^{n-1}$: with $n = 15$ and the threshold of 0.5, about
$6 \times 10^{-5}$ per bin.

**The numbers here.** With `time_bandwidth` $NW = 8$:

| Record | Piece after trimming | $W$ | Resolution $2W$ | Tapers | Bins in the 10 to 90 min band (1.48 mHz) |
|---|---|---|---|---|---|
| 12 h | 9 h | 0.247 mHz | 0.49 mHz | 15 | 3 |
| 24 h | 21 h | 0.106 mHz | 0.21 mHz | 15 | 7 |

The total number of averages, bins times tapers, is about the record's
length times the band's width whatever $NW$ is; $NW$ only chooses between
more bins and more tapers per bin. More tapers per bin gave the better
sigma in simulation (Section 2.3, "As built").

**Choices made in `band_lag`**, each simpler than the general method:

- The transform is evaluated directly at the bin frequencies (no FFT
  grid), so pieces of different lengths share one set of bins.
- $W$ is the same in Hz for every piece: a piece of length $T_p$ gets
  $NW_p = W T_p$ and $\lfloor 2 NW_p \rfloor - 1$ tapers (at least one,
  with $NW_p$ at least 1), so a longer piece counts for more.
- The tapers are weighted equally. Thomson's adaptive weights, which
  guard against leakage from strong parts of the spectrum far away, are
  not used: the band-pass has already removed what lies outside the band.
- Bins are $2W$ apart, so that neighbouring bins share almost no
  frequencies and can be treated as independent in the fit.

**Why the records are aligned first.** $\hat S_{12}(f)$ averages
$S_{12}$ over $f \pm W$. With a lag $\tau$ its phase turns by
$4\pi W \tau$ across that band: 0.93 rad for 300 s on a 12 h record. The
average of a rotating phasor is shorter (the coherence reads low) and its
angle is that of the frequencies where the power is, not of the bin's
centre (the phase is biased when the spectrum slopes, as a red spectrum
does). Shifting band 2 by the lag first leaves $S_{12}$ with almost no
phase slope, and the fit finds only the small remainder.

**The fit.** Over the bins with $\hat\gamma^2$ above `min_coherence`,
weighted by $1 / \mathrm{var}\,\Delta\hat\psi$, the remainder
$\delta$ minimises $\sum_i w_i\,(r_i - 2\pi f_i \delta)^2$ with $r_i$ the
phase left in bin $i$ after the shift:

$$
\delta = \frac{\sum_i w_i f_i r_i}{2\pi \sum_i w_i f_i^2}, \qquad
\sigma_\delta = \frac{1}{2\pi \sqrt{\sum_i w_i f_i^2}} ,
$$

and $\tau_{12}$ is the shift plus $\delta$. The line goes through the
origin because a pure delay has no phase at zero frequency. The reduced
$\chi^2$ of the fit tells whether one delay describes all bins.

**The jackknife.** The weights $w_i$ come from the same few tapers as
the phases, so a bin that by chance shows a high coherence gets too much
weight and $\sigma_\delta$ comes out too small. The jackknife does not
rely on the formula: the whole fit is repeated $n$ times, each time with
one taper's products left out of the sums, giving $\tau_{(i)}$, and

$$
\sigma_\mathrm{jack}^2 = \frac{n - 1}{n} \sum_{i=1}^{n} \bigl(\tau_{(i)} - \bar\tau\bigr)^2 .
$$

`sigma_tau_s` is the larger of $\sigma_\delta$ and $\sigma_\mathrm{jack}$.

**References.** The first four were checked against bibliographic
records on 2026-12-06 (title, journal, pages, DOI); the books and the
chapter are cited from memory and their details were not checked.

1. D. J. Thomson, "Spectrum estimation and harmonic analysis,"
   *Proceedings of the IEEE* 70(9), 1055–1096, 1982.
   doi:10.1109/PROC.1982.12433. The multitaper method: tapers,
   eigencoefficients, adaptive weights.
2. D. Slepian, "Prolate spheroidal wave functions, Fourier analysis, and
   uncertainty. V: The discrete case," *Bell System Technical Journal*
   57(5), 1371–1430, 1978. doi:10.1002/j.1538-7305.1978.tb02104.x. The
   sequences themselves and their eigenvalues.
3. G. C. Carter, "Coherence and time delay estimation," *Proceedings of
   the IEEE* 75(2), 236–255, 1987. doi:10.1109/PROC.1987.13723. The
   statistics of the estimated coherence (bias, the distribution for
   unrelated records) and of the delay.
4. C. H. Knapp and G. C. Carter, "The generalized correlation method for
   estimation of time delay," *IEEE Transactions on Acoustics, Speech,
   and Signal Processing* 24(4), 320–327, 1976.
   doi:10.1109/TASSP.1976.1162830. A delay from a cross-spectrum weighted
   by the coherence; the weighted fit here is of that family.
5. D. J. Thomson and A. D. Chave, "Jackknifed error estimates for
   spectra, coherences, and transfer functions," in *Advances in Spectrum
   Analysis and Array Processing*, vol. 1, ed. S. Haykin, Prentice Hall,
   1991. The jackknife over tapers.
6. D. B. Percival and A. T. Walden, *Spectral Analysis for Physical
   Applications: Multitaper and Conventional Univariate Techniques*,
   Cambridge University Press, 1993. Textbook treatment of the tapers and
   of how to choose $NW$.
7. J. S. Bendat and A. G. Piersol, *Random Data: Analysis and
   Measurement Procedures*, Wiley (4th ed. 2010). The variance of the
   cross-spectrum's phase, $(1 - \gamma^2) / (2 n \gamma^2)$.
8. `scipy.signal.windows.dpss`, the routine used for the tapers:
   <https://docs.scipy.org/doc/scipy/reference/generated/scipy.signal.windows.dpss.html>

### 2.6 Is there a TID? The velocity fit's `explained`

Added 2026-12-06 at the user's request: `TIDVelocity.explained`, the
fraction of the Doppler's mean square that the fitted drift accounts for,

$$
\texttt{explained} = 1 - \frac{\sum_k \bigl(r_k + s\,V \cdot g_k\bigr)^2}{\sum_k r_k^2} ,
$$

with $r_k$ the band-passed $\mathrm{d}\phi/\mathrm{d}t$, $g_k$ the
gradient and $s$ the symmetry factor. The intended use: a mark of whether
one travelling disturbance was there, and so whether `band_lag`'s
`period_s` (a mean frequency, Section 2.3) can be read as a wave's period.

Measured on the simulator of `tests/test_tid_velocity.py` (6 h records,
3 h fitted):

| Case | `explained` |
|---|---|
| One pattern drifting at $V$ (two waves, 15 km array) | 0.998 |
| One plane wave | 0.9996 |
| Two patterns with different velocities in one band | 0.79 |
| Nothing drifting (each station an independent random walk), 20 trials | 0.07 on average, 0.23 at most |

Limits:

- It is not 0 for unrelated data: about the number of fitted components
  over the independent values in the record ($2 / 32 = 0.06$ here, as
  measured). Shorter fits raise that floor.
- Two TIDs with different velocities still give 0.79, so a threshold has
  to be set with care, and from real data.
- It is one number for the whole fitted record. A TID in part of it gives
  a middling value. A value against time needs a windowed version (not
  written).
- A high value says one pattern is drifting over the array. It does not
  say the pattern is periodic: a single pulse drifting past fits as well
  as a wave. So a high value makes `period_s` the centre of that
  disturbance's spectrum; whether the spectrum has a spike is a separate
  question, which needs the spectrum itself (`band_lag` does not return
  it yet).
- The two results describe the same TID only if the same `band_s` and
  the same stretch of time went into both.

## Combining: $k_z$

`vertical_wavenumber(lag, heights)` in `tid/vertical.py`: $\Delta h$ is
the mean of the fit intervals inside the lag's time span, its sigma the
larger of the fit's sigma and the scatter, and

$$
k_z = \frac{\Delta\psi}{\Delta h_\mathrm{eff}} .
$$

First version: $\Delta h_\mathrm{eff} = \Delta h$ (true heights).

Refinement, my proposal for the report's "ray tracing gives the
correction", not validated: with the fitted profile, compute each band's
weighting function $w_i(h)$ (the change of phase path per change of
density at height $h$). A wave $\propto e^{-jk_z h}$ then gives the phase
lag
$$\Delta\psi(k_z) = \arg\!\int w_1 e^{-jk_z h}\,\mathrm{d}h - \arg\!\int w_2 e^{-jk_z h}\,\mathrm{d}h,$$which is solved for $k_z$ at the measured $\Delta\psi$. No ray tracing,
but the same limits as the profile model (no magnetic field, flat layers).

The dispersion relation and the neutral wind (Sections 7.2 and 7.3) are
outside this plan.

## Tests

| Test | Checks |
|---|---|
| `tests/test_iono_geometry.py` | The report's geometry numbers; round trips. |
| `tests/test_iono_profile.py` | The report's reflection heights, MUF factor and 20 MHz table. |
| `tests/test_iono_height.py` | Fit recovers a known profile; modes B and C; the Monte Carlo table (slow, marked). |
| `tests/test_tick.py` | Samples from `sim/samples.py` with a new `tick_envelope`: no bias over fractional delays; 3.3 µs per minute at 39 dB-Hz and the reported sigma matching the scatter; two bands with a known difference; seconds 0, 29, 59; 0.3 Hz of Doppler; a WWVH tick 8 ms later; a second ray 6 ms later is flagged; two rays 30 µs apart that fade (O and X) and a ray 250 µs later: how far the stack's delay moves. Carrier phase from the phasors: carrier off the channel centre, a steered integrator, invalid blocks, 22 dB-Hz with five-minute stacks; corrected phasors given by mistake are detected (the carrier diagnostic). Drift: a steady 3 µs per minute gives the arrival at the stack's time and no flag; jumps of 60 µs and 1 ms set the flag, a jump of 0.5 ms gives no tick time. Lock lost and found again; polarity; in a chain before `PilotReference`. Written, 33 tests, all pass. |
| `tests/test_tick.py` (pilot delay) | Two bands with pilots and a chain delay per band added in the simulation: $t^\mathrm{corr}_2 - t^\mathrm{corr}_1$ does not move, whatever the run's start time; the 102.4 µs fold; the sign; strong pilots subtracted. Written, 8 tests, all pass. |
| `tests/test_band_lag.py` | Two series with a known lag and noise: no bias, sigma matches; gaps and segments; the sign; a warning near $\pm\pi$; through `KalmanDoppler` with a different `rate_noise` per band: the residual bias. Written, 16 tests, all pass. |
| `tests/test_vertical.py` | End to end on `wwvdsp/sim/layer.py` (new): a Chapman layer displaced by a wave of known $k_z$, giving each band's phase path and group path by the equivalence theorems. Recovers $k_z$, fixes the sign, and measures the path-weighting correction. |

## Tick timer results

`TickTimer` on samples from `sim/samples.py` (a carrier with 0.3 Hz of
Doppler, ticks at full depth, 16 kSPS, 1.024 s blocks, one-minute stacks),
2026-12-06. All figures are from simulation; no recording has been run.

| Case | Result |
|---|---|
| No noise, five delays, 16 and 10 kSPS | error under 0.06 µs (the simulated tick is not band-limited and aliases a little); depth reads 1.000 |
| 39 dB-Hz, 22 stacks | 3.0 µs rms against 3.3 µs predicted; reported sigma 3.4 µs; stack $E/N_0$ 30.5 dB against 30.6; residual $\chi^2$ 0.97; no flags |
| 39 dB-Hz, the halves | difference 6.7 µs rms, reported 6.75 µs |
| 30 dB-Hz | 10.3 µs rms, reported sigma 9.4 µs |
| 25 dB-Hz, one-minute stacks | no tick times: the stack is below `min_snr_db` (18 dB) |
| 22 dB-Hz, five-minute stacks, `acquire_s` 300 | times within 4 sigma |
| Carrier 500 Hz off centre; steered integrator; every 17th block invalid; 9.6 kSPS with 1 s blocks | within 4 sigma, no flags |
| Phasors turned by 0.8 rad before the timer | carrier flag set; `tick_carrier_rad` reads 0.8 |
| Steady drift of 3 µs per minute | arrival at the stack's time to 0.1 µs; halves differ by 1.48 µs (1.475 expected); no flag at 39 dB-Hz |
| Jump of 60 µs or 1 ms inside a stack | drift flag on that stack only; the timer follows the tick |
| Jump of 0.5 ms inside a stack | no tick time for that stack (the halves cancel); the timer follows |
| Second ray 6 ms later, half amplitude | second-arrival flag on every stack |
| Second ray 250 µs later, half amplitude | **74 µs late, no flag** |
| O and X: 30 µs apart, amplitudes 1 and 0.7, 20 mHz apart | **12 µs late on average (their weighted mean), no flag** |
| WWVH: 1200 Hz tick 8.2 ms later, own carrier, 10 dB down | no bias, no flags; depth reads 0.9 |
| WWVH at equal strength | times scatter to 15 µs; second-arrival, $\chi^2$ and carrier flags set |
| Inverted tick with `polarity=1` | 0.5 ms off, depth 0.89; with `polarity=None` or -1: right, depth -0.99 |
| Ticks stop for 5 min, return 0.2 s later | no tick times in between; found again at the new time |
| Noise only, or a carrier without ticks | no tick times; every block still returned |
| Pilots 10 dB below to 30 dB above the carrier, subtracted | tick times agree to 0.2 µs |
| Pilots 30 dB above the carrier, not subtracted | no tick times |
| Two bands with chain delays of 2.0 and 0.3 µs (also 40 and 1 µs), 80 dB-Hz | `chain_s` reads the difference to 0.005 µs; corrected difference right to 0.15 µs (the plain one is off by the chains' difference) |
| The same with other origins of the 4882.8 Hz signal and other start times, one needing the fold | the same |
| Two bands at 39 dB-Hz, chains 20 and 1 µs, pilots 10 dB down, 12 stacks | corrected difference off by 0.2 µs on average, 5.1 µs rms (reported sigma 4.9 µs); the plain one is 19.2 µs off; the pilots' own scatter is 0.08 µs |

Not built yet, and so not in these figures: the check of the gaps at
seconds 29 and 59, a fold period that follows a crystal clock, a model or
mask for WWVH's tick, a measured tick shape.

### Open: 0.1 µs offset of the corrected difference at 80 dB-Hz

Noted 2026-12-06, not traced. 80 dB-Hz stands for "nearly no noise", so
what is left is a bias of the method or of the simulation.

| Run at 80 dB-Hz | Error per stack, µs |
|---|---|
| One band, no pilots | under 0.06 either way |
| One band (10 MHz), pilots present and subtracted | $-0.08, -0.08, -0.02, -0.05, -0.09, -0.03$ |
| Two bands, corrected difference | $+0.13, +0.15, +0.09, +0.04, +0.14, +0.09$ |

The reported sigma is 0.03 to 0.04 µs per stack, about 0.05 µs on a
difference, so an offset of 0.1 µs with one sign is a bias, not noise. It
is not in the pilot delays: `chain_s` matched the chains' difference to
0.005 µs. It is in the tick times.

Two candidates (my guesses, neither checked):

- Aliasing of the simulated tick, which switches on and off instantly and
  is not band-limited. Its error depends on where the tick falls between
  samples; the two bands have different delays, so their errors need not
  cancel (two of 0.06 µs with opposite signs give 0.12 µs). This would
  belong to the simulator: a recording has been through the receiver's
  filters.
- What is left of the pilots after subtraction (amplitude and phase
  interpolated between 1.024 s blocks). This would be in real data too and
  would grow with the pilots' level, though 30 dB of level moved the tick
  time by under 0.2 µs.

The check that separates them: the same two bands and delays with the
pilots switched off. If the 0.1 µs stays, it is the aliasing. For scale,
0.15 µs is about 0.07 km of virtual-height difference, against 3.3 µs of
noise per one-minute stack at 39 dB-Hz.

## Band lag results

`tests/test_band_lag.py`, 16 tests, all pass (full suite: 259). Synthetic
series only; no recording.

Series of sinusoids (12 lines, periods 15 to 60 min, amplitude tens of
rad), band 2 a delayed and scaled copy, with a daily trend of 800 and
1700 rad, offsets, and 0.1 rad of white noise per 1.024 s sample:

| Case | Result |
|---|---|
| Lags of 0, 37, 240, $-300$, 601.3 s over 12 h | recovered within 0.01 s |
| Bands swapped | the opposite sign |
| 10 min missing in one band (24 h) | lag unchanged; both pieces used |
| A jump of 7 cycles in one band, segments given | lag unchanged |
| No piece of 4.5 h or more | an error |
| Single 30 min wave, lag 0.2 of a period | 360 s, not flagged |
| The same, lag 0.46 of a period | flagged ambiguous |
| The same, lag 0.65 of a period | reads $-0.35$ of a period, not flagged |
| A lag of 120 s that becomes 300 s after 12 h, 4 h windows | each window within 3 s outside the change |

Gaussian series (spectrum $\propto f^{-2}$, periods 5 min to 3 h), a
common signal delayed by 200 s plus independent in-band noise of the given
amplitude ratio in each band; 60 trials each:

| Record, noise ratio | Band coherence | Error rms, s | Mean sigma, s | Error over sigma, rms | Correlation peak alone, rms s | No result |
|---|---|---|---|---|---|---|
| 12 h, 0.1 | 0.98 | 2.7 | 2.8 | 0.97 | 4.8 | 0 |
| 12 h, 0.3 | 0.82 | 8.2 | 8.6 | 0.97 | 13.6 | 0 |
| 12 h, 1.0 | 0.24 | 77 | 89 | 1.5 | 163 | 48 |
| 24 h, 0.1 | 0.98 | 1.6 | 1.7 | 1.04 | 2.9 | 0 |
| 24 h, 0.3 | 0.84 | 5.1 | 5.0 | 1.07 | 8.3 | 0 |
| 24 h, 1.0 | 0.26 | 65 | 55 | 1.05 | 32 | 35 |

Bias: in the 60 trials the mean errors at 24 h were $+0.5$ and $+1.4$ s,
a little over two standard errors (the two rows share their signals). A
further 200 trials at a noise ratio of 0.3 gave $-0.14 \pm 0.34$ s (24 h,
lag 200 s), $+0.65 \pm 0.37$ s (24 h, lag $-200$ s) and $+0.10 \pm
0.64$ s (12 h): no bias found at that level. At a noise ratio of 1 most trials give no result, and those
that do are not to be trusted (mean error $-62$ s at 12 h): a band
coherence near 0.25 is too low. The fit's own sigma, without the
jackknife, was 12 to 26 % too small in the first two noise levels.

Through `KalmanDoppler` (8 h, lag 200 s, sinusoids, band 2 at twice the
phase), compared with the same series unfiltered:

| `rate_noise` lower / upper, C/N0 lower / upper | Phase state, s | Integrated `kalman_freq_hz`, s |
|---|---|---|
| $0.25 \times 10^{-10}$ / $10^{-10}$, 45 / 45 dB-Hz | $+0.00$ | $-0.01$ |
| $10^{-10}$ / $10^{-10}$, 45 / 30 dB-Hz | $-0.01$ | $+0.04$ |
| $10^{-12}$ / $10^{-9}$, 40 / 40 dB-Hz | $+0.04$ | $-0.14$ |
| $10^{-13}$ / $10^{-9}$, 30 / 45 dB-Hz (lower band lost track 4 times) | $+0.29$ | $-0.66$ |

Not done: the physical sign (that upward phase motion gives a positive
lag) and the path-weighting correction, which need `sim/layer.py`;
`vertical_wavenumber`; any run on a recording.

## Geometry and profile results

`tests/test_iono_geometry.py` (8 tests) and `tests/test_iono_profile.py`
(12 tests), all pass. Path: WWV to 37.6°N, 122.1°W, as in
`profile_err.py`.

Geometry, against the report:

| Quantity | Report | `geometry.py` |
|---|---|---|
| Ground range | 1508 km | 1508.0 km |
| Midpoint | 39.5°N, 113.8°W | 39.45°N, 113.76°W |
| $\varphi$ | 0.118 rad | 0.1183 rad |
| Elevation for $h' = 250$ km | 14.6° | 14.60° |
| $h'$ for 18° | 303 km | 302.7 km |
| $\mathrm{d}h'/\mathrm{d}\varepsilon$ | 15 km per degree | 15.1 km per degree |
| Point Arguello to the midpoint | 790 km | 790 km |
| $\mathrm{d}h'/\mathrm{d}P'$ at 250 km | 1.6 (flat Earth) | **1.37** (1.20 at 300 km) |
| Virtual height per µs | 0.48 km | **0.41 km** at 250 km |

The last two differ because the report's formula is its flat-Earth form.
On the sphere the mirror stands 44.6 km higher above the chord than above
the surface, $\mathrm{d}h'/\mathrm{d}P' = p / (2 (R + h' - R\cos\varphi))$
with $p$ half the group path. The same tick noise is therefore about 15 %
less height error than the report and this plan say (5 µs on a band
difference is about 2.1 km of $\Delta h'$, not 2.4).

Profile model, against the report:

| Quantity | Report | `profile.py` |
|---|---|---|
| Day, 10 MHz $h_r$ | 186 km | 185.9 km |
| Day, 15 MHz $h_r$ | 201 km | 201.4 km |
| Day, 5 MHz | E layer or absorbed | E layer, 94 km |
| Night, 5 MHz $h_r$ | 212 km | 212.3 km |
| Night, 10 MHz $h_r$ | 248 km | 248.1 km |
| 20 MHz table, all six rows: MUF and $h_r$ at 10, 15, 20 MHz | | every entry agrees to the digits printed |
| MUF over $f_oF_2$ at $h_mF_2$ of 230, 250, 280 km | 2.4, 2.3, 2.1 | 2.42, 2.29, 2.14 |
| The same at 320 km | 1.9 | **1.97** |
| 20 MHz opens at $f_oF_2$ of | about 8.7 MHz | between 8.6 and 8.8 MHz |

Numerical:

- The fixed integral against an adaptive one (`quad`): within 1 m over
  300 frequencies in each of three profiles, except just above $f_oE$
  (5 m at $f_v = 3.006$ MHz, where $h'$ is 277 km and rising without
  limit).
- `oblique` takes 0.65 ms; `muf` 27 ms.
- The derivative of $h'$ with respect to $f_oF_2$ is the same with steps
  of $10^{-3}$ and $10^{-5}$ MHz to 1 %.

Found on the way (model results, not checked against anything else):

- **By day the model has a second, E-layer path on 10 MHz.** With
  $f_oE = 3$ MHz the E layer's MUF on this path is 13.3 MHz. The 10 MHz
  E-layer ray reflects at 99 km, arrives at 4° elevation and 0.21 ms
  before the F2 ray. The model has no absorption, which is strongest for
  such a low ray by day, so whether it is seen is for the recordings to
  say; `TickTimer` would show it as an earlier arrival. 15 MHz is above
  the E layer's MUF and has only the F2 path.
- At night 10 MHz is 10 % under the MUF (11.1 MHz) with the nominal
  profile: the report's warning that such periods must be flagged.

Found on 2026-12-07 when sources were looked up (`references.md`,
Section 7; Davies, NBS Monograph 80, 1965):

- **The model's layer is the "beta" Chapman form, not the "alpha" form
  the script's comment names.** The code has $f_p^2 \propto N =
  N_m \exp(1 - z - e^{-z})$ (Davies, eq. 1.36); an alpha-Chapman layer
  has a factor $\tfrac12$ in the exponent (eq. 1.32). For the same $H$
  the code's layer is thinner: near the peak, as an alpha-Chapman layer
  of scale height $H / \sqrt{2}$. The report's numbers are reproduced
  either way, because the port keeps the script's formula. It matters
  when $H$ comes from an ionosonde's fitted profile: which form that
  profile uses has to be known before its scale height is used as the
  prior. Nothing was changed in the model.
- **Martyn's theorem is exact only for a flat layer.** The model uses it
  with the curved-Earth incidence angle. Davies (Section 4.3.2) corrects
  the secant law for a curved layer by a factor $k$ of 1.0 to about 1.2,
  depending on distance and height. Its size on this path, and so the
  error in the model's heights and MUF, has not been worked out.

## Files

| File | Change |
|---|---|
| `wwvdsp/dsp/tick.py` | new: `TickTimer` (samples and raw phasors in), `stacks`, `tick_difference` with the pilot-delay correction (done) |
| `wwvdsp/dsp/_delayfit.py` | new: `fit_delay`, `edge_taper`, shared by the two timers (done) |
| `wwvdsp/dsp/pilot.py` | unchanged; `pilot_delay_s` is read as it is |
| `wwvdsp/dsp/burst.py` | the delay fit moved to `_delayfit.py` (decision 2; done, outputs unchanged) |
| `wwvdsp/iono/geometry.py`, `profile.py` | new (done) |
| `wwvdsp/iono/height.py` | new, not started |
| `wwvdsp/tid/vertical.py` | new: `BandLag`, `band_lag`, `band_lag_windows` (done); `vertical_wavenumber` still to write |
| `wwvdsp/tid/series.py`, `velocity.py` | `band_passed` added to `series.py` (done); `velocity.py` not yet switched to it (decision 4); `TIDVelocity.explained` added (Section 2.6) |
| `wwvdsp/sim/samples.py` | `tick_envelope`, `pilot_pair` with a chain delay (done) |
| `wwvdsp/sim/layer.py` | new: the test layer with a wave |
| `profile_err.py` | becomes a script over `wwvdsp/iono` |
| `scripts/` | a script that runs the tick timers over a recording folder |

## Order of work

1. Rerun `profile_err.py` as it is and compare with the report's table
   (the report says it has not been rerun since the cases were merged).
2. `iono/geometry.py` and `iono/profile.py`, checked against the report:
   done, see "Geometry and profile results".
3. `tick_envelope` and `TickTimer` (carrier phase from the phasors, half
   stacks) and the pilot-delay correction of Section 1.3, on simulated
   samples: done, see "Tick timer results".
4. `TickTimer` on real recordings. First the runs already in `data/`
   (`run_0000_trx`: TRX-Duo, 300 s at 9.6 kSPS; `run_0002`, `run_0003`:
   station B's Pluto, 344 s and 763 s at 10 kSPS): the stacked tick's
   shape, WWVH, whether the timer locks. Then a night recording of some
   hours with `wwv5` and `wwv10`: the scatter of $t_2 - t_1$ from minute
   to minute against the 5 µs predicted, and how often stacks are flagged.
   This comes before the fit because multipath, not noise, is expected to
   set the limit (see "Risks"), and only data shows how much.
5. `iono/height.py`: the fit, its sigma, the Monte Carlo check.
6. `tid/vertical.py`: `band_lag` on synthetic series: done, see "Band lag
   results". Then on the same night recording (the lag needs hours: about three of the longest
   periods per piece, as for the velocity).
7. `sim/layer.py`, the end-to-end test, the path-weighting correction,
   $k_z$.
8. Later: elevation (1.7), a reader for ionosonde data, a 20 MHz channel,
   crystal-clocked stations.

## Risks

- **Rays closer than the tick's length are not seen by the timer**
  (measured in simulation, see "Tick timer results"): the time is pulled
  toward the second ray and no flag is set. Rejecting those minutes rests
  on the Doppler side (`DopplerSpectra.n_lines`, `kalman_nis`).
- **O and X modes (my estimate, not computed).** They differ in $h'$ by
  roughly 5 to 20 km (report, Section 14), that is 10 to 40 µs, far inside
  the tick's resolution of about 0.5 ms. The tick then shows one arrival
  whose delay is a weighted mean of the two and moves as they fade against
  each other. That is several times the 3 µs noise figure, so the
  $\pm 2$ km of the report is a floor. Stacking weights by amplitude, which
  helps; the size of what remains comes from step 4.
- **Daytime 10/15 MHz** stays marginal whatever is done here: 15 km of
  separation, 0.6 rad of lag, and the F1 layer.
- **The transmitter delay difference** between WWV's bands biases
  $\Delta h$ by 0.5 km per microsecond until it is calibrated.
- **The profile model** has no magnetic field and only Chapman layers;
  the fit's sigma does not include that.

## Open questions

- Whether the bands' pilot injection paths differ in delay (the only
  constant left in the pilot correction, Section 1.3). A bench check, or
  zero until shown otherwise.
- The pilots' level against the WWV carrier in real recordings: it sets
  how well they must be subtracted (Section 1.2).
- The polarity of WWV's tick (Section 1.2), to be read off the first
  recording.
- The pilots' C/N0 in the recordings, which sets the noise the correction
  adds.
- A night recording of some hours from the TRX-Duo (MV89A clock) with
  `wwv5` and `wwv10` is needed for steps 4 and 6. The runs in `data/` are
  5 to 13 minutes long: enough to look at ticks, too short for the lag
  and for a night's height record.
- WWV's tick format details used above (the silent 10 ms and 25 ms, the
  minute tone, doubled ticks for DUT1) and WWVH's 1200 Hz tick: confirm
  against NIST SP 432.
- WWV's antenna positions per band (NIST publishes them, to check) and
  any published transmitter delay per band.
- The ionosonde prior: by hand from GIRO DIDBase for Point Arguello at
  first, or a reader from the start?
- Is a 20 MHz channel planned on the TRX-Duo recorder? Today it keeps
  5, 10 and 15 MHz.
- Does an antenna pair along the WWV bearing exist, or is elevation
  (1.7) for later?
