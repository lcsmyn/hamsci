#!/usr/bin/env python3
"""Measure the ADC reference voltage from a tone of known amplitude.

Feed a sine of known level into input 1 and run, for example:

    python scripts/test_vref.py --host 192.168.1.100 --freq 1e6 --dbm 0

--source raw (default) uses the adc_test server and reports the reference
voltage. --source iq uses the sdr_receiver server and reports the I/Q output
level per volt, which calibrates that stream; it cannot give the reference
voltage because the receiver's digital gain is not documented.
"""

from __future__ import annotations

import argparse
import sys

import numpy as np

from wwvdsp.adc import AdcScale, AdcTestClient, SdrReceiverClient, dbm_to_vpeak, estimate_vref, vpeak_to_dbm
from wwvdsp.dsp import measure_tone

IQ_OFFSET_HZ = 1000  # tune this far below the tone so it clears DC


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", required=True, help="board address")
    p.add_argument("--port", type=int, default=1001)
    p.add_argument("--freq", type=float, required=True, help="tone frequency in Hz")
    level = p.add_mutually_exclusive_group(required=True)
    level.add_argument("--dbm", type=float, help="tone power in dBm into the input impedance")
    level.add_argument("--vpp", type=float, help="tone peak-to-peak voltage at the connector")
    level.add_argument("--vrms", type=float, help="tone rms voltage at the connector")
    p.add_argument("--source", choices=("raw", "iq"), default="raw")
    p.add_argument("--blocks", type=int, default=8, help="number of captures to average")
    p.add_argument("--input", type=int, choices=(1, 2), default=1, help="ADC input (iq only; raw is input 1)")
    p.add_argument("--nominal-vref", type=float, default=AdcScale.vref)
    p.add_argument("--range-factor", type=float, default=AdcScale.range_factor)
    p.add_argument("--frontend-gain", type=float, default=AdcScale.frontend_gain)
    p.add_argument("--sample-bits", type=int, default=AdcScale.sample_bits)
    p.add_argument("--impedance", type=float, default=AdcScale.impedance)
    p.add_argument("--decimation", type=int, default=4, help="CIC decimation set by adc-test-server")
    return p.parse_args(argv)


def tone_vpeak(args) -> float:
    if args.dbm is not None:
        return float(dbm_to_vpeak(args.dbm, args.impedance))
    if args.vpp is not None:
        return args.vpp / 2
    return args.vrms * np.sqrt(2)


def run_raw(args, vpeak: float, scale: AdcScale) -> int:
    with AdcTestClient(args.host, args.port, decimation=args.decimation) as adc:
        if args.freq >= adc.sample_rate / 2:
            print(f"error: tone must be below {adc.sample_rate / 2e6:.3f} MHz for this capture rate")
            return 1
        gain = float(adc.cic_gain(args.freq))
        results = [
            estimate_vref(adc.read_block(), adc.sample_rate, args.freq, vpeak, scale, gain)
            for _ in range(args.blocks)
        ]

    vrefs = np.array([r.vref for r in results])
    r = results[-1]
    vref = float(vrefs.mean())
    print(f"tone found at        {r.freq_hz / 1e6:.6f} MHz")
    print(f"filter correction    {20 * np.log10(gain):+.3f} dB (CIC, decimation {args.decimation})")
    print(f"amplitude            {r.counts_peak:.1f} counts = {100 * r.fraction_of_full_scale:.2f} % of full scale")
    print(f"largest sample       {r.max_abs_count:.0f} of {scale.full_scale_counts:.0f} counts")
    print(f"reference voltage    {vref:.5f} V  (scatter {vrefs.std():.2e} V over {args.blocks} captures)")
    print(f"nominal              {args.nominal_vref:.5f} V  ({100 * (vref / args.nominal_vref - 1):+.2f} %)")
    print(f"full scale at input  {scale.with_vref(vref).full_scale_vpeak:.5f} V peak = "
          f"{vpeak_to_dbm(scale.with_vref(vref).full_scale_vpeak, args.impedance):+.2f} dBm")
    if r.max_abs_count >= 0.98 * scale.full_scale_counts:
        print("warning: samples reach full scale; lower the input level and repeat")
    if r.fraction_of_full_scale < 0.01:
        print("warning: tone is below 1 % of full scale; check the connection, frequency and level")
    return 0


def run_iq(args, vpeak: float) -> int:
    centre = int(round(args.freq)) - IQ_OFFSET_HZ
    with SdrReceiverClient(args.host, [centre], inputs=args.input, port=args.port) as rx:
        offset = args.freq - rx.tuned_freqs[0]
        n = int(rx.sample_rate)
        amps = np.array([
            measure_tone(rx.read(n)[:, 0], rx.sample_rate, expected_hz=offset).amplitude
            for _ in range(args.blocks)
        ])
    amp = float(amps.mean())
    print(f"tone at              {offset:+.1f} Hz from the channel centre")
    print(f"I/Q amplitude        {amp:.6g} units  (scatter {amps.std():.2e} over {args.blocks} captures)")
    print(f"I/Q scale            {amp / vpeak:.6g} units per volt peak at the input")
    print(f"                     {vpeak / amp:.6g} volts peak per unit")
    return 0


def main(argv=None) -> int:
    args = parse_args(argv)
    vpeak = tone_vpeak(args)
    scale = AdcScale(args.nominal_vref, args.range_factor, args.frontend_gain, args.sample_bits, args.impedance)
    print(f"known tone           {vpeak:.5f} V peak = {vpeak_to_dbm(vpeak, args.impedance):+.2f} dBm, "
          f"{100 * vpeak / scale.full_scale_vpeak:.1f} % of nominal full scale")
    try:
        return run_raw(args, vpeak, scale) if args.source == "raw" else run_iq(args, vpeak)
    except (OSError, ConnectionError) as e:
        print(f"error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
