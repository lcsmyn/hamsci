# Plan: two-beacon reference link between the base and the offsite stations

Status: plan, in progress. Written 2026-11-29. Revised for two beacons
(30 m and 17 m), a short vertical transmit wire, upright receive loops, a
third station built from a Ham It Up upconverter and a PlutoSky R2, and
(2026-12-01) a transmitter separate from the base, monitored over the air.
Revised 2026-12-02 for the transmitter that can be built (a two-output
synthesizer, XOR gates and a Pico 2): plain carriers with a short BPSK burst
in the last second of each minute, and timing of every sample against the
reference clock.

## Deferred decisions (open, decide before the transmitter firmware)

> **1. Identification format.** The identification is BPSK through the same
> XOR as the burst. Still to choose: bit rate (under about 136 bit/s for
> the 2.8 kHz limit), encoding (ASCII, Varicode, Morse as phase reversals,
> ...), and its time within the 10 minutes. Constraint: no run of
> inversion longer than about 0.25 s, since a block inverted throughout is
> indistinguishable from a half-cycle slip (issue 5). Until this is fixed,
> receivers reject the blocks the identification touches (20 s of WWV per
> 10 minutes); once it is fixed and known, they can locate it and wipe it
> off at no cost.
>
> **2. Identification inside the burst second?** Instead of a separate
> identification, every 10th minute's burst could carry the callsign (about
> 50 bits at 128 bit/s fit in the second). All disruption would then stay
> in the last second of each minute. The content is known, so that burst
> still times the station, with a somewhat poorer correlation peak than the
> m-sequence. Check against Part 97.119 as well (issue 7).
>
> **3. The channel filter in the burst replica.** `BurstTimer` does not
> model the receiver's DDC filter; a version that did (a `response` and a
> `filter_delay_s`), with its tests, is kept in
> `docs/plans/deferred/burst_filter_response.py` and
> `docs/plans/deferred/test_burst_filter_response.py`. Without it, burst
> times carry the filter's delay. For a linear-phase DDC (CIC, half-band,
> symmetric FIR) that delay is constant wherever the carrier sits, cancels
> between identical boards (base and A), and is known from the filter
> settings for B's Pluto. A non-linear-phase (IIR) DDC gives a bias that
> moves with the carrier's position in the channel: computed for order-6
> IIR filters at 20 kHz in a 48 kSPS channel, 0.1 / 6 to 8 / 36 to 49 /
> 385 to 657 ns as the carrier moves 50 / 500 / 1250 / 5000 Hz from the
> centre. This never costs phase jitter: a slow bias matters only past
> about 30 ns, when it can choose the wrong 125 ns integer, a constant
> timestamp offset. To find out: whether the TRX-Duo's DDC is
> linear-phase. Until then, keep each beacon near its channel's centre.

## The architecture

- **Transmitter.** A separate station on its own MV89A. It sends two
  carriers, one on 30 m (10.125 MHz) and one on 17 m (18.125 MHz), 30 mW
  each, from one 5 m vertical wire. For 59 s of each minute they are plain,
  unmodulated carriers. In the last second both carry a short BPSK code
  burst, for timing. Nothing at the transmitter is measured locally.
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

```mermaid
flowchart LR
    subgraph TX["Transmitter"]
        MVT["MV89A"] --> SYN["synthesizer<br/>10.125 + 18.125 MHz"]
        GPS["GPSDO"] --> PICO["Pico 2<br/>burst + ID"]
        SYN --> ANT["5 m vertical"]
        PICO --> ANT
    end
    WWV(("WWV<br/>5 to 25 MHz"))
    subgraph BASE["Base"]
        MV0["MV89A + pilots"] --> RX0["TRX-Duo"]
    end
    subgraph SA["Station A"]
        XA["crystal"] --> RXA["TRX-Duo"]
    end
    subgraph SB["Station B"]
        HIU["Ham It Up<br/>125 MHz LO"] --> PLUTO["PlutoSky R2"]
    end
    ANT -- "ground wave" --> RX0
    ANT -- "ground wave, ~1 km" --> RXA
    ANT -- "ground wave, ~1 km" --> HIU
    WWV -. "sky wave" .-> RX0
    WWV -.-> RXA
    WWV -.-> HIU
    RX0 -- "beacon phasors, bursts<br/>(network or files)" --> RXA
    RX0 -- "beacon phasors, bursts" --> PLUTO
```

Each offsite station corrects WWV in two steps:

1. Subtract, per beacon, the phase the base received, so that everything the
   transmitter did (clock, synthesizer, amplifiers, network, wire, radials) cancels.
2. Through the two differences, fit a straight line of phase against
   frequency, block by block, and subtract the line evaluated at each WWV
   frequency.

```mermaid
flowchart LR
    K["station k:<br/>beacon phases"] --> S1["step 1:<br/>subtract base,<br/>per beacon"]
    B0["base:<br/>beacon phases"] --> S1
    S1 -- "transmitter gone" --> S2["step 2:<br/>line through<br/>two beacons"]
    S2 -- "intercept, slope" --> SUB["subtract line<br/>at each WWV f"]
    W["station k:<br/>WWV phases"] --> SUB
    SUB --> OUT["WWV on the base's<br/>clock and antenna"]
    S2 -- "slope = time error" --> TM["timing"]
```

The same line also times the station. Its slope is the station's time error
against the base's MV89A, to picoseconds per block, ambiguous by
$1/(8\text{ MHz}) = 125$ ns. The once-a-minute bursts fix that ambiguity, so
every IQ sample gets a time on the reference clock (see "Timing").

## What the two steps remove, exactly

Every phase is written at its own RF frequency, after the known DDS tunings
are taken out. Symbols:

| Symbol | Meaning |
|---|---|
| $x_T$, $x_0$ | time errors of the transmitter's and the base's MV89A |
| $d_{tx}(f)$ | transmitter chain phase: synthesizer, filters, amplifiers, network, wire, radials |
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

```mermaid
flowchart LR
    W["5 m wire"] --- LC["1.2 uH parallel 130 pF<br/>(series, resonant 12.6 MHz)"]
    LC --- CC["coax centre"]
    CS["coax shield"] --- R["3 or 4 radials"]
    CC -.- CH["choke at feedpoint"]
    CS -.- CH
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
	- Elaboration: oscillator inaccuracy in offsite station crystals will shift F_DDC, up to 10 Hz. So we search for WWV initially and then adjust integration frequency in software.
	- To reiterate: tone steering done by looking at beacons, whose frequencies should not Doppler shift because they don't bounce off of ionosphere. We are really doing "tone steering" not because the actual frequency of WWV is changing, but because the clock is inaccurate. However, this means that the frequency we coherently integrate at is incorrect, because DDC goes down by the wrong frequency.
	- So we steer the coherent integration tone to cancel out this change in post-DDC frequency.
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

The echo arrives $2h/c$ after the ground wave: about 0.67 ms from sporadic E
near 100 km, about 2 ms from F2 near 300 km. The beacons are plain carriers
for 59 s of the minute, so nothing separates the echo from the ground wave:
the only protection is the vertical's zenith null. An echo of relative
amplitude $r$ adds a phase ripple of up to $r$ radians, beating at the
echo's own Doppler, and the block average reduces it when that Doppler is
above about 1 Hz.

| Echo                    | ground over sky | $r$         | phase ripple, each beacon |
| ----------------------- | --------------- | ----------- | ------------------------- |
| F2 daytime, 10.1 MHz    | 67 dB           | $4.5\times10^{-4}$ | up to 0.45 mrad    |
| sporadic E, either band | 51 dB           | $2.8\times10^{-3}$ | up to 2.8 mrad     |

At 18.1 MHz an F2 echo needs foF2 above 18 MHz and is rare. Sporadic E is
the case that matters: mapped onto WWV with the line's weights (up to 2.1)
it is comparable to WWV's own noise per block, while sporadic E lasts, in
summer daytime. Accepted. The null depends on keeping the wire vertical and
the current on the radials, not the coax. A deeper null helps directly.

**Echo flag.** An echo shows as a ripple in the beacon amplitude at the
echo's Doppler, with the same relative size as the phase ripple, and in
the base-subtracted difference between stations. Blocks can be flagged on
that, rather than corrected.

**Echo and the burst timing.** At 128 chips/s the sporadic-E echo arrives
0.09 chip after the ground wave, inside the correlation peak. It shifts the
timed peak by about $r\cos\theta/(4B)$, where $\theta$ is the echo's phase
against the ground wave and $\pm B$ the channel bandwidth. In a quick
simulation at $r = 2.8\times10^{-3}$ this was 180 ns at $\pm 4$ kHz and
35 ns at $\pm 20$ kHz, for an echo in phase. A moving layer turns $\theta$
from burst to burst, so this averages out as extra noise, but a slow echo
is a bias of that size for minutes. At $\pm 4$ kHz it exceeds the 62.5 ns
that the ambiguity resolution can tolerate. So the beacon channels should
be $\pm 20$ kHz wide, and ambiguity resolution should skip flagged minutes.

Notes on correlation, for the superseded 2 kchip/s design (the plain carrier
needs no wipe-off):
- You're receiving +1 and -1 chips from BPSK. But there are actually 2 BPSK signals, and one of them is the echo from skywave. You know what the actual code is, so you shift it and multiply with the received code. Then sum it up. When at the direct wave, there's a peak. At the echo, another, smaller peak.
- You find the time delay for the big peak and multiply the signal by the code, i.e. the envelope. Then ref signal turns into a constant carrier, and you can measure the phase shift on that.

### 4. Beacon level at the base, and transmit spurs

- **Level at the base.** The base must receive the beacons, so its loop
  must not have the transmitter in its null. If the transmitter is close,
  the beacons are strong: about -20 dBm at 100 m and 30 mW per beacon. The
  target is below -40 dBm at the receiver (10.1 MHz is 100 kHz from WWV
  10 MHz, and the pilots must stay clean). Distance and lower power set it;
  at 1 km the level is the same as offsite, about -61 dBm.
- **Harmonics.** The synthesizer outputs and the XOR gates are square
  waves. The third harmonics, 30.375 and 54.375 MHz, are only 9.5 dB down.
  The second harmonic depends on the duty cycle. 2 × 10.125 = 20.25 MHz
  is inside the passband of any low-pass that passes 18.125 MHz, and
  250 kHz from the WWV 20 MHz candidate. Filter each beacon separately (one
  low-pass after each XOR gate) and combine after the filters, or use a
  diplexer.
- **Burst sidebands.** Rectangular chips fall off as $1/f^2$: at 128
  chips/s the burst's spectrum 125 kHz away, at WWV 10 MHz, is about
  $-91$ dBc/Hz, for 1 s per minute. Offsite that is far below the band
  noise. At the base, at $-40$ dBm, it is about $-131$ dBm/Hz, close to the
  band noise. It is in band, so no filter helps; distance does.
- **Intermodulation.** A shared driver makes 2f_1 - f_2 = 2.1 MHz and
  2f_2 - f_1 = 26.1 MHz, both outside amateur bands. Either keep the driver
  linear enough to meet the spurious limit (Part 97.307), or amplify the two
  beacons separately and combine at the antenna side.

### 5. Cycle continuity

The carriers run continuously, and nothing at the transmitter breaks their
phase:

- **The burst** turns the carrier into code for 0.99 s on both beacons at
  once. Its mean over the burst is $\mp 1/127$, so the carrier is
  effectively gone. Offsite, the samples inside the burst window are set to
  zero before the carrier integration: the block is then a carrier with a
  gap in it, whose phase is still valid. The window is known to
  microseconds after the first burst is found. Before that, the blocks
  that overlap it are invalid.
- **Identification** is BPSK through the same XOR, so it is handled like a
  burst. Not located, the blocks it touches are invalid: about 10 per
  beacon every 10 minutes, so with the two beacons staggered, 20 s of WWV
  in every 10 minutes (3 %). Its content and time are fixed, so once the
  bursts have timed the station it can be located to microseconds and
  wiped off (its known signs multiplied out), which costs nothing. The
  encoding must not hold the carrier inverted for more than about a
  quarter of a block (0.25 s): a block inverted throughout looks like a
  plain carrier turned by $\pi$, which the tracker cannot tell from a
  half-cycle slip.

The XOR rests at "no inversion" outside the burst and the identification,
so the carrier afterwards has the phase it would have had.

Slips can still come from the receive side, when a beacon is faded or
blocked, or the tracker loses lock. A slip is a $2\pi$ step in one beacon.
It moves the line's slope by exactly 125 ns, which the next bursts see. The
extrapolation weights make a slip a 10 rad step on WWV, so detection must
come before the fit. The step against the other beacon's prediction catches
it within a block; the burst confirms it within a few minutes.
- More notes on this: received phase = alpha + 2 pi f beta where beta is the time delay (same as theta, tau respectively in earlier chats). We know what the received phases are through coherent integration, so we can fit a line. However, there's an ambiguity of the number of full cycles N in the 2 values of phi, so there's an ambiguity of 125 ns = 1/(18 MHz - 10 MHz) in beta.
- However, it's possible to figure out this beta by using correlation to figure out the time at which the burst appears. You know at what time the burst *hits* the station, so by comparing those times you are able to figure out N.

### 6. What is left after both steps

- **Base clock and base antenna.** Common to all stations; cancel in every
  inter-station difference, the antenna up to its curvature in $f$.
  Absolute Doppler needs the base's MV89A against GPS: the bursts, timed
  on the GPSDO, give that over a day (see "Whose clock"). The transmitter's MV89A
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
- Identification every 10 minutes per beacon, by BPSK. Part 97.119(b)
  allows identification by a digital code when the station is transmitting
  a data emission, which the burst is; confirm that this holds for a
  station that is mostly a carrier, and which code counts as specified
  (verify the current text). A CW identification would need a gate after
  the synthesizer instead.
- Data emissions below 28 MHz: 2.8 kHz bandwidth limit (verify the current
  text). Rectangular BPSK has a 99 % bandwidth of $20.6$ times the chip
  rate, so the limit allows at most about 136 chips/s. At 128 chips/s it is
  2.63 kHz. The identification's bit rate must stay under the same limit.
  For 59 s of the minute the emission is a bare carrier.
- Publish the sequences, so the emission is not encoded to obscure meaning.
- Frequencies: 30 m is 50 kHz wide and secondary; 17 m is 18.068 to
  18.168 MHz. 10.125 and 18.125 MHz avoid FT8 (10.136, 18.100), FT4
  (10.140, 18.104), WSPR (10.1387, 18.1046) and the NCDXF beacon on
  18.110 MHz. A carrier is a narrow, quiet neighbour, and the burst is 1 s
  per minute.

## Design

### Signal

- **Carriers.** 10.125 and 18.125 MHz, the synthesizer's two preset
  outputs, locked to the transmitter's MV89A. Unmodulated except for the
  burst and the identification. The phase receivers track is the carrier
  itself; no code wipe-off.
- **Burst.** In the last second of every minute, both carriers at once are
  BPSK-modulated by a 127-chip maximal-length sequence at 128 chips/s
  ($10\text{ MHz}/78125$ of the GPSDO, exact), rectangular chips, lasting
  $127/128 = 0.9922$ s. The two beacons use the preferred pair
  $x^7 + x^3 + 1$ (30 m) and $x^7 + x^3 + x^2 + x + 1$ (17 m), so a
  mis-tuned channel cannot time the wrong beacon. Chip $j$ starts
  $j/128$ s after second 59 of each UTC minute, on the GPSDO: at its count
  $5.9\times10^8 + 78125\,j$ from the PPS that starts the minute. The burst
  stays at the same place in the UTC minute indefinitely, and comes back
  there after a reset.
- **Identification.** Every 10 minutes per beacon, BPSK through the same
  XOR, outside the burst second, at a fixed time on the GPSDO and with
  fixed content, so receivers can locate it and wipe it off. Staggered by
  5 minutes between the beacons. No run of inversion longer than about
  0.25 s (issue 5).
- **Schedule.** Continuous.

### Transmitter

```mermaid
flowchart LR
    MV["MV89A 10 MHz"] --> SYN["synthesizer"]
    SYN -- "10.125 MHz" --> X1["XOR"]
    SYN -- "18.125 MHz" --> X2["XOR"]
    GPS["GPSDO<br/>10 MHz + PPS"] --> PICO["Pico 2<br/>(external clock, PIO)"]
    PICO -- "burst + ID, 30 m" --> X1
    PICO -- "burst + ID, 17 m" --> X2
    X1 --> L1["LPF 1"] --> D1["driver"]
    X2 --> L2["LPF 2"] --> D2["driver"]
    D1 --> C["combiner"]
    D2 --> C
    C --> CH["choke"] --> N["L-C network"] --> A["5 m wire + radials"]
```

- **Clocking.** The synthesizer stays on the MV89A; the Pico 2 runs from a
  GPSDO's 10 MHz (the RP2350 takes an external clock on XIN; 10 MHz through
  its PLL gives 150 MHz and USB's 48 MHz; to verify on the board). A PIO
  state machine counts GPSDO cycles from the PPS at the top of the minute
  and emits each chip at its count. No retiming is needed: the base and the
  offsite stations time the same radiated burst, and every burst time is
  used as a difference against the base's, so any error in when the
  transmitter sent it cancels, as the transmitter's carrier phase does in
  step 1.
- **What the GPSDO adds.** The chips are exactly 128 chips/s, the burst
  never drifts through the minute, so the receivers can always predict it
  and the recordings are labelled in UTC, and a Pico reset changes
  nothing. Each station's burst times are now also readings of UTC, at
  about 40 ns per burst plus the GPSDO's own time error (typically tens of
  nanoseconds) and the path delay (see "Whose clock").
- **Two clocks at the transmitter.** The carriers follow the MV89A and the
  bursts follow GPS, so at the transmitter the bursts slide against the
  carrier phase at the MV89A's frequency error against GPS (about
  $10^{-10}$, 9 $\mu$s a day). This does no harm to the ambiguity
  resolution, which differences each burst against the base's reception of
  the same burst. It does mean that timing against the transmitter alone,
  without the base, cannot hold the 125 ns ambiguity: the bursts and the
  carrier-pair slope disagree by the MV89A's drift.
- **Runt pulses.** A chip edge is not aligned with the carrier's edges, so
  the XOR makes one short pulse at each code edge. The low-pass removes it;
  its effect on the timing is a fraction of a carrier cycle, constant.
- **Identification** comes from the Pico through the same XOR as the
  burst; no gate is needed.
- **Filters.** One low-pass per beacon, before the combiner (issue 4).
- No monitoring at the transmitter; the base does it over the air.

### Channel allocation

The `sdr_receiver` design has eight DDC channels on one clock.

| Station | Channels |
|---|---|
| Base | five WWV and two beacons, all on input 1, pilots covering all seven |
| A | five WWV and two beacons, all on input 1 |
| B | the same seven, from the Pluto's on-board DDC |

The beacon channels should be $\pm 20$ kHz wide (48 kSPS or so): the burst's
timing improves with bandwidth, and so does its tolerance of an echo
(issue 3). The WWV channels can stay narrow.

### Offsite processing (sample domain)

Module `wwvdsp/dsp/carrier.py` (done): `CarrierTracker(sample_rate,
carrier_offset_hz, block_seconds, *, center_hz, epoch_s, search_hz)`,
replacing `CodeIntegrator` in the phase path. It keeps the parts of the
code tracker that do not depend on the code, and adds what gating needs:

- **Acquisition** by one Hann-windowed, zero-padded FFT over a block, the
  peak against the median power of the searched band (20 dB), and a
  parabola on the log power for the frequency.
- **Carrier loop.** A phase-locked loop on the block phasor, its steering
  accounted exactly in `info["steer_phase"]`, with frequency aiding.
- **Phase at the block centre, however the block is gated.** Gating moves a
  block's effective time to the centroid of its envelope, and the loop
  leaves a small frequency ramp inside each block: its deliberate pull,
  and its lag behind a drifting crystal. So the loop's own frequency
  estimate is removed inside the block, and then a straight line through
  the sub-block phases, weighted by power, measures what ramp is left. The
  block is derotated by it, and its slope is also the frequency aiding.
  For an ungated block this changes nothing; for a gated one it keeps
  the phase at the centre.
- **Bursts before their windows are known.** The code is real against the
  carrier, so a burst can only reverse sub-blocks, never turn them. A block
  with a sub-block reversed by more than 6 standard deviations of its noise
  is invalid, and the loop coasts. This catches every block a burst
  touches, at 40 and 74 dB-Hz, with no slip.
- **Blanking.** `blank(start, stop)` on the sample counter. The block is
  integrated as a gated carrier, the phasor is the mean over the samples
  kept, and the noise is reported for a full block so that `sigma_phase`
  is right. A block with less than a quarter kept is invalid.
- **Noise** from the quadrature part, in bins away from the carrier, which
  gating does not touch. The median of those bins' powers is divided by
  0.727, measured, not $\ln 2$: for a real signal the bins either side are
  conjugates and the window correlates neighbours, and $\ln 2$ reads 5 %
  high. (The complex estimate in `CoherentIntegrator` reads about 2.5 %
  high for the same reason; not yet corrected.)
- **Coasting** below `min_cn0` and a new search after `max_coast_s`.
- `info`: `carrier_hz`, `coherence`, `reversal`, `kept`.

Module `wwvdsp/dsp/code.py` (done, partly superseded): `mls(taps)` stays,
for the 127-chip bursts. `ReferenceCode` and `CodeIntegrator` were built and
tested for a continuous 2047-chip, 2 kchip/s code with root-raised-cosine
chips, which the transmitter cannot produce (see "Code tracker results").
They are retired once `CarrierTracker` passes the same tests, and removed
with their tests.

Module `wwvdsp/dsp/burst.py` (done): `BurstTimer`, once a minute per beacon.

- **Replica** from the exact spectrum of a burst of rectangular chips, with
  plain carrier either side (the guards are signal too), so any fraction
  of a sample is exact. The channel filter is not modelled (deferred
  decision 3). Data and replica are tapered to zero at the channel's
  Nyquist frequency, and bins that wrapped past it when the channel was
  turned down by the carrier get the replica at their true frequency:
  without these, an unmodelled filter gave errors varying by 5 to 156 ns
  from burst to burst, growing with the carrier's distance from the
  channel centre.
- **First burst** by an FFT correlation over a whole period; **later
  bursts** a few chips around the prediction. Detection: the peak 10 dB
  above the largest correlation more than two chips away, and E/N0 above
  20 dB. Noise alone, and the other beacon's sequence, are rejected.
- **Fine fit** by Newton steps, jointly over delay and a residual carrier
  frequency, with the carrier's phase and amplitude. The frequency must be
  free: with the carrier off the channel's centre the filter is lopsided
  as seen from it, the envelope is complex, and delay couples to frequency
  error by about 24 ns per millihertz at 500 Hz off and 95 ns per
  millihertz at 1750 Hz off. Freeing it costs 0.002 % to 0.02 % of
  precision, because the carrier guards fix the frequency.
- **Reference point.** A receiver clock off by $\epsilon$ stretches the
  burst, and only one point of it is then timed without bias: for the 30 m
  sequence about 31 ms from its centre, so reporting the centre would cost
  31 ns per ppm. The timer computes that point from the replica and
  reports its arrival with its offset after chip 0 (`ref_sample`,
  `ref_offset_s`), which pair is exact at any clock rate.
- **Noise** from the fit's residual, so model error counts as noise: with
  the passband shape unmodelled the reported standard deviation is
  pessimistic above about 75 dB-Hz in an 8 kSPS channel.
- **Output.** `BurstTime` per burst; `next_window()` for
  `CarrierTracker.blank`. In `SteeredReceiver` (optional `bursts`, one
  timer per beacon): each beacon block goes to its timer first, at the
  tracker's carrier frequency; a newly predicted window is blanked in the
  tracker; burst times are collected by `pop_bursts()`. The first burst is
  lost to the beacon blocks it touches, later ones are blanked and those
  blocks stay valid. WWV channels are not blanked (issue 4). The burst's
  carrier phase is not reported yet (it would check for half-cycle slips).

Module `wwvdsp/dsp/timing.py` (new): `TimeModel`; see "Timing".

Module `wwvdsp/dsp/receiver.py` (done): `SteeredReceiver` runs the channels
of one board block by block, beacons first, so that WWV block $i$ is
integrated at the frequency `ClockSteer` predicted from beacon blocks before
$i$. The result does not depend on how the samples are chunked. WWV blocks
before the steering is ready are invalid. `CoherentIntegrator` gained
`steerable`, `steer(deviation_hz)`, `center_hz` and `epoch_s`. It uses only
the trackers' `process` and `center_hz`, so `CarrierTracker` replaces
`CodeIntegrator` there with no change but the type hints. The burst windows
go to the beacon trackers directly. At the base the same windows may be
worth blanking on the WWV channels as well, where the burst's sidebands are
near the band noise (issue 4).

### Correction (phasor domain)

- `Phasors` gains `center_hz` (DDC tuning, so tones from different channels
  have absolute frequencies) and `epoch_s` (time of sample 0).
- Steering phase travels in `info["steer_phase"]`: the phasor holds the
  residual, and full phase is the sum, unwrapped. It must be carried in
  full, never reduced modulo a cycle, because the line's weights are not
  whole numbers.
- `Phasors.join_columns(parts)` puts the WWV and beacon tones of one station
  side by side; they come from one sample clock, and the receiver aligns
  their blocks, so block times agree exactly.
- `SubtractReference` (new, `wwvdsp/dsp/reference.py`): per beacon, forms
  $z_k \bar{z}_0$ after interpolating the base's beacon phasors onto the
  offsite block times. The transmitter's clock and chain are slow, so linear
  interpolation is adequate.
- `LineReference` (new, same module): per block, unwraps the two beacon
  phases continuously, fits the line, applies `w_1, w_2` at each WWV tone,
  propagates the beacons' noise into each tone's `noise_density`, and
  reports the intercept and slope as diagnostics. Slip detection lives here.
- `ClockSteer` (done, same module): the same line in frequency. Each
  beacon's frequency is the slope of its full phase over the last 4 s; a
  beacon in an identification gap keeps its last frequency for up to 30 s.
  It gives the deviation from nominal at each WWV tone, which
  `SteeredReceiver` passes to the WWV integrators between blocks.
- The base publishes its beacon phasors (time, phasor, noise, valid) over
  the network; offline, files are enough.

### Pipeline at an offsite station

```mermaid
flowchart LR
    subgraph SR["SteeredReceiver"]
        DW["DDC: 5 WWV tones"] --> CI["CoherentIntegrator x5"]
        DB["DDC: 2 beacons"] --> CT["CarrierTracker x2"]
        CT --> CS["ClockSteer"]
        CS -- "steering" --> CI
    end
    DB --> BT["BurstTimer x2"]
    BT -- "burst windows" --> CT
    CI --> J["join_columns"]
    CT --> J
    J --> SUBR["SubtractReference"]
    BASE["base beacon phasors"] --> SUBR
    SUBR --> LR["LineReference"]
    LR --> PS["PhaseSlope<br/>(optional check)"]
    PS --> KD["KalmanDoppler<br/>(optional)"]
    KD --> OUT["phasors + Doppler in info"]
    LR -- "slope, intercept" --> TM["TimeModel"]
    BT -- "burst times" --> TM
    BB["base burst times"] --> TM
    TM --> T["time of every sample"]
    RAW["raw IQ + sample counter"] --> REC["recordings"]
    TM --> REC
```

## Timing

### What the line gives

Write $b_k(n)$ for the slope of station $k$'s line after step 1, in
seconds (the phase slope divided by $2\pi$), at sample counter $n$. From
step 1 it is

$$b_k = \beta_k - x_0 - (\tau_k - \tau_0),$$

the station's time error (clock and chain delay) against the base's MV89A,
less the path difference. It is measured every block, but only modulo
$1/(f_2 - f_1) = 125$ ns, since the beacons' phases are known modulo a
cycle. Once unwrapped through time, the ambiguity is a single unknown
integer $N_k$, fixed for as long as neither beacon slips:

$$b_k^{\text{true}}(n) = b_k(n) + N_k \times 125\text{ ns}.$$

The sample with counter $n$ at station $k$ then represents the field at a
time on the base's MV89A of

$$t_0(n) = \frac{n}{f_s} - b_k^{\text{true}}(n) + c_k,$$

where $c_k$ is a constant: the path difference, and the parts of the chain
delays that the beacons do not see as delay (calibration, below). Exact
signs follow the implementation's conventions and are fixed in the tests.

| Quantity | Per 1.024 s block | Source |
|---|---|---|
| $b_k$, thermal | about 6 ps offsite, 8 ps after subtracting the base | 0.14 and 0.25 mrad at 74 and 69 dB-Hz, over $2\pi \times 8$ MHz |
| $b_k$, sporadic-E echo | up to about 80 ps | 2.8 mrad of ripple (issue 3) |
| $N_k$ | resolved once, then kept | bursts, below |
| $c_k$ | about 1 ns | survey and bench calibration |

### Resolving the ambiguity with the bursts

```mermaid
flowchart LR
    BK["burst arrival<br/>at station k"] --> D["difference"]
    B0["burst arrival<br/>at base"] --> D
    D --> R["minus carrier slope b_k<br/>minus calibration"]
    BS["carrier slope b_k<br/>(ps, mod 125 ns)"] --> R
    R --> AV["average over<br/>unflagged minutes"]
    AV --> N["round to N_k x 125 ns"]
    N --> TM["TimeModel"]
    R -- "residual near 125 ns" --> SL["slip flag"]
```

Each burst gives the arrival of chip 0 on station $k$'s counter. The
burst starts at second 59 of the UTC minute on the transmitter's GPSDO,
and the base measures the same burst, so the difference between the station's and the
base's burst times, less the carrier slope $b_k$ at that moment, is
$N_k \times 125$ ns plus a constant and noise. The constant is the
difference between the group delay that the burst sees and the phase-slope
delay that the carriers see: in the chains, and along the ground-wave path,
whose phase velocity changes a little between 10 and 18 MHz. It is
calibrated once, at the bench and against a borrowed GPSDO, and must be
stable to well under 62.5 ns.

Timing per burst, from the Cramér-Rao bound for rectangular chips in a
channel $\pm B$ wide, whose mean square bandwidth is about $B R_c / \pi^2$
($R_c = 128$ chips/s), checked by simulation:

| Channel | 30 m (74 dB-Hz) | 17 m (69 dB-Hz) | Both beacons |
|---|---|---|---|
| $\pm 4$ kHz | 99 ns | 176 ns | 86 ns |
| $\pm 20$ kHz | 44 ns | 79 ns | 38 ns |

The difference against the base adds the base's burst noise, by $\sqrt 2$
if the base's level is the same. To choose $N_k$ with an error below
62.5 ns at four standard deviations, the mean must reach about 15 ns: about
13 minutes of bursts at $\pm 20$ kHz, about an hour at $\pm 4$ kHz, counting
the base's noise. Between bursts the carriers carry the time, so the bursts
can be averaged with no loss. Minutes flagged for an echo are left out
(issue 3).

After that, every burst checks $N_k$. A slip moves $b_k$ by 125 ns, which is
about two standard deviations of a single burst difference at
$\pm 20$ kHz, so a few minutes confirm it. The step against the other
beacon catches it sooner (issue 5).

### Whose clock

- **The base's MV89A**, as above, after step 1. The transmit network's
  drift cancels. This is the timescale for comparing stations.
- **UTC, through the bursts.** The bursts are on GPS time, so each
  station's burst arrivals, less the surveyed path delay and the chain's
  calibration, give its clock against UTC once a minute, to about 40 ns
  plus the GPSDO's time error. The base's MV89A is measured the same way,
  so its long-term frequency against GPS follows from a day of bursts to
  about $10^{-12}$. Between bursts the carriers interpolate.
- **The transmitter's MV89A**: skip step 1, and the slope is the station's
  time error against the transmitter, path included. It also carries the
  transmit network's drift with frequency: the rain detuning in the
  simulation (+0.10 and $-0.06$ rad on the two beacons) tilts the line by
  about 3 ns.
- For interferometry only a common timescale matters. Two MV89As agree to
  about $10^{-10}$ per day, which is irrelevant between stations.

### Aligning raw IQ: delay tracking and fringe rotation

This is what a VLBI correlator does with each station's clock log, except
that the clock here is broadcast. For a channel centred at $f_c$ at station
$k$, a component at RF frequency $f$ carries the extra phase
$\alpha_k + 2\pi f b_k$, and its envelope is delayed by $b_k$. To put the
channel on the common timescale:

1. **Delay tracking.** Resample from the counter grid $n/f_s$ onto a
   uniform grid of $t_0$. A 1 ppm crystal drifts by 1 ms, 48 samples at
   48 kSPS, in 1000 s, so this is a real resampling, by a polyphase or
   Farrow interpolator whose delay changes slowly. Resampling moves a
   baseband component at $f - f_c$ by $2\pi(f - f_c) b_k$.
2. **Fringe rotation.** Multiply by $e^{-j(\alpha_k + 2\pi f_c b_k)}$,
   which removes the rest. At station B, $\alpha_k$ is the Ham It Up's phase,
   which is not a time error but must still come out.

```mermaid
flowchart LR
    IQ["raw IQ, station k<br/>channel at f_c"] --> RS["delay tracking:<br/>resample by b_k(n)"]
    TMK["TimeModel k"] --> RS
    RS --> FR["fringe rotation:<br/>x exp(-j(alpha_k + 2 pi f_c b_k))"]
    TMK --> FR
    FR --> X["cross-correlate"]
    OTHER["other stations,<br/>aligned the same way"] --> X
```

After this, the channels of all stations can be cross-correlated directly,
for WWV's ticks and time code, sferics, or anything else in the band. For
the WWV carriers `LineReference` already does the same in the phasor
domain.

**Within a block.** The line is measured per block, and the crystal wanders
inside it: perhaps 0.1 to 1 ns over a second for a cheap crystal.
Interpolate $b_k$ and $\alpha_k$ between block centres. For finer timing,
run the beacon trackers on shorter blocks: at 74 dB-Hz a 64 ms block still
gives under a milliradian, so the model follows the crystal almost sample
by sample.

**Absolute time.** $c_k$ holds the path difference, about 3.3 $\mu$s per km
(a surveyed position to 30 cm gives 1 ns), and the receive chains' delay
(bench test 5). Relative timing between stations, over time, needs only
that $c_k$ is constant.

### `TimeModel` (new, `wwvdsp/dsp/timing.py`)

- Built per station from `LineReference`'s slope and intercept series and
  `BurstTimer`'s burst times, its own and the base's.
- Holds $b_k(n)$ and $\alpha_k(n)$ unwrapped, $N_k$ with its confidence,
  and $c_k$ from a calibration file.
- `time_of_sample(n)`: $t_0$ for counter values, interpolated within
  blocks.
- `align(iq, first_counter, center_hz, grid)`: delay tracking and fringe
  rotation onto a common grid.
- Flags slips (a burst residual near $\pm 125$ ns) and blocks where the
  line is invalid.

## Recording format

Record raw IQ, and the model next to it, so that alignment can be redone
later with better calibration or a better model, as VLBI keeps its clock
logs.

- **IQ.** Per channel: complex int16, the sample counter of the first
  sample, nominal $f_s$, the DDC's `center_hz`, the station and the
  hardware. At 48 kSPS that is 192 kB/s per channel, or 17 GB per day; the
  seven channels of a station come to 116 GB per day. Narrower WWV channels
  (8 kSPS) bring a station to about 47 GB per day. Keeping raw IQ only for
  chosen periods is an option.
- **Model.** Per station, per block: block-centre counter, $b_k$,
  $\alpha_k$, their standard deviations, validity, the echo flag; per
  burst: counter of chip 0, standard deviation, amplitude; $N_k$ and its
  history. Small: a few megabytes per day.
- **Calibration.** $c_k$ and the burst-versus-carrier constant in a
  versioned file, so that recordings can be re-timed when it changes.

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
2. **Carrier tracker and bursts.** Acquisition and tracking at 40 to
   75 dB-Hz with $\pm 20$ Hz and wide frequency searches; full phase equal
   to the carrier's block average to the noise limit; phase kept through
   identification and bursts, rejected or blanked, with no slip; a sporadic-E
   echo giving the predicted ripple and amplitude flag. Burst timing at the
   bound in the table, at $\pm 4$ and $\pm 20$ kHz, with the channel filter
   in the replica; the echo bias near $r\cos\theta/(4B)$; the first burst
   found anywhere in the minute; the other beacon's sequence not timed.
3. **Timing.** Two simulated stations, A and B, with their clock and
   upconverter models, a base, and the bursts: $N_k$ resolved in the
   predicted number of minutes and never wrong; a forced slip on one
   beacon detected, first against the other beacon, then by the bursts;
   `time_of_sample` equal to the simulation's true time to the predicted
   noise; `align` applied to a wideband signal common to both stations (a
   noise burst or a WWV tick) puts its cross-correlation peak at the
   predicted lag to within a nanosecond.
4. **Streaming.** Chunked input equals one-shot, as for every other stage.
5. **Bench.** Transmitter into a splitter and attenuators feeding the base,
   station A's board and the Ham It Up and Pluto, each with WWV-frequency
   tones from the base oscillator added at the input. After both steps those tones must read constant phase while
   the boards' oscillators are pulled and the preamps heated. With equal
   cables, every board's time model must agree with the others to the
   noise, which measures the receive chains' part of $c_k$.
6. **Field.** NanoVNA measurement of the wire and network; beacon level at
   the base;
   received level, echo flags and burst timing at each station over a day; the two
   offsite stations against each other (their corrected WWV phases must
   agree to the noise); and a borrowed GPSDO at one offsite station for a
   day if available, to calibrate $c_k$ and the burst-versus-carrier
   constant, and to check the time model at that station.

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

## Carrier tracker results (test 2, first half)

`tests/test_carrier.py`, and `tests/test_steering.py` now with carrier
beacons and bursts, at 8 kSPS, on a crystal 1 ppm fast and drifting:

- **Tracking.** Locked from the second block at 40 and 74 dB-Hz. The full
  phase matches the carrier at the block centres to within 20 % of the
  thermal limit, and the C/N0 to within 0.5 dB.
- **Wide search.** A 1.25 kHz offset is found in the first block of a
  $\pm 1.4$ kHz search; noise alone never locks.
- **Bursts, not yet located.** Exactly the blocks a burst touches are
  invalid, wherever it falls in the block, and the phase continues without
  a slip. A burst in the first block also delays acquisition by a block.
- **Bursts, blanked.** Every block with at least a quarter left is valid,
  with phase errors in proportion to the larger `sigma_phase` it reports.
- **Identification, not located.** 10 s of BPSK at 31.25 bit/s with
  content unknown to the receiver: exactly the blocks it touches are
  invalid, and the phase continues with no slip. Wiping it off once
  located is not yet done.
- **A 10 s gap** of no carrier: coasting, then the phase picks up with no
  slip. The two blocks half keyed either side of the gap measure the phase
  by extrapolating from their centroid; under that drift's curvature this
  differs from a full block's average by a few tenths of a milliradian.
- **End to end.** `SteeredReceiver` and `LineReference` at A and B as
  before, with a burst in the run: the beacons' burst block is invalid,
  WWV stays steered through it, the line skips it, and every WWV band is at
  its noise limit elsewhere.

## Burst timer results (test 2, second half)

`tests/test_burst.py`. The channel is simulated at 8 times the sample rate
with the burst band-limited in the time domain (sine integrals), then a
real linear-phase decimating FIR: a path independent of the timer's
frequency-domain replica.

- **No bias but the filter's delay.** Noiseless, on a crystal 1 ppm fast
  and drifting, with the carrier 0 to 2000 Hz off the channel centre
  (1250 Hz from B's upconverter included), at 8 and 48 kSPS: burst times
  equal the truth plus the DDC's delay to within 4 ns, the same for every
  burst to 0.1 ns. The few nanoseconds left grow with the offset and come
  from the simulated channel (they vanish at 48 kSPS or with a longer
  simulated filter).
- **Precision at the bound.** At 45 and 65 dB-Hz, over 60 noise draws: the
  scatter equals the reported standard deviation to within 25 %, no
  measurable bias, and the C/N0 within 0.5 dB. Scaled to 74 dB-Hz in this
  $\pm 3.2$ kHz channel the bound is 90 to 130 ns, as in the plan's table.
- **Streaming.** The first burst found anywhere in a minute; the next one
  predicted, with `next_window` spanning it; chunked input gives the same
  times.
- **No false bursts** from noise or from the other beacon's sequence.

## Code tracker results (superseded design)

These are for the continuous 2047-chip, 2 kchip/s root-raised-cosine code,
which the transmitter cannot produce. The steering, `ClockSteer`,
`SteeredReceiver` and the end-to-end results carry over to the carrier
design; the code-specific ones do not. `tests/test_code.py` and
`tests/test_steering.py`, at 8 kSPS:

- **Tracking.** Locked by the second block at 40 and 75 dB-Hz with the
  carrier about 10 Hz off. The full phase (steering plus residual) matches
  the carrier's block-averaged phase to within 20 % of the thermal limit, and the
  reported C/N0 is within 0.5 dB of the truth. The delay settles to 5 $\mu$s
  at 40 dB-Hz and 0.1 $\mu$s at 75 dB-Hz.
- **Wide search.** A 1.25 kHz offset (the Ham It Up at 10 ppm) is found in
  one code period; the search over $\pm 1.4$ kHz takes about 0.7 s.
- **No cross-lock.** The other beacon's code at 75 dB-Hz, or noise alone,
  never locks. With both codes in one channel at equal power it locks on
  its own.
- **Sky wave.** Measured leak as in issue 3: the sporadic-E ripple is the
  echo times the pulse at 1.34 chips; at the plan's $-51$ dB it is under a
  milliradian. The delay profile shows an F2 echo at its delay and level.
- **Identification gap.** 10 s of plain carrier: invalid blocks, then the
  code and carrier resume without a search and without a cycle slip, on a
  1 ppm crystal with a slow drift.
- **End to end.** `SteeredReceiver` then `LineReference` on simulated
  samples of station A (crystal 1 ppm fast, wobbling) and station B (Pluto
  2 ppm slow, Ham It Up 1.25 kHz off with a 3 rad wandering phase): every
  WWV band comes out at its noise limit, valid from the fourth block.
- **Block averaging.** A block measures the average of $e^{j\varphi}$ over
  the block, which differs from the centre phase by about
  $\ddot\varphi T^2/24$ where the phase curves. This affects WWV and
  beacons alike and is not a tracker error, but tests must compare
  against the block average.

## Files

| File | Change |
|---|---|
| `wwvdsp/dsp/code.py` | `mls` stays; `ReferenceCode`, `CodeIntegrator` retired once `CarrierTracker` passes |
| `wwvdsp/dsp/carrier.py` | new: `CarrierTracker` (done) |
| `wwvdsp/dsp/burst.py` | new: `BurstTimer` (done; filter modelling deferred, saved in `docs/plans/deferred/`) |
| `wwvdsp/dsp/timing.py` | new: `TimeModel` |
| `wwvdsp/dsp/receiver.py` | new: `SteeredReceiver` (done); takes `CarrierTracker` |
| `wwvdsp/dsp/coherent.py` | steering, `center_hz`, `epoch_s` (done) |
| `wwvdsp/dsp/phasors.py` | `center_hz`, `epoch_s`, `join_columns`, steering phase (done) |
| `wwvdsp/dsp/reference.py` | new: `SubtractReference`, `LineReference`, `ClockSteer` (done) |
| `wwvdsp/sim/samples.py` | channel samples with clock error and upconverter phase (done); gains bursts, gating and echoes |
| `firmware/beacon_pico/` | new: Pico 2 PIO program for the burst and identification bits |
| `wwvdsp/adc/pluto.py` | new: client for the PlutoSky R2 DDC channels |
| `wwvdsp/io/recording.py` | new: raw IQ and time model files |
| `wwvdsp/sim/link.py`, `scripts/simulate_link.py` | the three-station simulation of test 1 (done) |
| `tests/test_link_simulation.py` | checks of the simulation's claims (done) |
| `tests/test_reference.py`, `tests/test_steering.py` | (done) |
| `tests/test_code.py` | retired with `CodeIntegrator` |
| `tests/test_carrier.py`, `tests/test_burst.py` | new: test 2 (done) |
| `tests/test_timing.py` | new: test 3 |

## Order of work

1. The simulation (test 1): done, see "Simulation results".
2. `Phasors` fields, `join_columns`, `SubtractReference`, `LineReference`,
   tested on the simulation: done. `ClockSteer` moves to step 3, since it
   needs an integrator whose frequencies can change between blocks.
3. `ReferenceCode`, `CodeIntegrator`, the steerable integrator,
   `ClockSteer` and `SteeredReceiver`: done, see "Code tracker results".
   The code tracker is superseded; the rest carries over.
4. `CarrierTracker`, with gating and blanking, in `SteeredReceiver`: done,
   see "Carrier tracker results". Still to do: retire `CodeIntegrator`.
5. `BurstTimer` and the burst and gating models in `sim/samples.py`: done,
   see "Burst timer results". Wired into `SteeredReceiver` (done). Still to
   do: report the burst's carrier phase, the echo model.
6. `TimeModel`: ambiguity resolution, slip detection, `time_of_sample`,
   `align` (test 3); then the recording format.
7. Transmitter: Pico 2 on the GPSDO clock and PPS, burst and BPSK
   identification, low-pass filters and network; NanoVNA tuning; bench
   test.
8. Beacon level at the base, then the power decision.
9. Field measurements, with a GPSDO for calibration if one can be
   borrowed.

## Open questions

- TRX-Duo and PlutoSky R2 oscillator specifications, and the Ham It Up's
  oscillator tolerance (sets B's acquisition range).
- Whether the PlutoSky R2's AD9363 is unlocked, or 25 MHz is dropped at B.
- Whether the Pluto DDC can deliver seven narrow channels from one capture.
- The transmitter's distance and bearing from the base.
- Whether the synthesizer gives both presets at once on two outputs (the
  design assumes so), and its output waveform and phase noise.
- Whether the RP2350 runs reliably from an external 10 MHz on XIN.
- The GPSDO: its PPS output and level for the Pico, its time error, and
  whether it could also drive the synthesizer (then the MV89A would only
  hold over, and the two-clock note under "Transmitter" goes away).
- The DDC channel widths available on the TRX-Duo and the Pluto: the
  beacon channels want $\pm 20$ kHz.
- The bearings from each offsite station to the base and to WWV, which set
  the loop orientation.
- Data link from the base for step 2 (internet is enough offline).
