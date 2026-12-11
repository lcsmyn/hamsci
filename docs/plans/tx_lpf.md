# Transmit low-pass filters

One low-pass filter per beacon, between the XOR gates and the combiner, for
the transmit board of [reference_link.md](reference_link.md). Calculated
values, not yet built or measured (2026-12-06).

```mermaid
flowchart LR
    X1["XOR pair<br/>10.125 MHz"] --> P1["pad<br/>3 to 6 dB"] --> F1["30 m low-pass"]
    X2["XOR pair<br/>21.125 MHz"] --> P2["pad<br/>3 to 6 dB"] --> F2["15 m low-pass"]
    F1 --> C["combiner"]
    F2 --> C
    C --> N["antenna network"] --> A["5 m wire + radials"]
```

## Design targets

| Parameter | 30 m filter | 15 m filter |
|---|---|---|
| Carrier $f_0$ | 10.125 MHz | 21.125 MHz |
| Impedance, both sides | 50 $\Omega$ | 50 $\Omega$ |
| Type | 7 elements, series inductor first | same |
| 3 dB point | about 12.2 MHz | about 26.7 MHz |
| Loss at the carrier | under 0.5 dB | under 0.5 dB |
| 2nd harmonic | 20.25 MHz, at least 40 dB | 42.25 MHz, at least 40 dB |
| 3rd harmonic | 30.375 MHz, at least 50 dB | 63.375 MHz, at least 50 dB |
| Power | 30 mW (60 mW when commissioning) | same |

### Where the attenuation targets come from

Every harmonic must end up at least 43 dB below the carrier. The filter has
to supply what the square wave does not already give:

$$A_n \ge 43\ \text{dB} - h_n$$

where $h_n$ is how far harmonic $n$ is below the fundamental at the gates.

- **Odd harmonics** of a square wave have amplitude $1/n$:
  $h_3 = 20\log_{10}3 = 9.5$ dB and $h_5 = 14$ dB. So $A_3 \ge 33.5$ dB and
  $A_5 \ge 29$ dB.
- **The 2nd harmonic** depends on the duty cycle $d$. Relative to the
  fundamental its amplitude is

$$\frac{|\sin 2\pi d|}{2\sin \pi d} = |\cos \pi d|$$

  The Si5351 is specified at 45 to 55 %. At $d = 0.45$ this is 0.156, or
  $h_2 = 16$ dB, so $A_2 \ge 27$ dB in the worst case. At $d = 0.49$ it is
  30 dB down and the filter would need only 13 dB.

Five elements give about 25 dB at the 2nd harmonic, which does not cover the
worst-case duty cycle. Seven elements give 45 dB or more, hence the choice.

## Component values

Both filters have the same layout: inductors in series, capacitors to ground.

```mermaid
flowchart LR
    IN["in, 50 ohm"] --- L1["L1"] --- N1(("a")) --- L3["L3"] --- N2(("b")) --- L5["L5"] --- N3(("c")) --- L7["L7"] --- OUT["out, 50 ohm"]
    N1 --- C2["C2"] --- G1["ground"]
    N2 --- C4["C4"] --- G2["ground"]
    N3 --- C6["C6"] --- G3["ground"]
```

| Part       | 30 m                           | 15 m                           |
| ---------- | ------------------------------ | ------------------------------ |
| L1, L7     | 0.87 $\mu$H: 17 turns on T37-6 | 0.43 $\mu$H: 12 turns on T37-6 |
| L3, L5     | 1.88 $\mu$H: 25 turns on T37-6 | 0.87 $\mu$H: 17 turns on T37-6 |
| C2, C4, C6 | 330 pF each                    | 150 pF each                    |

- **Capacitors:** C0G/NP0, 5 % or better. All three in one filter are the
  same value.
- **Cores:** T37-6 (yellow), $A_L = 3.0$ nH per turn squared, so
  $L = A_L N^2$. At 30 mW the core is far from saturation.
- **Wire:** about 0.3 mm enamelled, so that 25 turns fit in one layer. One
  turn uses about 13 mm; cut 36 cm for 25 turns, 25 cm for 17 turns and
  19 cm for 12 turns, leads included.
- **Counting turns:** every pass of the wire through the hole is one turn.
- **Turn counts are starting values.** Spreading or squeezing the turns
  moves the inductance by about 10 %. Trim against a NanoVNA sweep.

## Calculated performance

Ladder model, 50 $\Omega$ on both sides, inductor $Q = 150$, capacitor
$Q = 1500$.

| | 30 m | 15 m |
|---|---|---|
| Loss at the carrier | 0.2 dB | 0.2 dB |
| Return loss at the carrier | over 40 dB | over 40 dB |
| 2nd harmonic | 48 dB | 46 dB |
| 3rd harmonic | 76 dB | 75 dB |
| 5th harmonic | over 100 dB | over 100 dB |
| 3 dB point | 12.2 MHz | 26.7 MHz |

With every part off by up to 5 % (400 random draws):

| | 30 m | 15 m |
|---|---|---|
| Loss at the carrier, at most | 0.4 dB | 0.35 dB |
| Return loss at the carrier, at least | 14 dB | 16 dB |
| 2nd harmonic, at least | 45 dB | 43 dB |
| 3rd harmonic, at least | 74 dB | 72 dB |

In a real build, anything beyond about 60 dB is set by the layout (coupling
from input to output), not by the parts. Keep input and output apart and the
ground connections of the three capacitors short.

## Build notes

- **Series inductor first, not a capacitor.** The gates put out a square
  wave. A capacitor at the input would short the harmonics, so the gates
  would have to supply large harmonic currents: hard on the gates, and more
  noise on the supply. With the inductor first the filter's input impedance
  at the harmonics is high and almost purely reactive (about $j85\ \Omega$
  at the 2nd, $j150\ \Omega$ at the 3rd).
- **The filter expects 50 $\Omega$ on both sides.** With a lower source
  impedance the loss at the carrier rises and the harmonic rejection gets
  slightly better:

  | Source | Loss at the carrier | 2nd harmonic | 3rd harmonic |
  |---|---|---|---|
  | 50 $\Omega$ | 0.2 dB | 46 to 48 dB | 75 to 76 dB |
  | 25 $\Omega$ | 0.7 dB | 48 to 50 dB | 77 to 79 dB |
  | 12.5 $\Omega$ | 2.2 dB | 51 to 53 dB | 80 to 82 dB |

- **A pad ahead of each filter** fixes the source impedance and fits the
  plan to pad the power down after commissioning. Pi pads for 50 $\Omega$:

  | Attenuation | Shunt, each side | Series |
  |---|---|---|
  | 3 dB | 300 $\Omega$ | 18 $\Omega$ |
  | 6 dB | 150 $\Omega$ | 39 $\Omega$ |

- **One filter per beacon, combined after the filters.** The 30 m beacon's
  2nd harmonic (20.25 MHz) lies inside the passband of the 15 m filter, so
  one shared filter cannot work.

## To check on the bench

1. Sweep each filter alone with a NanoVNA: loss at the carrier under 0.5 dB,
   return loss over 14 dB, and the 2nd and 3rd harmonic frequencies at least
   40 and 50 dB down.
2. With the board driving it, measure the harmonics at the filter output
   against the carrier. All must be at least 43 dB down.

## Open

The source, the combiner and the antenna network are now chosen: see
[tx_filter_board.md](tx_filter_board.md), which has the whole board's
schematic. Still open: the antenna network's values are estimates until the
feedpoint of the wire is measured at 10.125 and 21.125 MHz.
