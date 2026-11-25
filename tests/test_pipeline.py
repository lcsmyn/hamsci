"""Tests for the shared Phasors type and the stage pipeline."""

import numpy as np
import pytest

from wwvdsp.dsp import CoherentIntegrator, Phasors, PilotReference, Pipeline, Stage, run

T = 1.024
PILOT = 10e6 / 2048
OFFSETS = [0.0, PILOT, -PILOT]
FS = 12000.0


def signal(seconds, rng):
    t = np.arange(int(seconds * FS)) / FS
    theta = 0.3 * np.sin(t / 20)  # chain drift, common to all tones
    x = np.exp(1j * (2 * np.pi * 0.01 * t + theta))
    for b in (PILOT, -PILOT):
        x += 3 * np.exp(1j * (2 * np.pi * b * t + theta))
    return x + 0.01 * (rng.standard_normal(t.size) + 1j * rng.standard_normal(t.size))


class Delay:
    """A test stage that holds back its last ``n`` blocks until flushed."""

    def __init__(self, n):
        self.n, self.held = n, None

    def process(self, ph):
        self.held = ph if self.held is None else Phasors.concatenate([self.held, ph])
        k = max(self.held.n_blocks - self.n, 0)
        out, self.held = self.held.blocks(slice(0, k)), self.held.blocks(slice(k, None))
        return out.replace(info={**out.info, "delayed": np.ones(out.n_blocks)})

    def flush(self):
        out, self.held = self.held, None
        return out.replace(info={**out.info, "delayed": np.ones(out.n_blocks)})

    def reset(self):
        self.held = None


def test_stages_meet_the_interface():
    assert isinstance(PilotReference([1, 2]), Stage)
    assert isinstance(Pipeline([]), Stage)
    assert isinstance(Delay(1), Stage)


def test_integrator_output_carries_layout():
    ph = CoherentIntegrator(FS, OFFSETS, block_seconds=T).process(np.zeros(int(3 * T * FS)))
    assert ph.n_blocks == 3 and ph.n_tones == 3
    assert np.array_equal(ph.offsets_hz, OFFSETS) and ph.block_seconds == T
    assert ph.valid.shape == (3, 3) and ph.valid.all() and ph.info == {}


def test_empty_pipeline_passes_through():
    ph = CoherentIntegrator(FS, OFFSETS, block_seconds=T).process(signal(10, np.random.default_rng(0)))
    out = run(Pipeline([]), ph)
    assert np.array_equal(out.phasor, ph.phasor)


def test_stages_can_be_switched_without_changing_what_follows():
    ph = CoherentIntegrator(FS, OFFSETS, block_seconds=T).process(signal(60, np.random.default_rng(1)))
    plain = run(Pipeline([]), ph)
    corrected = run(Pipeline([PilotReference([1, 2], window_s=10)]), ph)
    assert plain.phasor.shape == corrected.phasor.shape
    assert np.array_equal(plain.time_s, corrected.time_s)
    # The drift is common to all tones, so the pilots remove it.
    def wobble(p):
        e = np.unwrap(p.phase[:, 0]) - 2 * np.pi * 0.01 * p.time_s
        return np.std(e - e.mean())
    assert wobble(plain) > 0.05
    assert wobble(corrected) < 0.01


def test_streaming_pipeline_matches_one_shot():
    rng = np.random.default_rng(2)
    x = signal(90, rng)
    integ = CoherentIntegrator(FS, OFFSETS, block_seconds=T)
    whole = run(Pipeline([Delay(3), PilotReference([1, 2], window_s=15), Delay(5)]), integ.process(x))

    integ = CoherentIntegrator(FS, OFFSETS, block_seconds=T)
    pipe = Pipeline([Delay(3), PilotReference([1, 2], window_s=15), Delay(5)])
    parts = []
    for chunk in np.array_split(x, 17):
        parts.append(pipe.process(integ.process(chunk)))
    parts.append(pipe.flush())
    stream = Phasors.concatenate(parts)

    assert stream.n_blocks == whole.n_blocks == int(90 // T)
    assert np.allclose(stream.phasor, whole.phasor, rtol=0, atol=1e-12)
    assert np.array_equal(stream.time_s, whole.time_s)
    assert set(stream.info) == {"delayed", "pilot_correction", "pilot_correction_sigma",
                                "pilot_amplitude", "pilot_delay_s"}


def test_phasors_concatenate_checks_layout():
    a = Phasors.empty(OFFSETS, T, 1 / T)
    with pytest.raises(ValueError):
        Phasors.concatenate([a, Phasors.empty([0.0], T, 1 / T)])
    with pytest.raises(ValueError):
        Phasors.concatenate([])


def test_pipeline_flush_before_data():
    with pytest.raises(RuntimeError):
        Pipeline([]).flush()
