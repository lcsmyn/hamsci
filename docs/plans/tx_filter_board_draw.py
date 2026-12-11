"""Draw the transmit filter board's schematic (tx_filter_board.md) with schemdraw.

    uv run --with schemdraw --with matplotlib python docs/plans/tx_filter_board_draw.py

Writes tx_filter_board.svg and tx_filter_board.pdf next to this file.
"""

import pathlib

import schemdraw
import schemdraw.elements as elm

HERE = pathlib.Path(__file__).parent

# (title, input labels, series resistors, transformer, inductors, capacitors, inductor values, capacitor value, star resistor)
BRANCHES = (
    ("30 m, 10.125 MHz", ("J1-1  XOR 1Y", "J1-2  XOR 2Y"), ("R1", "R2"), "T1",
     ("L1", "L2", "L3", "L4"), ("C1", "C2", "C3"),
     ("0.87 µH\n17 t T37-6", "1.88 µH\n25 t T37-6", "1.88 µH\n25 t T37-6", "0.87 µH\n17 t T37-6"), "330 pF", "R5"),
    ("15 m, 21.125 MHz", ("J2-1  XOR 3Y", "J2-2  XOR 4Y"), ("R3", "R4"), "T2",
     ("L5", "L6", "L7", "L8"), ("C4", "C5", "C6"),
     ("0.43 µH\n12 t T37-6", "0.87 µH\n17 t T37-6", "0.87 µH\n17 t T37-6", "0.43 µH\n12 t T37-6"), "150 pF", "R6"),
)


def branch(d, y, spec):
    """One beacon's chain from the twisted pair to the far end of its star resistor. Returns that point."""
    title, inputs, rs, tname, ls, cs, lvals, cval, rstar = spec
    t = d.add(elm.Transformer(t1=6, t2=3, core=True).at((5.2, y)).anchor("p1"))
    d.add(elm.Label().at((t.p1[0] + 0.75, y + 0.9)).label("%s  2:1\nFT37-43, 6 trifilar turns" % tname, fontsize=10))
    for anchor, rname, text in ((t.p1, rs[0], inputs[0]), (t.p2, rs[1], inputs[1])):
        r = d.add(elm.Resistor().at(anchor).left().label("%s\n82 Ω" % rname, fontsize=10))
        d.add(elm.Line().at(r.end).left().length(0.6))
        d.add(elm.Dot(open=True).label(text, loc="left", fontsize=10))
    d.add(elm.Label().at((0.2, y + 1.0)).label(title, fontsize=13, halign="left"))
    # secondary: s1 to the filter, s2 to ground
    d.add(elm.Ground().at(t.s2))
    p = d.add(elm.Line().at(t.s1).right().length(0.4)).end
    for k in range(4):
        ind = d.add(elm.Inductor2(loops=4).at(p).right().label("%s\n%s" % (ls[k], lvals[k]), fontsize=10))
        p = ind.end
        if k < 3:
            d.add(elm.Dot().at(p))
            d.add(elm.Capacitor().at(p).down().length(1.8).label("%s\n%s" % (cs[k], cval), loc="bottom", fontsize=10))
            d.add(elm.Ground())
            p = d.add(elm.Line().at(p).right().length(0.5)).end
    r = d.add(elm.Resistor().at(p).right().label("%s\n18 Ω" % rstar, fontsize=10))
    return r.end


def main():
    with schemdraw.Drawing(show=False) as d:
        d.config(unit=2.4, fontsize=11)
        a = branch(d, 0.0, BRANCHES[0])
        b = branch(d, -6.5, BRANCHES[1])
        # star point halfway between the branches
        xs = a[0] + 0.8
        ym = (a[1] + b[1]) / 2
        d.add(elm.Line().at(a).to((xs, a[1])))
        d.add(elm.Line().to((xs, ym)))
        d.add(elm.Line().at(b).to((xs, b[1])))
        d.add(elm.Line().to((xs, ym)))
        d.add(elm.Dot().at((xs, ym)))
        r7 = d.add(elm.Resistor().at((xs, ym)).right().label("R7\n18 Ω", fontsize=10))
        d.add(elm.Dot(open=True).at(r7.end))
        jp = d.add(elm.Line().at(r7.end).right().length(1.2).linestyle("--").label("JP1\ntest link\n(50 Ω point)", fontsize=10))
        d.add(elm.Dot(open=True).at(jp.end))
        n1 = d.add(elm.Line().at(jp.end).right().length(0.6)).end
        d.add(elm.Dot().at(n1))
        # antenna network: L9 in parallel with C7 (variable) and C8 (fixed, only if needed)
        l9 = d.add(elm.Inductor2(loops=4).at(n1).right().length(3.0).label("L9  2.3 µH\n24 t T50-6", loc="bottom", fontsize=10))
        n2 = l9.end
        d.add(elm.Dot().at(n2))
        d.add(elm.Line().at(n1).up().length(1.7))
        d.add(elm.CapacitorVar().right().length(3.0).label("C7  air variable\nabout 70 pF (40 to 110 pF)", fontsize=10))
        d.add(elm.Line().down().length(1.7))
        d.add(elm.Line().at(n2).right().length(1.0))
        d.add(elm.Dot(open=True).label("J3  ANT", loc="bottom", fontsize=10))
        d.add(elm.Line().right().length(0.8))
        d.add(elm.Antenna().label("4.2 m vertical wire", loc="right", fontsize=10))
        # radials
        gx = n2[0] + 1.0
        d.add(elm.Dot(open=True).at((gx, ym - 2.6)).label("J4  GND", loc="top", fontsize=10))
        d.add(elm.Line().at((gx, ym - 2.6)).right().length(0.8))
        d.add(elm.Line().down().length(0.5))
        d.add(elm.Ground().label("3 or 4 radials", loc="right", fontsize=10))
        d.add(elm.Line().at((gx, ym - 2.6)).left().length(1.0))
        d.add(elm.Line().down().length(0.5))
        d.add(elm.Ground().label("board ground", loc="left", fontsize=10))
        d.add(elm.Label().at((0.2, 2.6)).label(
            "Transmit filter board (2026-12-06).  Twisted pairs under 5 cm, no ground wire to the transmit board.  "
            "All capacitors C0G.", fontsize=12, halign="left"))
        d.save(str(HERE / "tx_filter_board.svg"))
        d.save(str(HERE / "tx_filter_board.pdf"))


if __name__ == "__main__":
    main()
