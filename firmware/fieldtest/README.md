# RP2350-Zero field tests

MicroPython scripts for bench and field checks of the transmit board
(`docs/plans/tx_interface.md`): overclock to 250 MHz, then find, program and
measure the Si5351.

The board is a Waveshare RP2350-Zero (RP2350A, 4 MB flash, GP29 on the
header, WS2812 LED on GP16), not a Raspberry Pi Pico 2.

```mermaid
flowchart LR
    MV["MV89A 10 MHz"] --> FE["analog front end"] -- "crystal pins" --> SI["Si5351 (I2C1 GP2/GP3, 0x60)"]
    SI -- CLK0 --> GP6["GP6"] & X12["XOR 1A, 2A"]
    SI -- CLK2 --> GP4["GP4"] & X34["XOR 3A, 4A"]
    MCU["RP2350-Zero @ 250 MHz"] -- "GP28, GP29" --> X12B["XOR 1B, 2B"]
    MCU -- "GP27, GP26" --> X34B["XOR 3B, 4B"]
    GPS["GPS"] -- "UART1 GP8/9, PPS GP7" --> MCU
```

## Firmware

MicroPython 1.29.0, the official Pico 2 build with its flash clock slowed
for this board: `micropython-1.29.0-rp2350zero.uf2`, made by

```sh
python make_firmware.py RPI_PICO2-20260824-v1.29.0.uf2 micropython-1.29.0-rp2350zero.uf2
```

from <https://micropython.org/download/RPI_PICO2/>. The official file loads
but never starts on the RP2350-Zero: it reads the flash at half the system
clock, 75 MHz, and this board's flash fails at 75 MHz and above (works at
67 MHz and below, measured; Waveshare's own board definition uses a third,
50 MHz). `make_firmware.py` changes three constants, nine bytes: MicroPython's
flash clock limit to 50 MHz, and the start-up flash timing to a fifth of the
system clock, which is also in force briefly after every flash write and so
has to be slow enough at 250 MHz. With only the first change the board
starts, but a flash write at 250 MHz hangs it.

Flash with picotool, not by copying to the `RP2350` drive: macOS's FAT driver
has hung on that drive and left the copy stuck.

```sh
brew install picotool
# hold BOOT, plug the board in, release (or hold BOOT and tap RESET)
picotool load -x micropython-1.29.0-rp2350zero.uf2
```

From a running MicroPython, `machine.bootloader()` gets to the same boot mode
without the button. macOS may ask whether to allow the accessory to connect:
allow it.

## Running

`run.py` copies the modules to the board with mpremote and calls a test. The
files stay on the board, so the same calls work from its REPL.

```sh
cd firmware/fieldtest
python run.py                          # fieldtest.run(): both tests
python run.py "fieldtest.overclock()"
python run.py "fieldtest.si5351_test()"
python run.py "fieldtest.si5351_off()"  # stop the carriers
python run.py "si5351_check.check()"    # thorough Si5351 check, about six minutes
python run.py "si5351_check.watch(600)" # print every loss of lock for ten minutes
python run.py "bare_selftest.run()"     # bare board only: checks the counters
python run.py "si5351_check.stability(520)"  # frequency every second, any loss of lock
```

```mermaid
flowchart LR
    PC["run.py (PC)"] -- "mpremote, USB serial" --> CP["MicroPython"]
    CP --> CK["si5351_check.py"] --> FT["fieldtest.py"] --> DRV["si5351.py"] -- I2C1 --> SI["Si5351"]
    FT -- "PIO counters" --> PINS["GP4, GP6, GP7"]
```

The Si5351 keeps its outputs running after the test, and the XOR B inputs
stay low until the next run or a reset, so the carriers can be probed. If the
transmit stage is powered and an antenna is connected, the board is then
transmitting both carriers: `fieldtest.si5351_off()` stops them.

The overclock lasts until the board resets; nothing is stored on it.

## What the tests do

- **Overclock.** Sets `machine.freq` to 250 MHz, then counts
  a PIO loop that decrements X once per system clock against the timer. Both
  come from the board's 12 MHz crystal, so this checks the PLL ratio and that
  PIO runs at it. Pass: within 100 ppm. If there is a PPS on GP7 it also
  counts system clocks between two PPS edges, which gives the true system
  clock and so the crystal's error.
- **Si5351.** Scans the I2C1 pin pairs GP2/3, GP10/11, GP14/15, GP18/19 and
  GP22/23 for 0x60, holds the XOR B inputs low, programs CLK0 = 10.125 MHz
  and CLK2 = 18.125 MHz in integer mode from the 10 MHz reference on the
  crystal pins (`src="clkin"` or `"auto"` for a board that uses CLKIN), and
  reads the status register for PLL lock. It then counts CLK0 on GP6 and CLK2
  on GP4 with PIO, gated by the timer and, if there is a PPS on GP7, between
  two PPS edges, which gives the frequency to $\pm 1$ Hz. Pass: PLLs locked
  and within 2 ppm by the PPS, or within 300 ppm by the timer if there is no
  PPS (the timer has the crystal's error).

In integer mode each output is $f = f_\text{ref}\, a / d$, with $a$ an
integer PLL multiplier ($15 \le a \le 90$, VCO 600–900 MHz) and $d$ an even
multisynth divider:

$$
10.125\ \text{MHz} = 10\ \text{MHz} \cdot \frac{81}{80}, \qquad
18.125\ \text{MHz} = 10\ \text{MHz} \cdot \frac{87}{48},
$$

on PLL A (810 MHz) and PLL B (870 MHz).

The timer-gated counts read X twice with the same code, a whole number of
seconds apart on the microsecond timer, so the delay of the read cancels.
They repeat to about 10 ppm of one second.

`bare_selftest.run()` checks all the counters on a board with nothing
connected (it refuses to run if an Si5351 answers). The board makes 10 MHz
and 12.5 MHz by PWM and a test PPS from PIO, one pulse every 250 000 000
system clocks, so the PPS-gated answers are known exactly: they come out
within one count.

`tests/test_si5351.py` checks the divider plans and the register writes on a
fake I2C bus.

## The thorough Si5351 check

`si5351_check.check()` programs the chip many ways and counts both outputs
between PPS edges over the same seconds, so each count is exact to $\pm 1$
and is compared with what the registers ask for. Frequency arithmetic is in
integers, because floats here are single precision, about seven digits.

| Group | What it does |
|---|---|
| gate | the system clock counted in each PPS second: shows the PPS is steady |
| bus | status, reference present, write and read-back patterns |
| baseline | the beacon plan for 5 s; gives the reference's offset from GPS |
| stable | the beacon plan for 60 s: every second right, lock never lost |
| PLL | every multiplier 60..90 on both PLLs |
| divider | output dividers 40..2048, covering every bit of the field |
| routing | each output from each PLL |
| enables | each output switched off and on alone |
| retune | back and forth between two plans, five times |
| ratio | $81 \cdot N_2 - 145 \cdot N_0$ over 10 s, which is zero for exact carriers |
| duty | duty cycle of both carriers, sampled at the system clock |

A step passes if the PLLs are locked, lock was not lost during the count
(the sticky status bits), every register reads back as written, and each
count is within 2 counts $+$ 0.2 ppm of the programmed frequency times the
reference's offset.

The driver follows AN619: integer mode is set only for even values (section
3.2.1). The beacon multipliers 81 and 87 are odd, so those PLLs run in the
normal mode with no fraction, which is still an exact ratio.

## Results on the transmit board (2026-12-04)

Powered from USB, with the GPS giving a PPS. The first runs were under
CircuitPython 10.3.2; everything was run again under MicroPython 1.29.0
after the move, with the same results (the table has the first values).

| Check | Result |
|---|---|
| System clock, PLL ratio | 250 MHz set, 249 999 170 Hz by PIO against the timer |
| System clock against the PPS | 250 026 340 Hz: the 12 MHz crystal is $+105$ ppm |
| Si5351 | at 0x60 on I2C1, SDA GP2, SCL GP3, revision 1 |
| Reference | locks from the crystal pins at 10 MHz, not from CLKIN |
| CLK0 on GP6, by the PPS | 10 124 997 Hz ($-0.30$ ppm) |
| CLK2 on GP4, by the PPS | 18 124 994 Hz ($-0.33$ ppm) |
| Carrier ratio over 10 s | $81 N_2 - 145 N_0 = -11$ (limit 452): exact |
| Duty cycle | 49.8 % and 50.1 % |
| Registers | every write reads back; all pattern tests pass |

Both carriers are low by the same $0.33$ ppm, so the 10 MHz reference was
$0.33$ ppm low against GPS. The crystal's $+105$ ppm means a PIO clock count
is not a time: anything timed by counting system clocks runs $105$ ppm fast
unless it is counted against the PPS or the Si5351 clock.

### Not yet solid: the reference into the Si5351

Three full runs of the check passed 76 of 83 steps (8 mA drive), 78 of 89
(2 mA) and, under MicroPython, 83 of 89 (8 mA). The dividers are not the problem: every clean measurement, at every
multiplier and divider, is the programmed ratio to the count. The failures
are of two kinds, and in both the two PLLs move together:

- **Both outputs high by the same ppm, lock indicators clean.** 9.25 with
  9.5 MHz failed in all three runs ($+2$ to $+31$ ppm); other pairs failed
  in one or two: 9.125 with 9.625 MHz, 7.625 with 11.125 MHz, 10.875 with
  7.875 or 10.125 MHz ($+1$ to $+144$ ppm). The same PLL settings with one output
  enabled read correctly. The beacon pair, 10.125 with 18.125 MHz, read
  correctly every time it was measured this way.
- **Both PLLs losing lock at the same instant**, with the beacon plan and
  no commands being sent: four times in one 70 s stretch (the outputs off
  by 0.04 % to 1 % in those seconds), and not at all in other stretches
  adding up to about five minutes.

In the same seconds the PPS and the board's own clock were steady to
0.02 ppm, so the counter is not at fault. Two independent PLLs moving by the
same ppm share only the reference and the supply, so the cause is the 10 MHz
as the chip sees it on its crystal pins (level, edges, or pickup from the
chip's own outputs), or the chip's supply. Changing the chip's input load
capacitance (6, 8, 10 pF) or the drive (2 or 8 mA) did not cure it.

Later tests narrowed this down: see "The carriers run fast when the outputs
switch hard" below. The reference copy inside the chip counts clean, and the
trigger is the chip's own output drivers.

The GPS PPS also stopped for about ten seconds once in the second run.

The overclock ran for some tens of minutes, at whatever core voltage the
firmware sets (not checked); temperature is untested.

## The burst (`beacon.py`, `burst_code.py`)

In the last second of every UTC minute each carrier is BPSK-modulated by a
127-chip maximal-length sequence at 128 chips/s (`docs/plans/reference_link.md`).
Each beacon is a differential pair of XOR gates:

| Beacon | Carrier | Read on | XOR pair | B inputs | Sequence |
|---|---|---|---|---|---|
| 30 m | 10.125 MHz (CLK0) | GP6 | 1 and 2 | GP28 = 1B, GP29 = 2B | $x^7 + x^3 + 1$ |
| 17 m | 18.125 MHz (CLK2) | GP4 | 3 and 4 | GP27 = 3B, GP26 = 4B | $x^7 + x^3 + x^2 + x + 1$ |

B levels opposite: the carrier is transmitted (normal is 1B and 3B low, 2B
and 4B high). Swapped: inverted. Equal: no output, which is how the tests
above leave the board.

```mermaid
flowchart LR
    GPS["GPS"] -- "RMC time, UART1 GP9" --> PY["beacon.run()"]
    PY -- "at second 58: queue 128 words" --> DMA["DMA"] --> ENG["PIO chip engine<br/>(one per beacon)"]
    GPS -- "PPS, GP7" --> ENG
    SI["Si5351 carrier"] -- "GP6 / GP4" --> ENG
    ENG -- "B inputs" --> XOR["XOR pair"]
    SI --> XOR --> TX["transmit stage"]
```

```sh
python run.py "beacon.run()"            # carriers on, a burst at second 59 of every UTC minute
python run.py "beacon.stop()"           # B inputs low: nothing transmitted
```

Timing has two levels.

- **Chips are counted in carrier cycles**, so they follow the Si5351 and the
  MV89A, not the board's crystal. One chip is $f/128$ cycles, which is not
  a whole number (79101.5625 and 141601.5625), so chip $j$ starts at carrier
  cycle $\operatorname{round}(j f / 128)$: chips are one of two lengths a
  cycle apart and no chip edge is more than half a cycle from its place.
- **The B inputs change on a carrier edge.** The engine sees a rising edge
  some clocks late, waits `LEAD` more system clocks (4 ns each) and changes
  the B inputs at the carrier's next (falling) edge. `LEAD` is a bench
  calibration stored in `beacon.py`.

The burst starts on the carrier's first rising edge after the PPS edge of
second 59, so within one carrier cycle of it. `run()` learns the second from
the GPS's RMC sentence, which arrives about 0.35 s after the PPS edge it
names; at second 58 it queues the burst, and the engines do the rest. The
chips reach the engine by DMA, so Python takes no part during a burst.

Results on the transmit board, 2026-12-04, transmit stage unpowered:

| Check | Result |
|---|---|
| `beacon.check()`: carrier cycles between B input edges, every chip run of a burst | exact on both beacons, both B inputs (the first interval reads one more: the counter's own start) |
| `beacon.calibrate()`: B input change against the carrier edge, at the Pico's pins | 30 m, `LEAD` 6: $-1.6$ ns mean; 17 m, `LEAD` 1: $+0.3$ ns mean; each within a clock either way; one more lead is 4 ns later |
| `beacon.start_delay()`: PPS edge to the first chip | 30 m 18 to 29 clocks, 17 m 8 to 21 clocks after the capture starts (a carrier cycle is 24.7 and 13.8 clocks) |
| `beacon.run(2)` | bursts at 06:52:59 and 06:53:59 UTC, each within the polling's 1 ms of its PPS edge |

Not checked: the alignment at the gates themselves (a scope on the XOR
outputs; the gates see both signals after their own traces), and anything
with the transmit stage powered. The chip rate follows the MV89A, which is
0.34 ppm below GPS with its control input grounded. The GPS reports "More
than 100 frame errors, UART RX was disabled" on its own receive line (GP8);
the cause is not known, and receiving from it is not affected.

## The PPS quantization error (`gps.py`)

The GPS receiver is a u-blox NEO-M8N (protocol 18) on UART1 at 9600 baud:
GP9 receives from it, GP8 sends to it. It puts each PPS edge on a tick of its
own 48 MHz clock, so the edge is up to about 10 ns from where it should be,
and before each pulse it can say by how much: qErr, in picoseconds, in its
UBX-TIM-TP message. `gps.qerr()` asks for that message (in the receiver's
running configuration only: not saved, a power cycle of the receiver removes
it) and compares qErr with the PPS intervals measured on the system clock.

```sh
python run.py "gps.qerr(120)"
```

Measured 2026-12-04, 120 pulses:

| | |
|---|---|
| qErr | $-10.3$ to $+10.3$ ns, 6.0 ns rms, a sawtooth of about 7.7 ns a second |
| PPS interval against the change in qErr | slope $-0.99$: a pulse comes early by its qErr, so the true second is the edge plus qErr |
| PPS interval jitter | 11.3 ns rms as measured, 6.1 ns rms with qErr taken out (the counter resolves 8 ns) |
| Pairing | with the qErr of the pulse before or after instead: 18 ns rms. TIM-TP names the same UTC second as the RMC sentence after the pulse |

## The carriers run fast when the outputs switch hard (2026-12-05)

The full record, with every table, is in
[`si5351_carrier_error.md`](si5351_carrier_error.md); the test scripts and
their logs are in `experiments/`. In short:

- In some states both carriers run fast, from $0.01$ ppm to $1200$ ppm,
  with no lock or reference flag set.
- It is a real frequency shift inside the Si5351: a copy of a PLL divided
  by 128 and sent out on CLK1 at 79 kHz carries the same error in ppm. It is
  not made on the wires to the Pico.
- The cause is extra edges on the reference inside the chip, close behind
  real ones. The reference copy on CLK1 counts clean at the pin, but through
  the chip's own divider it shows them: high through $\div 8$ and
  $\div 128$, low through $\div 2$. With no carriers running there are none.
- The trigger is the output drivers switching fast: 8 mA is far worse than
  2 mA, and with either carrier's output divided by 128 the worst state
  never came.
- It depends on the frequencies. The old pair at 2 mA is nearly clean
  ($0.014$ ppm above the reference over 30 minutes); 18.095238 MHz
  ($\times 76 \div 42$) with 10.125 MHz is unusable.
- The state is drawn each time the chip is programmed and its PLLs reset,
  and it can also change by itself over tens of minutes.
- How the drivers' switching gets to the reference input (supply, ground,
  pickup), and whether the signal at XA rings or is marginal, is not known.
  The supply routing to the breakout board is being changed first.

Quick check after any hardware change (run it several times):

    mpremote run experiments/six_runs.py
    mpremote run experiments/ref_copy_divided.py
    python run.py "long_stability.run(hours=0.5, report_s=300, drive_ma=2, xa=True)"

## Open questions

- Which carrier goes on CLK0 and which on CLK2 (the firmware has 10.125 MHz
  on CLK0, the XOR 1 and 2 pair, and 18.125 MHz on CLK2, the XOR 3 and 4 pair).
- The 17 m frequency: 18.125 MHz is outside the wanted 18.068 to 18.110 MHz.
  The candidates and what is known of each are in `si5351_carrier_error.md`.
  Once chosen: `fieldtest.FREQS`, `beacon.BEACONS` and its `LEAD`
  calibration, the ratio check in `long_stability.py`, the tests, and the
  receiver all follow. None of the candidates is a whole number of hertz.
- The reference is $0.34$ ppm low because the MV89A's control input is
  grounded, on purpose: the bottom of its pulling range.
- The cause of the carrier error (see above), and whether it changes with
  the transmit stage powered or during a burst.
- The PPS quantization error is measured (`gps.py`) but not applied to any
  count. The request for it is lost when the GPS loses power.
- Now and then the counts stop for a few seconds, or one gate spans two
  seconds: a missed PPS edge or a missing clock, not yet told apart.
- Beacon identification, starting by itself at power-up, and a scope check
  of `LEAD` at the XOR outputs.
