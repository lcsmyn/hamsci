# References used in the planning documents

Compiled 2026-12-06 from every `.md` file in `docs/plans/`. Each entry
says what the reference is used for and which plan cites it.

Sections 1 to 6 list only sources that a plan names. Section 7 holds
sources found afterwards, on 2026-12-07, for three results the plans use
without naming one. Where a plan gives a source without its details, the
entry says so; where I filled in details from memory, the entry says that
too. "Checked" means the title, journal, pages and DOI were compared with
a bibliographic record on 2026-12-06. The web addresses were copied from
the plans and were not opened again for this list.

Plans that name no outside source: `pluto_21125_beacon.md`,
`tx_filter_board.md`, `tx_filter_board_summary.md`, `tx_interface.md` and
`tx_lpf.md` (two figures in the last are in Section 7).

## 1. Papers and books

All seven are cited in `reflection_height_and_band_lag.md`, Section 2.5,
for the lag between bands (`band_lag` in `wwvdsp/tid/vertical.py`).

1. D. J. Thomson, "Spectrum estimation and harmonic analysis,"
   *Proceedings of the IEEE* 70(9), 1055–1096, 1982.
   doi:10.1109/PROC.1982.12433. Checked.
   - **Used for:** the multitaper method: several orthogonal tapers on
     one record, their transforms summed into a spectrum estimate.
2. D. Slepian, "Prolate spheroidal wave functions, Fourier analysis, and
   uncertainty. V: The discrete case," *Bell System Technical Journal*
   57(5), 1371–1430, 1978. doi:10.1002/j.1538-7305.1978.tb02104.x.
   Checked.
   - **Used for:** the tapers themselves (the discrete prolate spheroidal
     sequences, DPSS) and their eigenvalues.
3. G. C. Carter, "Coherence and time delay estimation," *Proceedings of
   the IEEE* 75(2), 236–255, 1987. doi:10.1109/PROC.1987.13723. Checked.
   - **Used for:** the statistics of the estimated coherence (its upward
     bias, its distribution for unrelated records) and of a delay
     estimate.
4. C. H. Knapp and G. C. Carter, "The generalized correlation method for
   estimation of time delay," *IEEE Transactions on Acoustics, Speech,
   and Signal Processing* 24(4), 320–327, 1976.
   doi:10.1109/TASSP.1976.1162830. Checked.
   - **Used for:** a delay taken from a cross-spectrum weighted by the
     coherence; the weighted fit in `band_lag` is of that family.
5. D. J. Thomson and A. D. Chave, "Jackknifed error estimates for
   spectra, coherences, and transfer functions," in *Advances in Spectrum
   Analysis and Array Processing*, vol. 1, ed. S. Haykin, Prentice Hall,
   1991. From memory; the page range was looked for and not found.
   - **Used for:** the jackknife over tapers that gives
     `sigma_jackknife_s`.
6. D. B. Percival and A. T. Walden, *Spectral Analysis for Physical
   Applications: Multitaper and Conventional Univariate Techniques*,
   Cambridge University Press, 1993. From memory, not checked.
   - **Used for:** textbook treatment of the tapers and of choosing the
     time-bandwidth product.
7. J. S. Bendat and A. G. Piersol, *Random Data: Analysis and Measurement
   Procedures*, Wiley (4th ed. 2010). From memory, not checked.
   - **Used for:** the variance of a cross-spectrum's phase,
     $(1 - \gamma^2) / (2 n \gamma^2)$.

## 2. Standards, regulations and published data

8. NIST Special Publication 432, *NIST Time and Frequency Services*. The
   plan gives only "NIST SP 432"; the title is from memory, and the
   edition is not stated.
   - **Used for:** the format of WWV's second tick (5 ms of 1000 Hz, the
     silent 10 ms before and 25 ms after, the missing ticks, the minute
     tone, WWVH's 1200 Hz tick). The plan quotes these from memory and
     marks them "to be confirmed". It also expects NIST to publish the
     antenna positions per band.
   - **Cited in:** `reflection_height_and_band_lag.md`, Section 1.2 and
     "Open questions".
9. ITU-R Recommendation P.372, *Radio noise*. The plan gives only "ITU
   P.372"; no edition is stated.
   - **Used for:** the external noise level in the beacon link budget
     (suburban: $-135$ dBm/Hz at 10 MHz, $-140$ dBm/Hz at 18 MHz).
   - **Cited in:** `reference_link.md`, "Link budget at 1 km".
10. Code of Federal Regulations, Title 47, Part 97 (FCC rules for the
    amateur radio service). The plan marks each use "verify the current
    text".
    - **Used for:** §97.119, station identification, and (b) for
      identification by a digital code; §97.307, the spurious emission
      limit that the shared driver's intermodulation must meet; and the
      2.8 kHz bandwidth limit for data emissions below 28 MHz, which
      sets the burst's chip rate (the plan does not name the section).
    - **Cited in:** `reference_link.md`, the opening notes, the
      intermodulation item and the regulatory items.
11. GIRO DIDBase (Digital Ionogram Database), records of the Point
    Arguello ionosonde. No address is given in the plan.
    - **Used for:** the prior profile for the height fit ($f_oF_2$,
      $h_mF_2$, scale height, $f_oE$, $f_oF_1$); Point Arguello is 790 km
      from the path's midpoint.
    - **Cited in:** `reflection_height_and_band_lag.md`: named in "Open
      questions"; Section 1.6 calls it "the ionosonde".

## 3. Software documentation

12. SciPy, `scipy.signal.windows.dpss`.
    <https://docs.scipy.org/doc/scipy/reference/generated/scipy.signal.windows.dpss.html>
    - **Used for:** the routine that computes the tapers in `band_lag`.
    - **Cited in:** `reflection_height_and_band_lag.md`, Section 2.5.

## 4. Open-source designs and firmware

### Red Pitaya notes (the TRX-Duo's receiver)

13. P. Demin, *Red Pitaya notes*: the SDR receiver page
    <https://pavel-demin.github.io/red-pitaya-notes/sdr-receiver/> and
    the Alpine image page
    <https://pavel-demin.github.io/red-pitaya-notes/alpine/>.
    - **Used for:** how the receiver and its SD-card image work, as the
      starting point for recording on the board itself.
    - **Cited in:** `trx_duo_usb_recording.md`, "Sources";
      `pluto_fpga_ddc.md`, "Sources".
14. P. Demin, `red-pitaya-notes` source, release tag 20251012.
    <https://github.com/pavel-demin/red-pitaya-notes>, release at
    <https://github.com/pavel-demin/red-pitaya-notes/releases/tag/20251012>.
    Files read: `projects/sdr_receiver/server/sdr-receiver.c`,
    `projects/sdr_receiver/rx.tcl`,
    `projects/sdr_receiver/client/record.py`,
    `alpine/etc/local.d/apps.start`, `dts/common.dts`,
    `scripts/alpine.sh`,
    `projects/sdr_transceiver_ft8/app/write-c2-files.c`.
    - **Used for:** the receiver's decimation chain (6-stage CIC by 1000,
      a 461-tap and a 771-tap FIR), which sets what one impulse looks
      like in the data; the server and recorder the USB recorder is
      modelled on; and the structure of the down-converter to be rebuilt
      for the PlutoSky (DDS, mixer, CIC, two FIR stages, FIFO).
    - **Cited in:** `trx_duo_usb_recording.md`, "Sources";
      `impulse_blanking.md`, "What one impulse looks like in our data";
      `pluto_fpga_ddc.md`, "Open-source material found" and "Sources".
15. P. Demin, issues 1111 and 1088 of `red-pitaya-notes`.
    <https://github.com/pavel-demin/red-pitaya-notes/issues/1111>,
    <https://github.com/pavel-demin/red-pitaya-notes/issues/1088>
    - **Used for:** the author's remarks on the TRX-Duo board: reports
      that the boards are unreliable, and that the processor can hang if
      the ADC clock stops (a risk noted in the plan).
    - **Cited in:** `trx_duo_usb_recording.md`, "Sources".
16. F. Venturi, fork of `red-pitaya-notes`, branch `TRX-duo`.
    <https://github.com/fventuri/red-pitaya-notes>. The plan gives the
    address only; the author's name is from the account name.
    - **Used for:** the image actually found on the board's SD card
      (files dated 2026-08-03), and the comparison of its `rx.tcl` with
      the release the plan was written against.
    - **Cited in:** `trx_duo_usb_recording.md`, the section on the image
      found on the card.

### PlutoSky R2 (station west; "station B" in the plans)

17. OpenSourceSDRLab, `PlutoSky-R2` repository and its Quick Start Guide.
    <https://github.com/OpenSourceSDRLab/PlutoSky-R2>,
    <https://github.com/OpenSourceSDRLab/PlutoSky-R2/blob/main/docs/Quick-Start-Guide.md>
    - **Used for:** the board's schematic, factory SD and QSPI images,
      the source changes of the v0.38 firmware port, and bare-metal
      Vivado projects.
    - **Cited in:** `pluto_fpga_ddc.md`, "Open-source material found"
      and "Sources".
18. M. Van Damme, `plutosky-r2-fpga-devkit`, and its page on adding FPGA
    logic. <https://github.com/matsvandamme/plutosky-r2-fpga-devkit>,
    <https://matsvandamme.github.io/plutosky-r2-fpga-devkit/build/add-fpga-logic/>.
    The author's name is from the account name.
    - **Used for:** a scripted build of the R2's FPGA design, SD-card
      boot files and a simulation step: the proposed base for the
      down-converter.
    - **Cited in:** `pluto_fpga_ddc.md`, the same two sections.
19. F5OEO, `tezuka_fw` and `maia-sdr`.
    <https://github.com/F5OEO/tezuka_fw>,
    <https://github.com/F5OEO/maia-sdr>
    - **Used for:** maintained firmware that names the R2 and accepts a
      prebuilt FPGA design: an alternative base.
    - **Cited in:** `pluto_fpga_ddc.md`, the same two sections.
20. Analog Devices, `hdl` repository: the library, `axi_adc_decimate`,
    the Pluto project, and the guide to creating a new IP core.
    <https://github.com/analogdevicesinc/hdl/tree/main/library>,
    <https://analogdevicesinc.github.io/hdl/library/axi_adc_decimate/index.html>,
    <https://github.com/analogdevicesinc/hdl/tree/main/projects/pluto>,
    <https://analogdevicesinc.github.io/hdl/user_guide/ip_cores/creating_new_ip/index.html>
    - **Used for:** a Verilog 6-section CIC with a compensation FIR for
      12-bit converters, already in the tree the R2 design is built
      from; the stock Pluto design; and how to package new logic.
    - **Cited in:** `pluto_fpga_ddc.md`, the same two sections.
21. Hermes-Lite 2 gateware, `radio_openhpsdr1`.
    <https://github.com/softerhardware/Hermes-Lite2/tree/master/gateware/rtl/radio_openhpsdr1>
    - **Used for:** a Verilog receiver for a 12-bit input (CORDIC mixer,
      CIC, variable CIC, FIR), as a model.
    - **Cited in:** `pluto_fpga_ddc.md`, the same two sections.
22. `plutoSDR_FPGA_channelizer`.
    <https://github.com/whymusticode/plutoSDR_FPGA_channelizer>
    - **Used for:** a worked example of the insertion the plan needs, on
      the stock Pluto: logic and a bypass in front of the existing DMA, a
      register block, and a bit-exact Python model.
    - **Cited in:** `pluto_fpga_ddc.md`, the same two sections.
23. Maia SDR: the `maia-sdr` repository (`maia-hdl`), and D. Estévez,
    "Maia SDR DDC," blog post. <https://github.com/maia-sdr/maia-sdr>,
    <https://github.com/maia-sdr/maia-sdr/tree/main/maia-hdl>,
    <https://destevez.net/?p=17969>. The plan gives the post's address
    and a label; the author's name is from the site's name.
    - **Used for:** one down-converter written in Amaranth, as a design
      to compare with.
    - **Cited in:** `pluto_fpga_ddc.md`, the same two sections.

## 5. Vendor pages

24. OpenSourceSDRLab, TRX-Duo product page.
    <https://opensourcesdrlab.com/products/trx-duo-compatible-with-red-pitaya-sdr-dual-16bit-adc-zynq7010>
    - **Used for:** the board's description; on the USB port it says
      only "Type-C USB 2.0 (power supply, USB host and client)".
    - **Cited in:** `trx_duo_usb_recording.md`, "Sources".

## 6. Project documents

25. `reports/SUMMARY_REPORT.tex` (and `.pdf`), in this repository.
    - **Used for:** the source of the reflection-height plan. Section 7:
      the vertical wave number $k_z = \omega\tau_{12} / \Delta h$.
      Section 8: virtual height from the second ticks. Section 9:
      virtual height from elevation. Section 10: the error budget and
      its table. Section 11: WWV on 20 MHz. Section 14: the difference
      in virtual height between the ordinary and extraordinary rays.
      Sections 7.2 and 7.3 (dispersion relation, neutral wind) are named
      as outside the plan.
    - **Cited in:** `reflection_height_and_band_lag.md`, throughout.
26. `profile_err.py`, at the repository root.
    - **Used for:** the layer model and the three fitting methods behind
      the report's error budget; ported to `wwvdsp/iono/profile.py`.
    - **Cited in:** `reflection_height_and_band_lag.md`, Sections 1.5 and
      1.6.

## 7. Sources found for results the plans use without one

Found on 2026-12-07 at the user's request. The plans do not cite these
yet. All four are for `reflection_height_and_band_lag.md` (Sections 1.1,
1.4 and 1.5) and for `wwvdsp/iono/`.

27. K. Davies, *Ionospheric Radio Propagation*, National Bureau of
    Standards Monograph 80, issued April 1, 1965.
    <https://nvlpubs.nist.gov/nistpubs/Legacy/MONO/nbsmonograph80.pdf>.
    Read directly (the sections below).
    - **Used for:** one textbook statement of all three results, with
      their limits:
      - Section 4.2.1.1, the "secant law", p. 160, eq. (4.2):
        $f = f_v \sec\phi_0$.
      - Section 4.2.1.2, Breit and Tuve's theorem, p. 161, eq. (4.3): the
        group path between transmitter and receiver is the length of the
        equivalent triangle, $P' = TA + AR$; "the true height of
        reflection ... is always less than the equivalent height".
      - Section 4.2.1.3, Martyn's (equivalent path) theorem, p. 162,
        eq. (4.6): "the virtual height of reflection of an obliquely
        incident wave is the same as that of the equivalent vertical
        wave."
      - Sections 1.4.3 and 1.4.4, the Chapman layer, pp. 13 to 18. With
        reduced height $z$ and solar zenith angle $\chi$: eq. (1.32),
        $N = N_0 \exp \tfrac{1}{2}\{1 - z - \sec\chi\, e^{-z}\}$ when
        electrons are lost by recombination ($q = \alpha N^2$); eq.
        (1.36), $N = N' \exp\{1 - z - \sec\chi\, e^{-z}\}$ when they are
        lost by attachment ($q = \beta N$).
      - Section 4.3.2, curved ionosphere, p. 169: the equivalence
        theorems break down for a curved layer, and the secant law is
        amended to $f = k f_v \sec\phi_0$, eq. (4.16), with $k$ from 1.0
        to about 1.2 depending on distance and height.
28. G. Breit and M. A. Tuve, "A test of the existence of the conducting
    layer," *Physical Review* 28(3), 554–575, 1926.
    doi:10.1103/PhysRev.28.554. Checked against the Crossref record; the
    paper itself was not read.
    - **Used for:** the original of the Breit–Tuve theorem (Davies's
      reference for it).
29. D. F. Martyn, "The propagation of medium radio waves in the
    ionosphere," *Proceedings of the Physical Society* 47(2), 323–339,
    1935. doi:10.1088/0959-5309/47/2/311. Checked against the Crossref
    record; the paper itself was not read.
    - **Used for:** the original of Martyn's equivalent path theorem
      (Davies's reference for it). The same paper has a second,
      different "Martyn's theorem" on absorption, which the plans do not
      use.
30. S. Chapman, "The absorption and dissociative or ionizing effect of
    monochromatic radiation in an atmosphere on a rotating earth,"
    *Proceedings of the Physical Society* 43(1), 26–45, 1931.
    doi:10.1088/0959-5309/43/1/305. Checked against the Crossref record;
    the paper itself was not read.
    - **Used for:** the original of the Chapman layer (Davies's
      reference for it).

A newer textbook by the same author exists: K. Davies, *Ionospheric
Radio*, Peter Peregrinus for the IEE (Electromagnetic Waves Series 31),
1990, ISBN 0-86341-186-X. Its publication details were checked; its
contents were not seen, so no sections are given.

Two things the sources say that bear on the code:

- **The layer shape in the code is the attachment form, eq. (1.36), not
  the recombination form.** `profile_err.py` and `wwvdsp/iono/profile.py`
  take the plasma frequency squared, which is proportional to $N$, as
  $f_o^2 \exp(1 - z - e^{-z})$. That is eq. (1.36). The script's comment
  calls it "alpha-Chapman", which is the usual name for eq. (1.32), with
  the factor $\tfrac12$; eq. (1.36) is usually called "beta-Chapman".
  Davies does not use either name: the names are from a NOAA ray-tracing
  routine found by search (exponent factor 0.5 for alpha, 1.0 for beta),
  not from a textbook I read. The equations themselves were read off the
  page image (p. 17). The two
  are not the same shape for the same scale height: near the peak the
  code's layer is as thick as an alpha-Chapman layer of scale height
  $H / \sqrt{2}$. This matters when a scale height is taken from an
  ionosonde's fitted profile. The code is unchanged.
- **Martyn's theorem is exact only for a flat layer.** The code applies
  it with the curved-Earth incidence angle at the virtual height. Davies
  gives a correction factor $k$ of 1.0 to about 1.2 on the secant law for
  a curved layer; what it is for this path was not worked out.

## 8. Still used without a source

| What | Where | What it is used for |
|---|---|---|
| Si5351 duty cycle, 45 to 55 % | `tx_lpf.md` | Level of the even harmonics the low-pass filters must remove (a datasheet figure, not cited) |
| T37-6 core, $A_L = 3.0$ nH per turn squared | `tx_lpf.md` | Turns for the filter inductors (a manufacturer's figure, not cited) |
| Rectangular BPSK, 99 % bandwidth of 20.6 times the chip rate | `reference_link.md` | The chip rate allowed under the 2.8 kHz limit |
