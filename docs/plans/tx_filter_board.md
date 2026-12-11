# Transmit filter board

Everything between the XOR gates and the antenna on one board: series
resistors, transformers, the two low-pass filters of [tx_lpf.md](tx_lpf.md),
a resistive combiner and the antenna network. Calculated, not yet built or
measured (2026-12-06).

![schematic](tx_filter_board.svg)

Drawn by `tx_filter_board_draw.py` (also writes `tx_filter_board.pdf`).

```mermaid
flowchart LR
    X1["XOR 1Y, 2Y<br/>10.125 MHz"] -- "twisted pair<br/>under 5 cm" --> R12["R1, R2<br/>2 x 82 ohm"] --> T1["T1<br/>2:1"] --> F1["30 m low-pass<br/>L1..L4, C1..C3"] --> R5["R5<br/>18 ohm"]
    X2["XOR 3Y, 4Y<br/>21.125 MHz"] -- "twisted pair<br/>under 5 cm" --> R34["R3, R4<br/>2 x 82 ohm"] --> T2["T2<br/>2:1"] --> F2["15 m low-pass<br/>L5..L8, C4..C6"] --> R6["R6<br/>18 ohm"]
    R5 --> S(("star"))
    R6 --> S
    S --> R7["R7<br/>18 ohm"] --> JP["JP1<br/>test link, 50 ohm"] --> N["L9 parallel C7"] --> A["J3: 4.2 m wire"]
    G["J4: board ground"] --- RAD["3 or 4 radials"]
```

## Parts

| Part | Value | Notes |
|---|---|---|
| R1, R2, R3, R4 | 82 $\Omega$ | one in each leg of each pair |
| T1, T2 | 2:1 turns, FT37-43 | 6 trifilar turns, see below |
| L1, L4 | 0.87 $\mu$H | 17 turns on T37-6 |
| L2, L3 | 1.88 $\mu$H | 25 turns on T37-6 |
| C1, C2, C3 | 330 pF | C0G |
| L5, L8 | 0.43 $\mu$H | 12 turns on T37-6 |
| L6, L7 | 0.87 $\mu$H | 17 turns on T37-6 |
| C4, C5, C6 | 150 pF | C0G |
| R5, R6, R7 | 18 $\Omega$ | star combiner |
| JP1 | link | the only 50 $\Omega$ point: open it to measure either way |
| L9 | 2.3 $\mu$H | 24 turns on T50-6 |
| C7 | air variable, set near 70 pF | must cover 40 to 110 pF; add a fixed C0G in parallel if yours is smaller |
| J3, J4 | terminals | the wire and the radials, straight onto the board |

The filters are those of [tx_lpf.md](tx_lpf.md) with new part numbers (L1 to
L4 and C1 to C3 here are L1, L3, L5, L7 and C2, C4, C6 there).

## Why each stage is the way it is

### Series resistors, on this board

- **No termination is needed at the gates.** A 5 cm pair is about 0.25 ns
  long, far shorter than the edges, so a resistor at this end of the pair
  acts as if it were at the gate.
- **They set the source impedance the filter expects.** Two gates in series
  are about 25 $\Omega$; with $2 \times 82\ \Omega$ the source is about
  190 $\Omega$ across the pair, and 47 $\Omega$ after the 2:1 transformer.
- **They keep the gate current low.** The fundamental of the $\pm 3.3$ V
  square wave across the pair has a peak of

$$\frac{4}{\pi} \times 3.3\ \text{V} = 4.2\ \text{V}$$

  and drives $190 + 200 = 390\ \Omega$: 10.8 mA peak, well under the
  gates' 24 mA.

### Transformers T1, T2

- **2:1 turns ratio (4:1 in impedance).** The filter's 50 $\Omega$ appears
  as 200 $\Omega$ across the pair.
- **Winding:** twist three enamelled wires together, wind 6 turns through an
  FT37-43. Join the end of one wire to the start of a second: those two in
  series are the primary (12 turns, to R1/R2 or R3/R4). The third wire is the
  secondary (6 turns): one end to board ground, the other to the filter.
- **The primary floats.** No ground wire between the transmit board and this
  board. The RF current then stays inside each pair, and the antenna's ground
  is not tied to the synthesizer's ground.

### Combining: resistors, not stacked transformers

The transformers take each pair to a single-ended signal; that part of the
idea is used. Stacking the two secondaries in series is not, for two reasons:

- **The filters must come before the combining.** The 30 m beacon's 2nd
  harmonic (20.25 MHz) passes any filter that passes 21.125 MHz. Stacking
  after the filters would need two more transformers.
- **A series stack has no isolation.** Each beacon's current would flow
  through the other beacon's filter and gates.

Three 18 $\Omega$ resistors in a star do the job with nothing to wind. The
cost is 4 to 6 dB, which is power the plan pads away anyway. The star also
keeps each filter terminated when the antenna is badly matched: with the
antenna terminal shorted or open, the 2nd harmonic is still more than 50 dB
down.

### Antenna network, and where the coax may go

L9 in parallel with C7, in series with the wire. Below its resonance (about
13 MHz) it is inductive and cancels the short wire's capacitance at
10.125 MHz; above it, it is capacitive and cancels the wire's inductance at
21.125 MHz.

**The wire must connect straight to J3 and the radials to J4.** This is the
one change to the plan of running RG316 from the board to the antenna. The
feedpoint is far from 50 $\Omega$ before the network, and coax there becomes
part of the network. Estimate for a 4 m wire:

| RG316 between network and wire | At 10.125 MHz | At 21.125 MHz |
|---|---|---|
| none | $22 - j459\ \Omega$ | $70 + j106\ \Omega$ |
| 15 cm | $11 - j321\ \Omega$ | $108 + j120\ \Omega$ |
| 30 cm | $7 - j247\ \Omega$ | $171 + j117\ \Omega$ |
| 60 cm | $3 - j167\ \Omega$ | $240 - j60\ \Omega$ |

The coax's capacitance divides the resistive part down at 10 MHz, and at
60 cm the 15 m reactance changes sign, so this network can no longer tune it.

**If coax is needed, put it at JP1.** That is the 50 $\Omega$ point: any
length of RG316 can go there, with L9 and C7 on a small piece at the
feedpoint.

## Expected performance

Ladder model with inductor $Q = 150$; antenna from a simple model of a
4.2 m vertical wire with 15 $\Omega$ of ground loss.

| | 30 m | 15 m |
|---|---|---|
| Available from the gates | 11.7 mW | 11.7 mW |
| Into 50 $\Omega$ at JP1 | 3.3 mW | 4.7 mW |
| Into the antenna, tuned | about 2.7 mW | about 4.7 mW |
| 2nd harmonic, filter and star | 48 dB | 45 dB |
| 3rd harmonic, filter and star | 80 dB | 73 dB |
| SWR at JP1, tuned | about 2 | about 2 |

- About half of the 30 m power that reaches the star ends in the 15 m
  branch's resistors, because the 15 m low-pass passes 10 MHz. It is a few
  milliwatts and does no harm.
- For more power, 33 $\Omega$ for R1 to R4 gives about 2.5 dB more at
  14 mA peak gate current; the filters then see 24 $\Omega$ instead of 47
  and lose about 0.7 dB of it.
- For less power, put a pad at JP1.

## Tuning

The antenna values are estimates: the real feedpoint depends on the ground,
the radials and what is nearby.

1. **Filters first.** Open JP1, put 50 $\Omega$ on the board side, and check
   each branch as in [tx_lpf.md](tx_lpf.md).
2. **Antenna.** NanoVNA at JP1 looking toward the antenna, wire and radials
   in place.
3. **C7 for the lowest SWR at 10.125 MHz.** This setting is sharp: about
   5 pF either way doubles the SWR.
4. **Look at 21.125 MHz.** It is broad and should already be near SWR 2 to 3.
   If it is poor, change the wire length by 10 to 20 cm (longer raises the
   15 m impedance) and repeat step 3.
5. If C7 runs out of range, spread or squeeze L9's turns, or change it by a
   turn or two.

Model values for other wire lengths, wire straight onto J3:

| Wire | L9 | C7 | SWR 30 m | SWR 15 m |
|---|---|---|---|---|
| 3.8 m | 1.1 $\mu$H | 180 pF | 1.7 | 1.3 |
| 4.0 m | 1.8 $\mu$H | 100 pF | 2.0 | 1.6 |
| 4.2 m | 2.2 $\mu$H | 70 pF | 2.1 | 2.0 |
| 4.5 m | 2.5 $\mu$H | 50 pF | 2.1 | 2.9 |
| 5.0 m | 2.6 $\mu$H | 37 pF | 2.0 | 5.9 |

None of these is near a half wave: 4.2 m is $0.14\lambda$ on 30 m and
$0.30\lambda$ on 15 m.

## Not verified

- Nothing here is built. The filter values are calculated; the antenna
  values come from a simple model and can be off by 25 % or more.
- The gates' output resistance (25 $\Omega$ for the pair) is a typical
  figure, not measured.
- Leakage inductance of T1 and T2 adds to L1 and L5. It should be a few
  percent with a twisted trifilar winding; the filter sweep in step 1 shows
  it.
