# Plan: two-beacon reference link between the base and the offsite stations

Status: plan, not started. Written 2026-11-29. Revised for two beacons
(30 m and 17 m), a short vertical transmit wire, upright receive loops, a
third station built from a Ham It Up upconverter and a PlutoSky R2, and
(2026-12-01) a transmitter separate from the base, monitored over the air.

## The architecture

- **Transmitter.** A separate station on its own MV89A. It sends two BPSK
  references, one on 30 m (about 10.1 MHz) and one on 17 m (about
  18.1 MHz), 30 mW each, from one 5 m vertical wire. Nothing at the
  transmitter is measured locally.
- **Base station.** TRX-Duo on a second, independent MV89A, pilots injected
  into its analogue chain. Its upright loop receives WWV and both beacons
  over the air, through the same pilot-corrected chain.
- **Station A, about 1 km away.** TRX-Duo on its own crystal. One upright
  shielded mag loop with a broadband preamp receives WWV and both beacons in
  the same chain.
- **Station B, about 1 km away.** Ham It Up upconverter (125 MHz LO, own
  crystal) into a PlutoSky R2 (own crystal), DDC on the Pluto, same kind of
  loop. All tones arrive between 130 and 150 MHz.
- **No pilots or GPS offsite.** Local pilots are deferred.

Each offsite station corrects WWV in two steps:

1. Subtract, per beacon, the phase the base received, so that everything the
   transmitter did (clock, DAC, amplifiers, network, wire, radials) cancels.
2. Through the two differences, fit a straight line of phase against
   frequency, block by block, and subtract the line evaluated at each WWV
   frequency.

## What the two steps remove, exactly

Every phase is written at its own RF frequency, after the known DDS tunings
are taken out. Symbols:

| Symbol | Meaning |
|---|---|
| $x_T$, $x_0$ | time errors of the transmitter's and the base's MV89A |
| $d_{tx}(f)$ | transmitter chain phase: DAC, amplifiers, network, wire, radials |
| $\tau_0$, $\tau_k$ | path delay from the transmitter to the base and to station $k$ |
| $a_0(f)$ | base antenna and anything before the pilot injection point |
| $\alpha_k$, $\beta_k$ | station $k$'s flat phase and time error (see below) |
| $c_k(f)$ | the rest of station $k$'s chain: its curvature in $f$ |
| $\psi_k(f)$ | WWV's sky phase at station $k$ |

A tone at RF frequency $f$ measured at offsite station $k$ has phase

$$\phi_k(f) = s_k(f) + \alpha_k + 2\pi f \beta_k + c_k(f)$$

where $s_k(f)$ is what arrives at the antenna.

**Station A.** $\beta_A$ is the crystal's time error plus the chain's group
delay; $\alpha_A$ is the chain's non-delay phase (amplifier coupling
corners, loop resonance), and is small.

**Station B.** The Pluto's clock error $x_p$ scales the whole 130 to
150 MHz block, so it is a time error, in $\beta_B$. The Ham It Up LO adds
the same frequency and phase to every tone, so its phase $\theta_u$ lands in
$\alpha_B$ together with $-2\pi f_u x_p$. Exactly,

$$f_{\text{meas}} = \frac{f + f_u(1+x_u)}{1+x_p} - F_{\text{DDC}},$$

which is linear in $f$. The Pluto divides because it measures against its
own clock; its own LO and DDC come from that clock, so their error cancels in
its units and $F_{\text{DDC}}$ carries no error factor. The upconverter
sits only in the intercept, the Pluto in both, and two beacons fix both per
block. This is why the second beacon is needed at B, not only useful.

**What arrives.** Beacon $i$ at frequency $f_i$ reaches station $k$ and the
base as

$$s_k(f_i) = -2\pi f_i x_T + d_{tx}(f_i) - 2\pi f_i \tau_k + n_{k,i},$$

with $n_{k,i}$ the received noise. The base's chain is removed by its
pilots, but its antenna is not, and the base samples on its own clock, so it
measures

$$m_i = -2\pi f_i x_T + d_{tx}(f_i) - 2\pi f_i \tau_0 + a_0(f_i) + 2\pi f_i x_0 + n_{0,i}.$$

**Step 1.** The difference $y_i = \phi_k(f_i) - m_i$ is

$$y_i = \alpha_k + 2\pi f_i(\beta_k - x_0 - \tau_k + \tau_0) + c_k(f_i) - a_0(f_i) + n_{k,i} - n_{0,i}.$$

The transmitter has gone entirely: its clock $x_T$ and its whole chain
$d_{tx}(f)$, network, wire and radials included, because the base and the
offsite stations receive the same radiated field. This requires the base
series to be interpolated onto the offsite block times; the transmitter's
MV89A wanders slowly, so linear interpolation is adequate.

**Step 2.** The line through $(f_1, y_1)$ and $(f_2, y_2)$ at $f_W$ is

$$L(f_W) = w_1 y_1 + w_2 y_2, \qquad w_1 = \frac{f_2 - f_W}{f_2 - f_1}, \qquad w_2 = \frac{f_W - f_1}{f_2 - f_1},$$

and the corrected WWV phase at station $k$ is

$$\phi_k(f_W) - L(f_W) = \psi_k + 2\pi f_W(x_0 + \tau_k - \tau_0) + \Delta c_k(f_W) + w_1 a_0(f_1) + w_2 a_0(f_2) - \text{noise},$$

$$\Delta c_k(f_W) = c_k(f_W) - w_1 c_k(f_1) - w_2 c_k(f_2).$$

Everything in $\alpha_k$ and $\beta_k$ cancels exactly, at every band, at
both stations: crystal, Pluto clock, Ham It Up LO, chain delay, chain flat
phase.

**Comparison with the base.** The base's own pilot-corrected WWV phase is

$$\phi_0(f_W) = \psi_0 + 2\pi f_W x_0 + a_0(f_W).$$

Both carry the base clock $x_0$, and both carry the base antenna: the base
directly, the offsite stations through the line, as
$w_1 a_0(f_1) + w_2 a_0(f_2)$. In every difference between stations the
base clock cancels exactly and the base antenna cancels up to its own
curvature in $f$. Every station ends up on the base's clock and the base's
antenna. What remains in a difference is the WWV sky phases, the constant
path term $2\pi f_W(\tau_k - \tau_0)$, the offsite chain curvature
$\Delta c_k$, the base antenna's curvature, and noise.

**Pilots at the base must treat WWV and beacons alike.** The cancellation of
$a_0$ above assumes the base's chain is removed equally at the WWV and the
beacon frequencies. The pilot correction must therefore cover the beacon
channels as well, or neither. A chain error left on the beacons but removed
from WWV would not cancel.

**Line fit and chain phase versus delay.** With one reference frequency a
chain's flat phase and its delay are inseparable; with two they are the
intercept and slope.

**Noise cost.** The noise of both receptions, offsite and base, is mapped
onto WWV with these factors, relative to one beacon at the same level:

| WWV | $\sqrt{w_1^2 + w_2^2}$ |
|---|---|
| 5 MHz | 1.8 |
| 10 MHz | 1.0 |
| 15 MHz | 0.7 |
| 20 MHz | 1.3 |
| 25 MHz | 2.1 |

**No redundancy.** Two points fix a line with no check. At station A the
intercept should be small and slow, which is a health check. At station B
the intercept wanders with the Ham It Up crystal and carries no check. A
third beacon would give a residual; not planned.

**Continuity.** The line is fitted to unwrapped phase, and the extrapolation
weights (1.6 at 5 MHz, 1.9 at 25 MHz) amplify a slipped beacon cycle into a
10 to 12 rad step. Slip detection (issue 5) matters more than with one
beacon, at the base as well as offsite.

## Transmit antenna and network

A 5 m end-fed vertical wire over three or four ground radials, deliberately
not a half wave. At the feedpoint, roughly:

| Band | Length | Feedpoint, estimate | Character |
|---|---|---|---|
| 10.1 MHz | 0.17 lambda | 15 + 20 (loss) - j220 ohm | short, capacitive |
| 18.1 MHz | 0.30 lambda | 55 + 20 (loss) + j130 ohm | past quarter wave, inductive |

The resistive parts are already near 50 ohm; no step-down transformer (a 9:1
or 25:1 unun is for a near-half-wave wire and would make this worse). One
network serves both bands: a parallel L-C in series with the wire, inductive
below its resonance and capacitive above it, resonant near 12.6 MHz:

```
wire ---[ 1.2 uH || 130 pF ]--- coax centre
                                coax shield --- radials
```

Residual SWR about 1.4 and 1.5, under 0.2 dB loss. These are starting
values: measure the wire with a NanoVNA at both frequencies and solve again.
Air-core or type-6 powdered-iron inductor, C0G capacitors. Step 1 removes
the network's drift, but stable parts keep it from varying with azimuth
(issue 6). Choke
the coax at the feedpoint and keep the radials symmetric: otherwise the coax
becomes the counterpoise and the zenith null fills in.

## Link budget at 1 km

30 mW (+14.8 dBm) per beacon. Antenna gains counted as 0 dBi, which is 5 or
6 dB conservative. Noise is suburban external noise (ITU P.372),
-135 dBm/Hz at 10 MHz and -140 dBm/Hz at 18 MHz; the receive side is
external-noise limited, so the loop's efficiency cancels.

|                           | 10.1 MHz  | 18.1 MHz  |
| ------------------------- | --------- | --------- |
| transmit power per beacon | +14.8 dBm | +14.8 dBm |
| free space                | -52.5 dB  | -57.6 dB  |
| surface-wave attenuation  | -19 dB    | -26 dB    |
| efficiency and network    | -4.2 dB   | -2 dB     |
| received                  | -61 dBm   | -71 dBm   |
| C/N0                      | 74 dB-Hz  | 69 dB-Hz  |
| phase per 1.024 s block   | 0.14 mrad | 0.25 mrad |

The requirement is 45 dB-Hz (4 mrad per block, mapped onto WWV with the
factors above). There is 24 to 29 dB to spare. Commission at 60 mW, then
pad down to a few milliwatts: at 3 mW the beacons still give about 0.6 mrad
per block, and fall below band noise within about 3 km (60 mW reaches band
noise near 10 km).

## Receive antennas

- **Upright loops**, as for WWV: the vertically polarised surface wave
  arrives with a horizontal magnetic field, which an upright loop receives
  in its lobes. So WWV and both beacons share one loop, one preamp and one
  ADC input, and the whole chain is inside the correction.
- **Orientation.** The loop is a figure 8. Its response to the beacon is
  `cos` of the angle between the loop plane and the bearing to the base;
  likewise for WWV. If the two bearings are far apart, choose the plane
  between them; with 50 dB of margin the beacon can take 30 dB of null
  depth, so favour WWV. Never put the base in the null.
- **Front end stays broadband.** The curvature term `c_k(f)` is small only
  for a chain that is flat from 5 to 25 MHz. A tuned loop would make it
  large and frequency dependent.

## Issues, most serious first

### 1. The offsite oscillators are crystals

TRX-Duo crystal at A; Pluto crystal and Ham It Up crystal at B. Short-term
stability perhaps 1e-9 to 1e-10 at 1 to 10 s.

- **Correction block by block.** The line is fitted and applied in the same
  block, with no smoothing; a 1e-9 wander is 10 mHz at 10 MHz. The offsite
  oscillator noise is removed exactly because all tones go through the same
  ADC at the same instants. The cost is the beacons' own per-block noise.
- **Tone steering.** At 1 ppm the WWV carrier arrives 10 Hz off at A, far
  outside the integrator's +-0.49 Hz capture. The tracker measures both
  beacons' frequencies; the line through them in frequency gives each WWV
  tone's position, fed to the integrator's `offsets_hz`. At B the Ham It Up
  error moves every tone by the same amount: at an unknown stock tolerance
  (to verify; tens of ppm would be kilohertz at 125 MHz) the first
  acquisition must search widely, then steering takes over.
	- Elaboration: oscillator inaccuracy in offsite station crystals will cause the wrong frequency to be selected, up to 10 Hz. So we search for WWV initially and then adjust integration frequency in software.
- **Acquisition.** +-20 Hz at A; at B as wide as the Ham It Up tolerance,
  which fits easily in a 1 s FFT correlation over a 48 kSPS channel.

### 2. Station B needs all tones in one Pluto capture

The line removes the Ham It Up only if all tones go through the same LO
setting and the same sample clock. 5 to 25 MHz becomes 130 to 150 MHz:
20 MHz, the stock AD9363's limit exactly, with the band edges in its filter
roll-off. Options: drop 25 MHz at B (then 130 to 143.1 MHz, 13 MHz), or
unlock the 9363 to 56 MHz. The on-board DDC must produce one narrow channel
per tone (up to seven) from that one capture. The Ham It Up's LO leakage at
125 MHz is no longer needed.

### 3. Sky wave

A vertical has a null at the zenith, which is where a 1 km echo comes from
(within 0.1 degree). With a practical 20 dB null (imperfect radials, a
slightly sloping wire), and the upright loop's full response overhead:

The echo arrives $2h/c$ after the ground wave: about 0.67 ms (1.3 chips at
2 kchip/s) from sporadic E near 100 km, about 2 ms (4 chips) from F2 near
300 km. With root-raised-cosine chips (roll-off 0.4) at the transmitter and
in the replica, the correlation against the direct-path replica suppresses
the echo by the raised-cosine pulse at that delay: about 16 dB at 1.3 chips,
40 dB or more from 3.3 chips on.

| Echo                    | ground over sky | after correlation | phase ripple |
| ----------------------- | --------------- | ----------------- | ------------ |
| F2 daytime, 10.1 MHz    | 67 dB           | > 105 dB          | < 0.01 mrad  |
| sporadic E, either band | 51 dB           | 67 dB             | 0.5 mrad     |

At 18.1 MHz an F2 echo needs foF2 above 18 MHz and is rare. Sporadic E is
the case that matters, and the margin comes mostly from the vertical's
zenith null, not the code: the null depends on keeping the wire vertical and
the current on the radials, not the coax. The correlator's delay profile
(0.5 to 6 ms behind the prompt) is kept as a monitor; an echo seen there can
also be subtracted from the prompt, since its leak is the known pulse value
at the measured delay.

More notes on correlation:
- You're receiving +1 and -1 chips from BPSK. But there are actually 2 BPSK signals, and one of them is the echo from skywave. You know what the actual code is, so you shift it and multiply with the received code. Then sum it up. When at the direct wave, there's a peak. At the echo, another, smaller peak.
- You find the time delay for the big peak and multiply the signal by the code, i.e. the envelope. Then ref signal turns into a constant carrier, and you can measure the phase shift on that.

### 4. Beacon level at the base, and transmit spurs

- **Level at the base.** The base must receive the beacons, so its loop
  must not have the transmitter in its null. If the transmitter is close,
  the beacons are strong: about -20 dBm at 100 m and 30 mW per beacon. The
  target is below -40 dBm at the receiver (10.1 MHz is 100 kHz from WWV
  10 MHz, and the pilots must stay clean). Distance and lower power set it;
  at 1 km the level is the same as offsite, about -61 dBm.
- **Harmonics.** The second harmonic of 10.1 MHz is 20.2 MHz, inside the
  passband of any low-pass that passes 18.1 MHz, and 200 kHz from the WWV
  20 MHz candidate. Filter each beacon separately (one low-pass per DAC
  output) and combine after the filters, or use a diplexer.
- **Intermodulation.** A shared driver makes 2f_1 - f_2 = 2.1 MHz and
  2f_2 - f_1 = 26.1 MHz, both outside amateur bands. Either keep the driver
  linear enough to meet the spurious limit (Part 97.307), or amplify the two
  beacons separately and combine at the antenna side.

### 5. Cycle continuity

The beacons run continuously; any gap must be bridged by predicting the
phase from the offsite oscillator (good to about 0.06 rad per second of gap
at 1e-9). The 10 s identification break is near the limit; the WWV blocks
inside it are marked invalid offsite. Identify the two beacons at
different times so that one is always carrying code, and use the other to
predict across the gap: the prediction then follows the crystal through the
gap and only the chain's slow drift is extrapolated. A slip is detected by
the size of the step against that prediction. The extrapolation weights make
a slip a 10 rad step on WWV, so detection must be reliable before the fit.

### 6. What is left after both steps

- **Base clock and base antenna.** Common to all stations; cancel in every
  inter-station difference, the antenna up to its curvature in $f$.
  Absolute Doppler needs GPS at the base eventually. The transmitter's MV89A
  does not appear at all.
- **Chain curvature.** The part of each offsite chain's phase that is not
  a straight line in frequency between 5 and 25 MHz: amplifier coupling
  corners, the loop's L/R corner. Expected well under the 5 to 15 mrad/day
  of the flat part, and largest at 5 and 25 MHz.
- **Path.** The difference $\tau_k - \tau_0$ is constant apart from soil
  conductivity and moisture along the two paths: tens of mrad over days,
  partly flat in frequency (removed by the fit) and partly not. Microhertz
  in Doppler; matters only for absolute phase.
- **Azimuth dependence of the transmitter.** Step 1 cancels the transmitter
  only as far as it radiates the same phase toward the base and toward each
  offsite station. A vertical with symmetric radials does; uneven radials,
  or wet soil under some radials and not others, make the pattern's phase
  vary with azimuth. Keep the radials symmetric and the network's Q low.
  This is a fraction of the antenna's total drift, which may reach 0.1 rad
  when wet ground detunes the feedpoint.

### 7. Regulatory points (not legal advice)

- The beacons are operated under remote control with a control operator in
  attendance, not as automatic beacons, which is what allows 30 m and 17 m.
  Confirm the remote-control arrangement and logging.
- Identification every 10 minutes per beacon, CW on the unmodulated carrier.
- Data emissions below 28 MHz: 2.8 kHz bandwidth limit (verify the current
  text). 2 kchip/s with root-raised-cosine roll-off 0.4 is exactly 2.8 kHz.
- Publish the sequences, so the emission is not encoded to obscure meaning.
- Frequencies: 30 m is 50 kHz wide and secondary; 17 m is 18.068 to
  18.168 MHz. Avoid FT8 (10.136, 18.100), FT4 (10.140, 18.104), WSPR
  (10.1387, 18.1046) and the NCDXF beacon on 18.110 MHz. A continuous
  2.8 kHz signal in a CW segment is unfriendly even at a few milliwatts;
  another reason to pad down.

## Design

### Signal

- **Codes.** Two published maximal-length sequences of 2047 chips at
  2 kchip/s (1.0235 s), different sequences on the two beacons so that a
  mis-tuned channel cannot lock onto the wrong one. Root-raised-cosine shaping,
  roll-off 0.4. The period gives each offsite station timing to a fraction
  of a chip, which aligns the sample counters to about 1 us with the
  surveyed path delay.
- **Carriers.** Both from the transmitter's DACs, one per DAC output,
  clocked by its MV89A. Choose frequencies with the DDS phase-increment
  quantisation in mind.
- **Identification.** Every 10 minutes per beacon, 10 s of CW, staggered by
  5 minutes between the beacons (issue 5).
- **Schedule.** Continuous.

### Transmitter

```
DAC 1 (10.1 MHz) -> LPF 1 -> driver --+
                                       +-> combiner -> choke -> L-C network -> 5 m wire
DAC 2 (18.1 MHz) -> LPF 2 -> driver --+                                       radials
```

Clocked by the transmitter's MV89A. No monitoring at the transmitter; the
base does it over the air.

### Channel allocation

The `sdr_receiver` design has eight DDC channels on one clock.

| Station | Channels |
|---|---|
| Base | five WWV and two beacons, all on input 1, pilots covering all seven |
| A | five WWV and two beacons, all on input 1 |
| B | the same seven, from the Pluto's on-board DDC |

### Offsite processing (sample domain)

New module `wwvdsp/dsp/code.py`:

- `ReferenceCode(sequence, chip_rate, rolloff)` builds the shaped replica.
- `CodeIntegrator(sample_rate, code, carrier_offset_hz, block_seconds)`:
  acquisition by FFT correlation over one period with a configurable
  frequency search, early-late tracking of the code delay at the direct-path
  peak, wipe-off, then `CoherentIntegrator`, so the output is ordinary
  `Phasors` with the same block timing as the WWV channels. `info` carries
  `code_delay_s`, lock state, carrier frequency, and the delay profile.
- Hand-over for the identification interval: when the code correlation
  drops and a steady carrier is present, integrate the carrier directly.

### Correction (phasor domain)

- `Phasors` gains `center_hz` (DDC tuning, so tones from different channels
  have absolute frequencies) and `epoch` (time of sample 0).
- `Phasors.join_columns(parts)` puts the WWV and beacon tones of one station
  side by side; they share the sample counter, so block times agree exactly.
- `SubtractReference` (new, `wwvdsp/dsp/reference.py`): per beacon, forms
  $z_k \bar{z}_0$ after interpolating the base's beacon phasors onto the
  offsite block times. The transmitter's clock and chain are slow, so linear
  interpolation is adequate.
- `LineReference` (new, same module): per block, unwraps the two beacon
  phases continuously, fits the line, applies `w_1, w_2` at each WWV tone,
  propagates the beacons' noise into each tone's `noise_density`, and
  reports the intercept and slope as diagnostics. Slip detection lives here.
- `ClockSteer`: the same line in frequency, from the beacons' measured
  frequencies, updates the WWV integrators' `offsets_hz` between blocks.
- The base publishes its beacon phasors (time, phasor, noise, valid) over
  the network; offline, files are enough.

### Pipeline at an offsite station

```
DDC (5 WWV tones)  --> CoherentIntegrator --+   (offsets steered by ClockSteer)
DDC (2 beacons)    --> CodeIntegrator x2 ---+--> join_columns
                                                --> SubtractReference(base beacon phasors)
                                                --> LineReference
                                                --> PhaseSlope / DopplerAnalyzer
```

## Tests

1. **Algebra, in simulation.** A transmitter and a base on independent
   1e-11-class clocks, with a base antenna drift; station A on
   a crystal (1 ppm offset, 1e-9 random walk per second, a temperature
   ramp); station B with two independent crystals for the Pluto and the
   upconverter; independent chain drifts with delay-like, flat and curved
   parts; a transmit chain drift; path delays; noise. Check that the
   corrected WWV phase at every band, differenced against the base's, is
   free of both clocks, the transmit chain and the base antenna's linear
   part, to the predicted curvature residual and noise; and that a
   single-beacon correction at B leaves the upconverter's wander.
2. **Code tracker.** Acquisition and tracking at 40 to 75 dB-Hz with
   +-20 Hz and wide frequency searches; wipe-off phase equal to the input
   carrier phase to the noise limit; sky-wave copies 0.67 ms and 2 ms late at -50 to
   -20 dB with its own Doppler, suppressed in the tracked phase; the delay
   profile reports it; the two sequences do not cross-lock.
3. **Identification, gaps and slips.** Phase continuity across 10 s of CW on
   one beacon while the other carries code; forced slips detected before
   they reach the fit.
4. **Streaming.** Chunked input equals one-shot, as for every other stage.
5. **Bench.** Transmitter into a splitter and attenuators feeding the base,
   station A's board and the Ham It Up and Pluto, each with WWV-frequency
   tones from the base oscillator added at the input. After both steps those tones must read constant phase while
   the boards' oscillators are pulled and the preamps heated.
6. **Field.** NanoVNA measurement of the wire and network; beacon level at
   the base;
   received level and delay profile at each station over a day; the two
   offsite stations against each other (their corrected WWV phases must
   agree to the noise); and a borrowed GPSDO at one offsite station for a
   day if available.

## Simulation results (test 1)

`wwvdsp/sim/link.py`, run by `scripts/simulate_link.py`, simulates the link
at the phasor level for a day: two MV89A-class clocks (transmitter, base),
station A on a crystal, station B on independent Pluto and Ham It Up
crystals (2 and 10 ppm), chain and antenna drifts with a day of temperature
and a 3 h rain shower, tone steering from the beacons, and noise at the
plan's C/N0. Samples, the code tracker, echoes and slips are not modelled.
Findings, 24 h, seed 0:

- **The clocks are removed block by block.** The 5 s frequency error of the
  corrected WWV phase is the thermal limit, 0.385 mHz at 39 dB-Hz, at every
  band at both stations, and the whole-day bias is below 0.03 $\mu$Hz. Tone
  steering from the beacon line holds every tone, including B's
  kilohertz-offset tones, with no unwrapping failures.
- **One beacon fails at B, as predicted.** Scaling a single beacon by
  $f/f_R$ leaves the Ham It Up's wander: errors of hundreds of hertz at every
  band but $f_R$. At A a single beacon still removes the crystal.
- **Skipping the base subtraction** leaves the transmitter chain and puts
  the station on the transmitter's clock instead of the base's.
- **The slow residual comes from propagation, not the chains.** Outside the
  rain only noise is left. Chain and base-antenna curvature contribute under
  0.5 mrad. During the rain the 300 s-mean error reaches 5 to 13 mrad, all
  of it from two assumed terms: the azimuth-dependent part of the
  transmitter's wet detuning (5 mrad rms per beacon) and the soil change in
  path delay (0.05 ns rms per path). The line's extrapolation weights
  amplify both toward 5 and 25 MHz. Both values are guesses; field test 6
  should measure them, from the A minus B difference of the corrected
  beacons during rain.

## Files

| File | Change |
|---|---|
| `wwvdsp/dsp/code.py` | new: `ReferenceCode`, `CodeIntegrator` |
| `wwvdsp/dsp/phasors.py` | `center_hz`, `epoch`, `join_columns` |
| `wwvdsp/dsp/reference.py` | new: `SubtractReference`, `LineReference`, `ClockSteer` |
| `wwvdsp/tx/beacon.py` | new: baseband generator for two beacons, staggered ID keying |
| `wwvdsp/adc/sdr_transceiver.py` | new: client for the transmit path |
| `wwvdsp/adc/pluto.py` | new: client for the PlutoSky R2 DDC channels |
| `wwvdsp/sim/link.py`, `scripts/simulate_link.py` | the three-station simulation of test 1 (done) |
| `tests/test_link_simulation.py` | checks of the simulation's claims (done) |
| `tests/test_code.py`, `tests/test_reference.py` | new |

## Order of work

1. The simulation (test 1): done, see "Simulation results".
2. `Phasors` fields, `join_columns`, `SubtractReference`, `LineReference`,
   tested on the simulation.
3. `ReferenceCode` and `CodeIntegrator` with the sky-wave and cross-lock
   tests.
4. Transmit software, filters and network; NanoVNA tuning; bench test.
5. Beacon level at the base, then the power decision.
6. Field measurements.

## Open questions

- TRX-Duo and PlutoSky R2 oscillator specifications, and the Ham It Up's
  oscillator tolerance (sets B's acquisition range).
- Whether the PlutoSky R2's AD9363 is unlocked, or 25 MHz is dropped at B.
- Whether the Pluto DDC can deliver seven narrow channels from one capture.
- The transmitter's hardware, and its distance and bearing from the base.
- The bearings from each offsite station to the base and to WWV, which set
  the loop orientation.
- Exact beacon frequencies.
- Data link from the base for step 2 (internet is enough offline).
