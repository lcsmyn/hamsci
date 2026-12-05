# The Si5351 carrier error on the transmit board

Record of the investigation of 2026-12-04 and 2026-12-05. Findings 1 to 13
are from before any change to the board; finding 14 is after the first
rework. Everything here was measured with the transmit stage unpowered and
the XOR B inputs low. Observations and interpretation
are kept apart: the tables are observations.

## Where it stands

**Established**

1. In some states both carriers run fast, by anything from $0.01$ ppm to
   $1200$ ppm, with no lock or reference flag set (registers 0 and 1).
2. The error is a real frequency shift inside the Si5351. It is not made on
   the wires to the Pico, and not by the Pico's counting (finding 10).
3. The reference inside the chip carries extra edges in the disturbed
   states. Its copy on CLK1 always counts clean at the pin (findings 2, 4,
   8), but sent through CLK1's own divider it reads high by about $1.35$
   times the carriers' error ($\div 8$, $\div 128$) and low by about the
   same ($\div 2$). That is the pattern of extra edges within a few
   nanoseconds of the real ones (finding 12).
   With no carrier output running there are no extra edges, within about
   one edge in a few seconds (finding 13).
4. The trigger is the output drivers switching fast. With either carrier's
   output divided by 128 after its divider, the high state never came
   (0 of 36 programmings, against 7 of 18 in the control) (finding 10).
5. It depends steeply on drive strength (2 mA is far better than 8 mA) and
   on which frequencies are on the outputs (findings 3, 5).
6. The state is drawn each time the test programs the chip and sends the
   PLL reset command (register 177), and then holds for seconds (findings
   7, 8). The chip does not reset itself.
7. The state can also change with no reset, over tens of minutes (finding 1).

**Not established**

- What couples, and how: supply, ground or pickup; and whether the extra
  edges come from the level or ringing of the signal at XA, or are made in
  the buffer by the disturbance alone. XA has not been looked at with a scope.
- Whether the relative timing of output edges and reference edges decides
  the state (finding 7: neither confirmed nor refuted).
- Why $\times 76 \div 42$ is so much worse than $\times 87 \div 48$.
- Whether anything changes with the transmit stage powered or during a burst.

**After the first rework (2026-12-05, finding 14)**

Three changes at once: the old crystal pad on XB cut off, a shield over the
whole Si5351 breakout (not yet grounded), and the supply wiring rerouted.
The steady error of findings 5, 11 and 12 did not appear in 82 programmings.
A new symptom did: isolated seconds with a large excess count on all three
outputs together, with the status flags SYS_INIT, LOL_A and LOL_B latched.
It is not known which of the three changes did either.

**Next**

The user grounds the shield. Then the same checks again
(`experiments/six_runs.py`, `experiments/ref_copy_divided.py`), a watch of
register 1 for the new events, and the 30 minute run of finding 4 for a
direct comparison.

## The hardware as it is

```mermaid
flowchart LR
    MV["MV89A 10 MHz<br/>control input grounded<br/>(-0.34 ppm)"] --> PECL["PECL clock driver<br/>about 0.7 Vpp (not measured)"]
    PECL -->|"AC coupled"| XA["XA pin<br/>(crystal removed, XB open)"]
    subgraph SI["Si5351A"]
        XA --> XO["oscillator buffer"]
        XO --> PA["PLL A"]
        XO --> PB["PLL B"]
        PA --> MS0["divider MS0"] --> R0["R0"] --> D0["driver CLK0"]
        PB --> MS2["divider MS2"] --> R2["R2"] --> D2["driver CLK2"]
        XO -->|"pass-through"| R1["R1"] --> D1["driver CLK1"]
    end
    D0 --> GP6["Pico GP6<br/>XOR 1A, 2A"]
    D1 --> GP5["Pico GP5 only"]
    D2 --> GP4["Pico GP4<br/>XOR 3A, 4A"]
    D0 -.->|"fast switching puts extra edges<br/>on the reference (path unknown)"| XO
    D2 -.-> XO
```

- The breakout board routes each clock both to an SMA connector (left open)
  and to the pin header that goes to the Pico.
- CLK1 is on GP5 (confirmed by counting it there).
- The reference was $9\,999\,996.59$ Hz against GPS in every run.

## How it is measured

PIO counters gated by the GPS PPS count rising edges on GP6, GP5 and GP4 in
the same seconds; a count is exact to one edge. Errors are given against the
programmed ratio times the measured reference. The PPS quantization error
(up to 10 ns, `gps.py`) is not applied: it is a tenth of a count at 10 MHz.

Twice a gate spanned two seconds or the counts stopped for 3 s (a missed
PPS edge, or a clock missing; the tests cannot tell which).

## Findings

Logs are in `experiments/logs/`, scripts in `experiments/`.

### 1. 73 minutes at 8 mA, old pair (`long_stability_8mA.txt`)

| Minutes | Mean offset, both carriers | Highest second (CLK0 / CLK2) | Jumps | Lock lost |
|---|---|---|---|---|
| 0 to 10 | $-0.262$ ppm | $+53$ / $+97$ Hz | 84 | 0 |
| 10 to 20 | $-0.065$ ppm | $+8$ / $+12$ Hz | 241 | 0 |
| 20 to 30 | $-0.221$ ppm | $+6$ / $+12$ Hz | 122 | 0 |
| 30 to 40 | $-0.333$ ppm | $+5$ / $+11$ Hz | 8 | 0 |
| 40 to 50 | $-0.156$ ppm | $+45$ / $+80$ Hz | 59 | 0 |
| 50 to 73 | $-0.340$ ppm | $+1$ / $+2$ Hz | 0 | 0 |

Programmed once. The disturbance came and went by itself; the clean value
is $-0.34$ ppm.

### 2. The reference copy is clean while the carriers are high (`xa_probe.py`)

With CLK1 set to the oscillator pass-through (register 17 source "XTAL",
register 187 bit 6), the reference counted $9\,999\,997$ Hz, $-1/+0$, in
every second while the carriers ran $7$ to $36$ Hz high. The Pico would miss
pulses of a few nanoseconds.

### 3. Switching CLK1 on at 8 mA disturbs the carriers

Carrier counts less their clean values, six seconds each:

| Carriers | CLK1 | CLK0 | CLK2 |
|---|---|---|---|
| 8 mA | off | $-1$ to $+1$ Hz | $-1$ to $+2$ Hz |
| 8 mA | 10 MHz copy at 2 mA | $-1$ to $0$ | $-1$ to $0$ |
| 8 mA | at 4 mA | $-1$ to $+2$ | $-1$ to $+4$ |
| 8 mA | at 6 mA | $-1$ to $+4$ | $-1$ to $+7$ |
| 8 mA | at 8 mA | $+54$ to $+132$ | $+98$ to $+241$ |
| 8 mA | at 8 mA, inverted | $-1$ to $+3$ | $-1$ to $+6$ |
| 2 mA | off | $-1$ to $+1$ | $0$ to $+1$ |
| 2 mA | at 8 mA | $-1$ to $+101$ | $-1$ to $+183$ |
| 2 mA | at 2 mA | $-1$ to $+1$ | $-1$ to $+1$ |

Switching CLK1 on and off switched the disturbance on and off four times
out of four. CLK1 has no XOR load, so the XOR fan-out is not needed for it.

### 4. 30 minutes at 2 mA, old pair, reference copy on CLK1 (`stability_2mA_xa.txt`)

    python run.py "long_stability.run(hours=0.5, report_s=300, drive_ma=2, xa=True)"

| | Mean | Range | Jumps |
|---|---|---|---|
| Reference copy | $-0.341$ ppm in all six blocks | $-1/+0$ Hz | 0 |
| CLK0 | $-0.327$ ppm | $-1/+4$ Hz | 65 seconds of 1800 |
| CLK2 | $-0.327$ ppm | $-1/+7$ Hz | (counted with CLK0) |

The carriers were $0.014$ ppm above the reference on average (block values
$0.005$ to $0.019$ ppm). About twenty times less than at 8 mA, not zero.
2 mA is the lowest drive setting the chip has.

### 5. The 17 m setting $\times 76 \div 42$ is far worse (`six_runs.py`)

2 mA, CLK1 off, 12 s each, in this order:

| # | PLL A ($\div 80$) | PLL B | CLK0 error | CLK2 error | Mean |
|---|---|---|---|---|---|
| 1 | $\times 81$, bit off | $\times 87 \div 48$, bit off | $-1$ to $+1$ Hz | $-2$ to $+2$ Hz | $0.0$ ppm |
| 2 | $\times 81$, bit off | $\times 76 \div 42$, bit off | $+88$ to $+269$ | $+156$ to $+484$ | $+17.6$ ppm |
| 3 | $\times 81$, bit off | $\times 76 \div 42$, bit on | $+156$ to $+275$ | $+280$ to $+494$ | $+20.1$ ppm |
| 4 | $\times 81$, bit on | $\times 87 \div 48$, bit off | $-1$ to $+2$ | $-2$ to $+2$ | $0.0$ ppm |
| 5 | $\times 81$, bit on | $\times 76 \div 42$, bit on | $+11\,256$ to $+12\,171$ | $+20\,208$ to $+21\,812$ | $+1170$ ppm |
| 6 | as 1 | as 1 | $-1$ to $+1$ | $-2$ to $0$ | $0.0$ ppm |

"Bit" is the PLL integer-mode bit (registers 22 and 23, bit 6). The 10.125 MHz
carrier went wrong although only the other PLL's setting changed.

### 6. The integer bit with an odd multiplier gives the right frequency

Run 4 above: $\times 81$ with FBA_INT set read $-1$ to $+2$ Hz. AN619 allows
the bit only for even values (section 3.2.1); on frequency it works for 81.
Jitter was not measured.

### 7. Phase stepping: the state is drawn at each PLL reset (`phase_step.py`, `phase_meas.py`)

CLK0 10.125 MHz at 2 mA as monitor, the reference copy on CLK2 at 2 mA, and
on CLK1 a 10 MHz made by PLL B ($\times 60 \div 60$) at 8 mA, with its phase
register (166) and inversion stepped and PLL B reset at each step.

| Run | Resets | Over $+100$ Hz | $+2$ to $+50$ Hz | Clean |
|---|---|---|---|---|
| Sweep of the phase register | 64 | 3 ($+2300$, $+1500$, $+200$) | 12 | 49 |
| Same settings repeated | 28 | 1 ($+341$) | 1 ($+32$) | 26 |
| Sweep with the real phase measured | 44 | 0 | 4 | 40 |

- The phase register does not set the phase against the reference. The same
  setting gave $3.0$, $63.4$, $12.9$, $13.2$, $81.7$, $69.8$, $26.3$ ns
  after successive resets.
- The real phase is measured by sampling GP4 and GP5 together at 250 MS/s
  in PIO and taking the fraction of samples in which they differ; it
  repeats to $0.6$ ns.
- What a reset gives then holds: the two counted seconds agree, and so does
  the phase before and after.
- The four mild cases were at $16.1$, $29.9$, $88.3$, $93.3$ ns, with clean
  resets within $1.5$ ns of two of them. Not conclusive either way.

### 8. Only the carriers are affected, not the line between them (`three_repeat.py`)

All at 2 mA, CLK0 $\times 81 \div 80$, CLK2 $\times 76 \div 42$, both
integer bits on, CLK1 the reference copy; 12 programmings, 8 s each.

| State | How often | CLK0 | CLK2 | CLK1 (reference copy) |
|---|---|---|---|---|
| Low | 8 of 12 | $+0.1$ to $+0.4$ ppm | $+0.2$ to $+0.4$ ppm | $-1$ to $0$ Hz |
| High | 4 of 12 | $+626$ to $+654$ ppm | $+623$ to $+650$ ppm | $-1$ to $0$ Hz |

In the high state the two carriers are not off by exactly the same
fraction: they differ by up to 3 ppm, and the ratio check
$|1701 N_2 - 3040 N_0| \le 4741$ failed in every second. In the low state
they agree. (Earlier notes said "the same ppm"; that holds only to about
half a percent of the error.)

### 9. The internal load capacitance does not cure it (`three_and_cap.py`)

Register 183, 12 s each, 2 mA, CLK1 off, order 10, 8, 6, 10, 6, 8 pF:

| Setting | 10 pF | 8 pF | 6 pF |
|---|---|---|---|
| $\times 76 \div 42$, bits off | $+355$, $+868$ ppm | $+1.6$ ppm, $+14$ to $+22$ Hz | $+0.02$, $-0.01$ ppm |
| $\times 76 \div 42$, bits on | $+728$, $+1.0$ ppm | $+1343$, $+4.4$ ppm | $+921$, $+395$ ppm |
| Old pair | $-1$ to $0$ Hz | $-1$ to $+1$ Hz | $0$ to $+2$ Hz |

Two samples each, and the same setting lands high or low from one
programming to the next, so the 6 pF result with bits off is not to be
relied on.

### 10. Dividing by 128: the error is real, and needs both drivers fast (`div128*.py`)

The R dividers (registers 44, 52, 60, bits 6:4) come after the PLL and its
divider, so they change only how fast the output driver switches.

Dividing the carriers themselves (2 mA, both bits on, CLK1 the reference copy):

| Carrier outputs | High state |
|---|---|
| Both at full rate (control, before and after) | 7 of 18 |
| CLK0 $\div 128$, CLK2 full rate | 0 of 10 |
| CLK0 full rate, CLK2 $\div 128$ | 0 of 10 |
| Both $\div 128$ | 0 of 16 |

Both carriers at full rate, and a $\div 128$ copy of one PLL on CLK1:

| CLK1 | State | How often | CLK0 | CLK1 | CLK2 |
|---|---|---|---|---|---|
| PLL A, 79.1 kHz | high | 7 of 12 | $+699$ to $+787$ ppm | $+701$ to $+787$ ppm | $+700$ to $+788$ ppm |
| PLL A, 79.1 kHz | low | 5 of 12 | $+11.6$ to $+12.2$ ppm | $+12.1$ ppm | $+9.7$ to $+10.9$ ppm |
| PLL B, 141.4 kHz | high | 5 of 12 | $+970$ to $+1001$ ppm | $+971$ to $+1001$ ppm | $+972$ to $+1002$ ppm |
| PLL B, 141.4 kHz | low | 7 of 12 | $+1.5$ to $+3.8$ ppm | $0$ to $+3.5$ ppm | $+1.5$ to $+3.4$ ppm |

A 79 kHz signal on another wire carries the same fractional error, second
by second. So the frequency inside the chip is shifted; wire glitches are
ruled out. One count on the slow copy is 7 to 13 ppm.

### 11. Do the PLL integer bits change the odds? (`int_lottery.py`)

All at 2 mA, CLK0 $\times 81 \div 80$, CLK2 $\times 76 \div 42$, 60
programmings with both bits off and on in turn, 2 s each. By a register left
over from the test before (52), CLK1 was the reference copy divided by 128,
not at full rate.

| Bits | Over $+100$ ppm | $+5$ to $+100$ ppm | $+1$ to $+5$ ppm | Under $+1$ ppm |
|---|---|---|---|---|
| off | 10 of 30 ($+162$ to $+926$ ppm) | 5 | 7 | 8 |
| on | 16 of 30 ($+909$ to $+1002$ ppm) | 0 | 14 ($+1.6$ to $+3.0$ ppm) | 0 |

- With the bits on there are two states only: about $+950$ ppm, or about
  $+2$ ppm. It was never clean.
- With the bits off the error is spread over the whole range, and 8 of 30
  were under 1 ppm.
- 16 against 10 of 30 is not a clear difference in how often the high
  state comes; the difference is in the shape.
- The divided reference copy was clean (78 124 or 78 125 counts) in every
  programming with the carriers under $+5$ ppm, and high in every
  programming with them over $+100$ ppm, by $1.0$ to $1.5$ times the
  carriers' ppm. That led to finding 12.

`Si5351.reset()` now clears the R divider registers (44, 52, 60).

### 12. The reference inside the chip has extra edges (`ref_copy_divided.py`)

Both carriers at full rate, both bits on, 2 mA. CLK1 is the reference copy
through its R divider, a counter inside the chip; 8 programmings for each
setting, 3 s each.

| R divider | CLK1 at the pin | Carriers in the same seconds | CLK1 error / carrier error |
|---|---|---|---|
| $\div 1$ | $-1$ to $0$ Hz, always | $+0.2$ to $+1163$ ppm | $0$ |
| $\div 2$ | $-3.6$ to $-1187$ ppm | $+3.0$ to $+765$ ppm | $-1.07$ to $-1.55$ |
| $\div 8$ | $+0.6$ to $+1429$ ppm | $+0.6$ to $+1037$ ppm | $+1.0$ to $+1.38$ |
| $\div 128$ | high states $+871$ to $+1404$ ppm | $+639$ to $+1058$ ppm | $+1.33$ to $+1.40$ |

The copy follows the carriers in every programming, low states included.
With $n$ extra edges a second on a reference of $f_r$, each close behind a
real edge:

$$
\frac{\Delta f}{f}\bigg|_{\div 8,\ \div 128} = +\frac{n}{f_r}, \qquad
\frac{\Delta f}{f}\bigg|_{\div 2} = \frac{(f_r + n)/2 - n}{f_r/2} - 1 = -\frac{n}{f_r}, \qquad
\frac{\Delta f}{f}\bigg|_{\div 1} = 0
$$

A counter that divides by 8 or more counts every edge. A divide-by-2 turns
each extra edge into a pulse a few nanoseconds wide, which the Pico misses,
and leaves the output inverted, so one counted edge is lost for every extra
edge. Undivided, the extra pulse is too narrow to be counted at all. The
measured signs and sizes fit, with $n$ up to about $14\,000$ a second, and
the PLLs gaining about three quarters of what the divider counts.

So the earlier reading "the reference copy is clean" was a limit of the
measurement: the Pico at the pin cannot see pulses that narrow.

### 13. No extra edges without the carriers (`ref_edges_baseline.py`)

Reference copy through $\div 8$ at 2 mA; one count is 8 edges.

| Carriers | Seconds | Reference copy | Carriers |
|---|---|---|---|
| none (PLLs running, outputs off) | 20, then 10 | $-0.6$ to $+0.4$ Hz: no extra edges | |
| old pair at 2 mA | 30 | the same | $-1$ to $0$, $-2$ to $0$ Hz |
| old pair at 8 mA | 20 | the same | $-1$ to $0$, $-2$ to $0$ Hz |

The old pair was in a clean spell here, also at 8 mA. The reference copy
through $\div 8$ is a detector of extra edges that does not depend on the
PLLs or on the GPS beyond the gate, and resolves about one edge in a few
seconds.

### 14. After the first rework: the steady error is gone, single-second events are new

Logs: `six_runs_rework1.txt`, `ref_copy_divided_rework1.txt`. Board as
reworked by the user on 2026-12-05: old crystal pad on XB cut off, shield
over the whole breakout board (floating, not grounded), supply rerouted.
The MV89A had been powered up shortly before.

`six_runs.py`, three passes (18 programmings, CLK1 off):

| Setting | Before (finding 5) | After |
|---|---|---|
| old pair | within 2 Hz | CLK0 $-1$ to $+2$ Hz, CLK2 $-2$ to $+4$ Hz |
| $\times 76 \div 42$, bits off | $+17.6$ ppm | CLK0 $-1$ to $+1$ Hz, CLK2 $0$ Hz |
| $\times 76 \div 42$, PLL B bit on | $+20.1$ ppm | CLK0 $-1$ to $+1$ Hz, CLK2 $0$ to $+2$ Hz |
| $\times 76 \div 42$, both bits on | $+1170$ ppm | CLK0 $-1$ to $0$ Hz, CLK2 $0$ Hz (2 of 3; the third gave no counts) |

`ref_copy_divided.py`, two passes (64 programmings, 3 seconds each, both
bits on, reference copy on CLK1 through $\div 1, 2, 128, 8$). Before the
rework 28 of 32 programmings were more than 1 ppm high. After it:

- 53 programmings: every second within one count on all three outputs, and
  no flag.
- 2 programmings with one second a little high on all three, no flag:
  CLK0 $+14$, CLK1($\div 8$) $+2$, CLK2 $+28$ Hz; and CLK0 $+13$,
  CLK1($\div 2$) $+6$, CLK2 $+24$ Hz. The seconds on either side are clean.
- 5 programmings with one or two seconds far high on all three, and
  register 1 reading 0xE0 (SYS_INIT, LOL_B, LOL_A) at the end:

  | CLK1 divider | CLK0 Hz | CLK1 Hz | CLK2 Hz |
  |---|---|---|---|
  | $\div 128$ | $+9028$ | $+106$ | $+17212$ |
  | $\div 128$ | $+54234$, $+7766$ | $+1061$, $+173$ | $+99748$, $+14238$ |
  | $\div 2$ | $+16160$ | $+8550.5$ | $+26314$ |
  | $\div 8$ | $+31096$ | $+9656.4$ | $+63916$ |
  | $\div 2$ | $+114440$ | $+58853.5$ | $+209000$ |

  The other seconds of the same programmings are clean, and register 52
  read back as written afterwards.
- 2 programmings with all three seconds clean but register 1 = 0xE0.
- 1 programming with no counts, 1 with a single second (clean).

Seven of these eleven irregular programmings fall between numbers 13 and 24
of the second pass, about 70 seconds.

With the outputs off afterwards: register 1 was cleared, read 0x00 after
5 s and 0xE0 after 10 s. A following watch of 150 s (outputs off, both PLLs
running, polled every 50 ms) saw no event, and no I2C error.

**Drive strength after the rework** (`drive_events.py`, `drive_events_rework1.txt`).
Programmed once ($\times 81 \div 80$, $\times 76 \div 42$, both bits on,
reference copy through $\div 8$), then 30 s blocks in turn with no PLL
reset: all outputs at 2 mA, all at 8 mA, all outputs disabled. Five rounds,
register 1 polled every 20 ms.

| State | Watched | Flag events | Seconds counted | Seconds off by more than 3 counts |
|---|---|---|---|---|
| 2 mA | 150 s | 0 | 140 | 0 |
| 8 mA | 150 s | 0 | 140 | 8 |
| outputs disabled | 150 s | 0 | | |

The 8 seconds are one run in the second 8 mA block, with no flag: CLK0
$+3871, +13958, +13524, +13849, +13958, +9328, +7754, +1973$ Hz, the
reference copy and CLK2 in step (at the peak $+1401$ ppm on the reference
copy, $+1379$ and $+1380$ ppm on the carriers). It started and ended with
no reset and no change of setting. That is the old error (no flag, lasting
seconds, reference copy through $\div 8$ high), now seen once at 8 mA and
not at 2 mA. The flagged events were not reproduced in these 450 s.

The flags: register 1 = 0xE0 is bit 7 SYS_INIT_STKY (the chip was in its
system initialization, as at power-up), bit 6 LOL_B_STKY and bit 5
LOL_A_STKY (each PLL lost lock). Bit 3, LOS_XTAL_STKY (reference lost), was
not set. They are latched bits: something happened since the last clear;
register 0 (the live flags) read 0x01, nothing set, each time it was read.

What differs from the old error: before the rework the status flags were
never set, the error held for seconds or minutes, and the reference copy
through $\div 2$ read low. Now the flags are set, the excess lasts one or
two seconds, and the $\div 2$ copy reads high. Not known: whether these
events come from handling the board or the floating shield, from a contact
in the new supply wiring or the reference connection, or from something
else; and which of the three changes removed the steady error.

## The programming sequence (reviewed 2026-12-05, not yet run on the board)

Checked against the data sheet (Si5351A/B/C-B rev 1.3, figure 10, "I2C
Programming Procedure") while the board was being reworked.

```mermaid
flowchart TD
    A["Wait until SYS_INIT is clear"] --> B["Disable outputs: register 3 = 0xFF"]
    B --> C["Power down drivers: registers 16 to 23 = 0x80"]
    C --> D["Write the configuration: source, load capacitance, PLL and divider parameters, output control"]
    D --> E["Read every written register back"]
    E --> F["Reset both PLLs: register 177 = 0xAC"]
    F --> G["Poll register 0 until ready and locked for 50 ms without a break"]
    G --> H["Clear register 1, enable the outputs: register 3"]
```

What all tests up to finding 14 did, and what `si5351.py` does now:

| Step | Before | Now |
|---|---|---|
| Order of steps | as figure 10 | the same |
| PLL reset value | register 177 read, then written with 0xA0 set | 0xAC, the value in figure 10 (AN619 only says to leave the other bits "as default") |
| After the PLL reset | 10 ms, then outputs enabled, lock not looked at | outputs enabled only after lock has held for 50 ms; if it does not within 1 s they stay off |
| Each register write | written, checked only where a test called `verify()` | SYS_INIT checked first, 1 ms pause, read back, up to 3 tries |
| Between steps | no pause | 10 ms |
| I2C clock | 100 kHz | 50 kHz (`fieldtest.I2C_HZ`) |

No fault was found in the old sequence: the order was the data sheet's, no
I2C error was ever seen, and the registers always read back as written.
The one real difference is the PLL reset value. The step in figure 10 for
the interrupt masks (register 2) is left out: it serves the INTR pin, which
the Si5351A does not have.

Other limits from the same data sheet: power-up to a valid output is 2 ms
typical, 10 ms maximum; XA and XB must stay within $-0.5$ to $+1.3$ V
(absolute maximum); every VDDO pin must be powered before or together with
VDD; one 0.1 to 1 µF capacitor at each supply pin.

## Interpretation (not proven)

- The extra edges are made where the signal on XA is turned into a logic
  signal, at or before the oscillator buffer's output: the chip's own
  divider on that signal counts them, and both PLLs gain most of them.
- They sit within a few nanoseconds of real edges (the $\div 2$ result).
  That is what a signal does that crosses the switching threshold twice:
  either the edge at XA rings or overshoots back through the threshold, or
  it is small or slow enough for a disturbance to push it back across.
- The disturbance comes from the output drivers switching at megahertz
  rates (finding 10); the path is not known. With no carriers there are no
  extra edges, so the XA signal alone is good enough.
- Whether an output edge lands on a reference edge would then matter, which
  fits the polarity result of finding 3, the dependence on the frequency
  ratio, the draw at each reset and the slow drift of finding 1. Finding 7
  could not confirm it.
- Less internal capacitance on XA looked better with the bits off (finding
  9), which would fit a faster or larger edge at XA; two samples only.
- The chip has separate supply pins for its core (VDD) and its output
  drivers (VDDO) (from memory of the datasheet, not checked). If the
  breakout ties them together, separating them, each with its own
  decoupling, attacks the supply path.

## Not yet tried

- Separate supply or filtering for VDD and VDDO; more decoupling at the pins.
- Cutting the unused XB trace and the old crystal pads close to the pin.
  XB itself must stay open.
- A grounded shield over XA, XB and the reference wire.
- A series resistor of 100 to 220 ohm in each clock line at the header.
  A plain 50 ohm load on the SMA side would halve the swing and raise the
  switching current, so not that; a resistor with a series capacitor is the
  alternative.
- A live readout while a finger or grounded metal is brought near XA, XB
  and the reference wire. (The user noticed earlier that handling the board
  seemed to cause bursts of errors.)
- A direct look at XA with a scope: level, edge, ringing. The PECL driver is
  meant to give about 0.7 Vpp there through a capacitor; not measured.
- If XA rings: a series resistor at XA, or proper termination of the PECL
  line. If the level is marginal: more of it, within the datasheet's limit
  for XA (to be looked up).
- The reference copy through $\div 8$ on CLK1 as a running detector of
  extra edges, during any of the above.

## The 17 m frequency

18.125 MHz is outside the wanted segment. It should be in 18.068 to
18.110 MHz, clear of FT8 at 18.100 MHz; the user's order of preference is
easy to set in the Si5351 first, near the middle of the segment second.
Whole-number settings from 10 MHz:

| Setting | Frequency | From 18.089 MHz | From FT8 dial | Notes |
|---|---|---|---|---|
| $\times 76 \div 42$ | $380\,000\,000/21$ = 18 095 238.095 Hz | $+6.2$ kHz | $-4.8$ kHz | both even; unusable on this board so far (finding 5) |
| $\times 85 \div 47$ | 18 085 106.383 Hz | $-3.9$ kHz | $-14.9$ kHz | odd divider: the driver refuses it today; untested |
| $\times 67 \div 37$ | 18 108 108.108 Hz | $+19.1$ kHz | $+8.1$ kHz | 1.9 kHz from the edge; untested |

None is a whole number of hertz, so `burst_code.py` and the receiver would
have to take the frequency as a fraction. The burst is about 2.6 kHz wide
(99 %). Not decided.

For 30 m there are 23 whole-number settings in 10.100 to 10.150 MHz, all of
the form $\times (d+1) \div d$ with $d$ = 67 to 89, so one of the two
numbers is always odd. $\times 81 \div 80$ = 10.125 MHz is the only whole
number of hertz and is mid-band; it stays.

On integer mode, AN619 says: section 3.2.1, "If a + b/c is an even integer,
integer mode may be enabled for PLLA or PLLB by setting parameter FBA_INT or
FBB_INT"; registers 16 to 18, "When the MS divider is an even integer, this
bit can be used to force MS into integer mode ... Not valid for odd
integers." The driver sets the PLL bit only for even multipliers.

## Last resort

If hardware changes do not cure it: program, count against the PPS, and
reset the PLLs again until the carriers are right; then keep counting every
second, reset only between bursts, and log every event. This fits only a
setting whose good state is within one count (the old pair's is; the low
state of $\times 76 \div 42$ is not). With the reference copy on CLK1, a
running comparison of 81 carrier cycles per 80 reference cycles would catch
every slipped cycle, and the reference copy through $\div 8$ counts the
extra edges themselves (finding 13). Not written.
