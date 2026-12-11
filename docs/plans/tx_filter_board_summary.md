# Transmit filter board: summary

Short version of [tx_filter_board.md](tx_filter_board.md), which has the
parts list, winding data and tuning steps. The schematic is
`tx_filter_board.pdf` (also `tx_filter_board.svg`).

Everything is calculated, nothing is built or measured, and the antenna
values come from a simple model (2026-12-06).

![schematic](tx_filter_board.svg)

## The board, left to right

```mermaid
flowchart LR
    X["XOR pairs<br/>twisted pair under 5 cm"] --> R["series resistors<br/>R1 to R4"]
    R --> T["transformers<br/>T1, T2"]
    T --> F["low-pass filters<br/>30 m and 15 m"]
    F --> S["star combiner<br/>R5 to R7"]
    S --> JP["JP1<br/>50 ohm test link"]
    JP --> N["antenna network<br/>L9 parallel C7"]
    N --> A["J3: wire<br/>J4: radials"]
```

| Stage | Parts | Values |
|---|---|---|
| Series resistors, one per leg | R1 to R4 | 82 $\Omega$ |
| Transformers | T1, T2 | 2:1 turns, 6 trifilar turns on FT37-43 |
| 30 m low-pass | L1 to L4, C1 to C3 | 17 / 25 / 25 / 17 turns on T37-6; 330 pF $\times$ 3 |
| 15 m low-pass | L5 to L8, C4 to C6 | 12 / 17 / 17 / 12 turns on T37-6; 150 pF $\times$ 3 |
| Star combiner | R5 to R7 | 18 $\Omega$ |
| Test link (the 50 $\Omega$ point) | JP1 | open it to measure either way |
| Antenna network | L9 parallel C7 | 2.3 $\mu$H (24 turns on T50-6); air variable near 70 pF |
| Antenna | J3, J4 | 4.2 m vertical wire; 3 or 4 radials |

Expected output is about 2.7 mW on 30 m and 4.7 mW on 15 m into the antenna,
with the 2nd harmonics 45 dB or more down through the filters.

## Answers to the questions

### Termination at the gates

None is needed. A 5 cm pair is electrically so short that the 82 $\Omega$
resistors on the filter board act as if they were at the gate. They also hold
the gate current to about 11 mA peak.

### Transformers: yes for each pair, no for stacking

One 2:1 transformer per beacon takes the differential pair to single-ended
and keeps the two boards' grounds apart. Stacking the secondaries does not
work here:

- The filters must come before the combining, because the 30 m beacon's 2nd
  harmonic (20.25 MHz) passes any filter that passes 21.125 MHz.
- A series stack gives no isolation between the beacons.
- Three 18 $\Omega$ resistors combine them instead, at a cost of 4 to 6 dB.

### Variable capacitor

It needs to cover about 40 to 110 pF. If yours is smaller, add a fixed C0G
capacitor in parallel. The 10.125 MHz setting is sharp (5 pF either way
doubles the SWR); 21.125 MHz is broad.

### Wire length

4.2 m gives about SWR 2 on both bands in the model. If 15 m is poor after
tuning C7 for 30 m, change the wire by 10 to 20 cm and retune.

## One change to the plan: the RG316

The wire has to connect straight to the board's antenna terminal, not through
RG316. Before the network the feedpoint is far from 50 $\Omega$, so coax
there becomes part of the network. Estimate for a 4 m wire:

| RG316 between network and wire | At 10.125 MHz | At 21.125 MHz |
|---|---|---|
| none | $22 - j459\ \Omega$ | $70 + j106\ \Omega$ |
| 15 cm | $11 - j321\ \Omega$ | $108 + j120\ \Omega$ |
| 30 cm | $7 - j247\ \Omega$ | $171 + j117\ \Omega$ |
| 60 cm | $3 - j167\ \Omega$ | $240 - j60\ \Omega$ |

At 60 cm the 15 m reactance changes sign and this network can no longer tune
it.

If coax is needed to reach the antenna, put it at JP1. Any length works
there, with L9 and C7 on a small separate piece at the feedpoint.

## To check before building

- The XOR outputs are assumed to be 1Y/2Y for 10.125 MHz and 3Y/4Y for
  21.125 MHz.
- The gate pair's output resistance is taken as about 25 $\Omega$, a typical
  figure, not measured.
