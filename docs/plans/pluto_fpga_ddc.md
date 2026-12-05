# Plan: an FPGA down-converter for the PlutoSky R2 (station B)

Status: plan only, nothing started. Written 2026-12-05.

Station B of `reference_link.md` needs one narrow I/Q channel per tone, all
from one AD9361 capture, as the TRX-Duo gets from Pavel Demin's
`sdr_receiver` image. The PlutoSky R2's firmware (a port of PlutoSDR v0.38)
has no such down-converter (DDC), and no released firmware for the board
has more than one (search of 2026-12-05, summarised below). This plan adds
a tunable multi-channel DDC to the board's FPGA design, built on a Linux
machine with Vivado, and booted from the SD card so the factory flash is
never written.

## What the board and the radio settings are

Measured on the unit on 2026-12-05, over its USB serial console:

- Zynq XC7Z020, AD9361 (70 MHz to 6 GHz), 1 GB RAM, Linux 5.15, running
  from QSPI flash; one of the two CPU cores enabled.
- One capture covers all five tones behind the 125 MHz upconverter: RX LO
  136.25 MHz and 16.25 MSPS. Both are integer settings of the 40 MHz
  reference (RX synthesizer integer 109, fraction 0; BBPLL integer 26,
  fraction 0), so both are exact in the Pluto's own clock units.

| Channel | At the antenna | $F_\text{DDC}$ | Offset from the LO, as a fraction of $f_s$ |
|---|---|---|---|
| wwv5 | 5 MHz | 130 MHz | $-5/13$ |
| wwv10 | 10 MHz | 135 MHz | $-1/13$ |
| b30 | 10.125 MHz | 135.125 MHz | $-9/130$ |
| wwv15 | 15 MHz | 140 MHz | $+3/13$ |
| b17 | $10 \cdot 76/42$ MHz | 143.095238 MHz | $+115/273$ |

## Open-source material found

| Project | What it gives | Licence | Notes |
|---|---|---|---|
| [plutosky-r2-fpga-devkit](https://github.com/matsvandamme/plutosky-r2-fpga-devkit) | Scripted build of the R2's FPGA design (fetches the ADI HDL tree, applies R2 patches), SD-card boot files, a page on adding logic, a simulation step | GPL-2.0 | Vivado 2022.2. Pre-release, booted on one board. Linux 6.12 and Debian, not the stock firmware. Its notes say releases up to v0.3 leave the 10 MHz reference PLL active and "the reference disturbed": to check before use |
| [F5OEO/tezuka_fw](https://github.com/F5OEO/tezuka_fw) with [F5OEO/maia-sdr](https://github.com/F5OEO/maia-sdr) | Maintained firmware that names the R2; its build takes a prebuilt `system_top.xsa`, so a custom FPGA design can be dropped in. R2 board files are said to be under `maia-hdl/projects/boards/plutoskyr2/` (not verified) | GPL-3.0; maia-hdl MIT | Vivado 2023.1 for the FPGA part. Recent R2 fixes: USB host mode, automatic 10 MHz reference detection |
| [OpenSourceSDRLab/PlutoSky-R2](https://github.com/OpenSourceSDRLab/PlutoSky-R2) | Schematic, factory SD and QSPI images, the source changes of the v0.38 port, bare-metal Vivado 2021.1 projects | Apache-2.0 | Whether `firmware/source/` holds the FPGA design of the Linux firmware was not checked. Release v1.2, "Firmware OTG Ver", appeared on 2026-12-05 |
| [red-pitaya-notes `sdr_receiver`](https://github.com/pavel-demin/red-pitaya-notes/tree/master/projects/sdr_receiver) | The TRX-Duo's design: per channel a DDS (32-bit phase increment), a DSP48 mixer, a 6-stage CIC with programmable rate, two FIR stages, then a FIFO read through `/dev/mem` by a TCP server | MIT | Mostly Xilinx IP cores in Tcl, for a real 125 MSPS input. The structure carries over; the Tcl does not |
| [ADI `axi_adc_decimate`, `util_cic`](https://github.com/analogdevicesinc/hdl/tree/main/library) | Verilog 6-section CIC with programmable rate and a compensation FIR, written for 12-bit converters; already in the HDL tree the R2 design is built from | ADI BSD or GPL-2 | Whether `cic_decim.v` wraps Xilinx primitives was not checked |
| [Hermes-Lite 2 receiver](https://github.com/softerhardware/Hermes-Lite2/tree/master/gateware/rtl/radio_openhpsdr1) | Verilog receiver for a 12-bit input: CORDIC mixer, CIC, variable CIC, FIR | LGPL (file header) | Fixed to HPSDR rates |
| [plutoSDR_FPGA_channelizer](https://github.com/whymusticode/plutoSDR_FPGA_channelizer) | A worked example of the insertion this plan needs, on the stock Pluto: detach the RX path, put logic and a bypass mux in front of the existing DMA, a register block on the AXI bus written with `devmem`, programs on the board that read the DMA, a bit-exact Python model checked under Icarus Verilog | MIT (its own parts) | Pre-release; for the ADALM-Pluto, Vivado 2023.2 |
| [maia-hdl DDC](https://github.com/maia-sdr/maia-sdr/tree/main/maia-hdl) | One DDC in Amaranth (`ddc.py`, `mixer.py`, `fir.py`) | MIT | A different language and tool flow (Amaranth, yosys) |

Nothing found is a finished multi-channel DDC for this board. The pieces
are: a base design to build from (the devkit, or Tezuka's), a chain to copy
(Pavel Demin's), tested decimator cores (ADI's, Hermes-Lite's), and an
insertion pattern (the channelizer's).

## The design

```mermaid
flowchart LR
    AD["axi_ad9361<br/>12-bit I/Q, 16.25 MSPS"] --> MUX
    AD --> CNT["sample counter"]
    subgraph DDC["ddc_core, N channels (8 by default)"]
        NCO["NCO<br/>32-bit phase + exact fraction"] --> MIX["complex mixer"]
        MIX --> CIC["CIC, 6 stages<br/>programmable rate"]
        CIC --> FIR["compensating FIR<br/>decimate by 5"]
    end
    AD --> MIX
    FIR --> FRM["framer<br/>counter + N x (I, Q)"]
    CNT --> FRM
    FRM --> MUX["mux<br/>bypass = stock"]
    MUX --> DMA["existing cpack and DMA"]
    DMA --> ARM["reader on the ARM<br/>files on USB drive or SD"]
    REG["registers on the AXI bus"] -. "frequencies, rate, bypass" .-> DDC
```

- **Same chain as the TRX-Duo:** oscillator, mixer, 6-stage CIC, symmetric
  FIR. CIC and symmetric FIR are linear phase, so every channel has one
  constant, known delay (deferred decision 3 of `reference_link.md`).
- **Tunable, and exact when wanted.** Each channel has a 32-bit phase
  increment $p$, as in `sdr_receiver`, plus a small exact remainder $n/d$
  carried by a second accumulator:

  $$F_\text{DDC} = f_\text{LO} + f_s \, \frac{p + n/d}{2^{32}}$$

  With $n = 0$ this is the TRX-Duo's tuning (steps of $f_s/2^{32} = 3.8$
  mHz). With the remainder, any rational fraction of $f_s$ is exact, so the
  five channels above sit at exactly tone + 125 MHz, $115/273$ included.
- **All oscillators start together** at input sample 0 of a capture, so the
  channels are phase- and sample-aligned, and $F_\text{DDC}$ has phase zero
  at a known sample.
- **A sample counter in every output frame.** Lost frames are then detected
  and counted exactly, which the software capture could not do.
- **Bypass by default.** With the DDC bypassed the design behaves as the
  stock one, so ordinary Pluto software still works.
- **Plain Verilog, no Xilinx IP in the DDC,** so it can be simulated with
  open tools (Icarus Verilog or Verilator) against a bit-exact Python model
  before any Vivado build, as the channelizer project does.
- **Rates.** CIC by 65 gives 250 kSPS; the FIR by 5 gives 50 kSPS on every
  channel. The 6-stage CIC puts what folds onto $\pm 25$ kHz about 114 dB
  down. Narrowing WWV to 10 kSPS is then a light job for the ARM.

Already written and reusable from `firmware/plutosky/`: the radio settings
(`radio_setup.sh`, `ad9361_fir.ftr`), the numpy reference check
(`check_ddc.py`), the filter design script, and the capture, file-writing
and metadata parts of `plutoddc.c`. Its software DSP is not needed.

## Steps

Each step ends with a check. Nothing after a failed check is started.

```mermaid
flowchart TD
    S1["1. Read the candidate base designs"] --> S2["2. Build the base unmodified, boot from SD"]
    S2 --> S3["3. Specification and Python model"]
    S3 --> S4["4. Verilog, simulated bit-exact"]
    S4 --> S5["5. Insert, build, timing"]
    S5 --> S6["6. Reader on the ARM"]
    S6 --> S7["7. Hardware tests, no antenna"]
    S7 --> S8["8. Storage and autostart"]
```

1. **Choose the base (reading only).** Open the devkit's patch series and
   add-logic page, Tezuka's R2 board files, and the vendor's
   `firmware/source/`. Decide which rebuilds the R2 design most directly,
   which Vivado version that fixes, and whether the 10 MHz reference issue
   in the devkit matters. Report back before anything is installed.
2. **Prove the base.** On the Linux machine: install that Vivado version,
   build the chosen design unmodified, write a second SD card, boot it, and
   confirm the radio behaves as it does now (tuning, lock, a capture).
   The factory SD card and the QSPI flash are left as they are.
3. **Specification and model.** Word widths, the NCO's spur level, CIC
   rate range, FIR taps, frame layout, register map; a fixed-point Python
   model checked against the existing numpy reference.
4. **Verilog.** `ddc_nco`, `ddc_mixer`, `ddc_cic`, `ddc_fir`, `ddc_framer`,
   `ddc_regs`, taking ADI's or Hermes-Lite's CIC as the starting point
   where the licence and the code allow. Simulated against the model, bit
   for bit: tones, rejection, overflow, counter, bypass.
5. **Insert and build.** Patch the block design as the channelizer does:
   DDC and mux between `axi_ad9361` and the existing cpack and DMA, the
   register block on the AXI bus. Build, and check the routed timing
   (WNS $\ge 0$) before booting it.
6. **Reader.** A program on the ARM that sets the registers, reads frames
   from the DMA, checks the counter, and writes the files and metadata.
7. **Hardware tests without an antenna.**
   - A counter pattern for some hours: no frame lost.
   - The AD9361's built-in test tone, then five tones sent from the board's
     own transmitter through a cable and an attenuator: each channel's
     frequency, the phase holding still, the channels aligned with each
     other, and agreement with a raw capture processed by the numpy
     reference.
8. **Storage and autostart.** USB drive in host mode (to be tested on the
   firmware chosen in step 1), or a larger SD card.

## Decisions for you

| Decision | My suggestion |
|---|---|
| Output rate | 50 kSPS (keeps both PLLs integer). 48 kSPS as on the TRX-Duo would need a fractional sample rate or a fractional resampler |
| Number of channels | 8, as in `sdr_receiver`; the 7020 has room |
| Per-channel rates in the FPGA, or one common rate | One common rate, as on the TRX-Duo; WWV narrowed on the ARM |
| Speak the `sdr_receiver` TCP protocol as well, so `SdrReceiverClient` could read the Pluto | Later, if wanted; not in this plan |

## Risks

- **The base may not rebuild cleanly.** The devkit was booted on one board
  and the vendor has not rebuilt its own projects. Step 2 exists to find
  this out before any new code depends on it.
- **A different Linux.** The devkit boots Linux 6.12 and Debian, Tezuka its
  own Buildroot; neither is the firmware measured above. Radio settings and
  USB host behaviour must be checked again on whichever is chosen.
- **Debugging on hardware is slow.** Each change to the FPGA costs a
  rebuild. The bit-exact simulation and the counter and bypass modes are
  there to keep the number of rebuilds small.
- **Bricking** is unlikely: only SD cards are written, and the boot switch
  returns the board to its factory flash.
- **Time.** My estimate is several days of work, most of it in steps 2, 5
  and 7, and it depends on how step 2 goes.

## What I need from you

- The Linux machine: Vivado installed once step 1 names the version (the
  free edition covers the XC7Z020; about 100 GB), and a way for me to run
  builds on it (SSH from this Mac, or a session on that machine).
- A second microSD card, 8 to 32 GB.
- For step 7: a cable and an attenuator (30 dB or more) from TX1 to RX1.
- The boot switch moved to SD, power off, when step 2 is ready.

## Sources

- [plutosky-r2-fpga-devkit](https://github.com/matsvandamme/plutosky-r2-fpga-devkit) and its [add-logic page](https://matsvandamme.github.io/plutosky-r2-fpga-devkit/build/add-fpga-logic/)
- [F5OEO/tezuka_fw](https://github.com/F5OEO/tezuka_fw), [F5OEO/maia-sdr](https://github.com/F5OEO/maia-sdr)
- [OpenSourceSDRLab/PlutoSky-R2](https://github.com/OpenSourceSDRLab/PlutoSky-R2), its [Quick Start Guide](https://github.com/OpenSourceSDRLab/PlutoSky-R2/blob/main/docs/Quick-Start-Guide.md)
- [red-pitaya-notes SDR receiver](https://pavel-demin.github.io/red-pitaya-notes/sdr-receiver/), [`rx.tcl`](https://github.com/pavel-demin/red-pitaya-notes/blob/master/projects/sdr_receiver/rx.tcl)
- [ADI HDL library](https://github.com/analogdevicesinc/hdl/tree/main/library), [`axi_adc_decimate`](https://analogdevicesinc.github.io/hdl/library/axi_adc_decimate/index.html), [Pluto project](https://github.com/analogdevicesinc/hdl/tree/main/projects/pluto), [creating a new IP](https://analogdevicesinc.github.io/hdl/user_guide/ip_cores/creating_new_ip/index.html)
- [Hermes-Lite 2 gateware](https://github.com/softerhardware/Hermes-Lite2/tree/master/gateware/rtl/radio_openhpsdr1)
- [plutoSDR_FPGA_channelizer](https://github.com/whymusticode/plutoSDR_FPGA_channelizer)
- [maia-sdr](https://github.com/maia-sdr/maia-sdr), [Maia SDR DDC](https://destevez.net/?p=17969)
