# Plan: impulse blanking

Status: plan, not started. Written 2026-11-25.

## Goal

Remove short, strong bursts of interference before coherent integration, so
that they do not raise the noise floor of the phasors. In a residential area
these come from switching power supplies, electric fences, ignition, arcing
power lines and lightning (sferics). Each burst is broadband and short, so it
is easy to find in the samples and cheap to remove; once integrated into a
1 s phasor it is spread over the whole block and can no longer be separated.

Success means: with impulsive noise added, the phasor C/N0 comes back to
within about 1 dB of the impulse-free value whenever the blanked fraction is
small, the phase is not biased, and WWV's own modulation never triggers it.

## Where it sits

```
samples --> ImpulseBlanker --> CoherentIntegrator --> PilotReference --> ...
            (sample stage)     (uses the mask)        (phasor stages)
```

Blanking has to happen on samples, before integration. That needs two new
pieces: a sample-domain data type that carries a mask, and an integrator that
honours the mask.

## What one impulse looks like in our data

The board's decimation chain at 48 kSPS (read from Pavel Demin's
`sdr_receiver` design) is a 6-stage CIC decimating by 1000, then a 461-tap FIR
(x24/25), then a 771-tap FIR (x2/5). The last FIR dominates: its impulse
response is 3.2 ms long, with 99.9 % of its energy in the central 0.5 ms. So a
1 us spike at the antenna arrives as a symmetric burst of about 24 samples,
with tails out to about 150 samples either side. A strong impulse (say 60 dB
above the noise per sample) is still above the noise 30 dB down its tails, so
the blanking interval must grow with the impulse's peak.

## Design

### 1. `Samples` type (`wwvdsp/dsp/samples.py`)

`Samples(x, mask, sample_rate, start)`: complex samples for one or more
channels, a boolean mask of good samples, and the index of the first sample
in the run. It gets the same `blocks`/`concatenate` helpers as `Phasors`, so
`Pipeline` works for sample stages too. `CoherentIntegrator.process` accepts
either a plain array (all samples good) or `Samples`.

### 2. Detection

- **Detection band.** Filter each channel with a short linear-phase FIR that
  passes 6 to about 18 kHz from the centre on both sides and rejects the
  middle +-5.5 kHz. That removes the carrier, its AM audio (ticks, BCD time
  code, tones, voice) and both pilots, so WWV's own modulation cannot trigger
  the detector however strong it is. Impulses are broadband, so they show up
  in the detection band at nearly full strength.
- **Noise reference.** Running median of the detection power over about 1 s,
  divided by ln 2 to give the mean (the same robust estimate the integrator
  uses). A median is not pulled up by the impulses it is meant to find.
- **Threshold.** Flag samples whose detection power exceeds `k2` times the
  noise reference. For complex Gaussian noise the false-alarm probability per
  sample is exp(-k2); the default `k2 = 20` (13 dB) gives about one false
  alarm every 3 hours at 48 kSPS.
- **Several channels.** All `sdr_receiver` channels come from one ADC, so an
  impulse hits every band at the same instant. Optionally sum the normalised
  detection statistics over channels from the same antenna and blank all of
  them together: more sensitive, and the masks agree.

### 3. Blanking interval

Each detection is widened to cover the burst's tails:

- Precompute the envelope of the combined impulse response (board filters
  plus detection filter) from the FIR coefficients.
- For a detection of peak power `P`, extend the mask on both sides until the
  envelope times `P` falls below the noise. The board FIRs are symmetric, so
  the extension is symmetric; the detection filter's delay is compensated.
- Merge intervals closer together than a minimum gap.
- If more than `max_blank_fraction` (default 0.3) of a block is blanked, the
  integrator marks that block invalid instead of using the remainder.

Output: the samples unchanged, plus the mask. Diagnostics: blanked fraction,
number of events, and peak of each event.

### 4. Integration with gaps (`coherent.py`)

Zeroing samples is not enough. A gated tone is no longer orthogonal to the
others: blanking 10 % of a block makes the strong pilots leak into the
carrier through the mask's spectrum, and it also biases amplitudes low.

The fix is to fit all tones jointly by weighted least squares over the good
samples of each block. With weights `w[n] = window[n] * mask[n]` and `G` the
matrix of reference oscillators, `a = (G^H W G)^-1 G^H W x`. With no gaps and
tones on exact nulls (1.024 s blocks) this is identical to today's result.
With gaps it gives unbiased phasors with no cross-leakage, and with 1 s
blocks it also removes the pilot leakage we see today. The cost is a 3 x 3
solve per block.

Knock-on changes:

- **Phase error.** The variance factor now differs per block and per tone, so
  `Phasors.variance_factor` becomes an array (a scalar is still accepted).
  `sigma_phase` stays correct.
- **Noise estimate.** It is computed from the residual `x - G a` over the
  good samples, normalised by the window energy of those samples only.
  Removing the fitted tones first also stops a gated strong tone from
  spreading into the noise bins.
- **Diagnostics.** `info["blank_fraction"]` is added per block.

## Tests

1. **Synthetic impulses.** Gaussian noise plus carrier and pilots, plus
   impulses shaped by the real board response, at random times with a wide
   range of amplitudes. Check the detection rate, the blanked fraction, and
   that C/N0 comes back close to the impulse-free value.
2. **No false alarms from WWV.** A strong (70 dB-Hz) WWV-like signal with
   ticks, the 100 Hz time code, 500/600 Hz tones and voice-band noise must
   give essentially no detections over a long run.
3. **Gapped integration.** With 1 % to 30 % of samples blanked: phasors
   unbiased, no pilot leakage into the carrier, noise density and
   `sigma_phase` still match the measured scatter. Compare with simply
   zeroing the samples to show the difference.
4. **Streaming.** Blanker and integrator give the same result fed in any
   chunk sizes. The blanker must hold back enough samples to cover the filter
   delay and the longest guard.
5. **Real data.** None of our recordings can test this: EA4GPZ's are at
   200 samples/s, where impulses are already smeared together. We need a
   `scripts/record_iq.py` to save `sdr_receiver` output at 48 kSPS, and about
   10 minutes each by day and night at your site. Measure the impulse rate,
   the blanked fraction and the C/N0 with and without blanking.

## Files

| File | Change |
|---|---|
| `wwvdsp/dsp/samples.py` | new: `Samples` type |
| `wwvdsp/dsp/blanker.py` | new: `ImpulseBlanker` sample stage |
| `wwvdsp/adc/filters.py` | new: board FIR coefficients and combined impulse response |
| `wwvdsp/dsp/coherent.py` | accept a mask; joint least-squares fit; residual noise estimate |
| `wwvdsp/dsp/phasors.py` | per-block variance factor |
| `wwvdsp/dsp/stage.py` | let `Pipeline` carry `Samples` as well as `Phasors` |
| `scripts/record_iq.py` | new: record board I/Q to disk |
| `tests/test_blanker.py`, `tests/test_coherent.py` | new and extended tests |

## Order of work

1. Joint least-squares integration with a mask, plus its tests. This is
   useful on its own: it fixes the 1 s-block pilot leakage.
2. `Samples` type and pipeline support.
3. Board impulse response from the FIR coefficients.
4. Detector and blanking intervals, with synthetic tests including the WWV
   false-alarm test.
5. Recording script, then measurements at the site to set the defaults.

## Open questions

- **Pilot level relative to WWV.** This sets how much gated leakage matters,
  and whether the joint fit is essential or merely good practice.
- **Channels per antenna.** Joint detection across bands only helps for
  channels fed from the same antenna.
- **Blanking on the FPGA.** At 125 MSPS, before the decimation filters, an
  impulse lasts nanoseconds to microseconds instead of milliseconds, so far
  less signal is lost per event. It needs custom FPGA work, so it is out of
  scope here, but it is the better answer if impulse rates at your site turn
  out to be high.
- **Clipping instead of blanking.** A soft limiter keeps more signal for
  moderate impulses. It is worth comparing on real data later, not in the
  first version.
