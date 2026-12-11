"""Layer model and what a frequency does in it (SUMMARY_REPORT, Section 10).

Ported from ``profile_err.py``, the same physics:

- The plasma frequency squared is a sum of Chapman layers, each
  fo^2 exp(1 - z - exp(-z)) with z = (h - hm) / H: F2, an E layer by day,
  and an optional F1 ledge. Since the plasma frequency squared goes as
  the electron density, this is the attachment form of the layer (Davies
  1965, eq. 1.36; a "beta-Chapman" layer), not the recombination form
  with a factor 1/2 in the exponent (eq. 1.32, "alpha-Chapman"), which
  is what the script's comment names. For the same H it is thinner: near
  the peak, as an alpha-Chapman layer of scale height H / sqrt(2). E and F1 have fixed heights and
  thicknesses; F2's critical frequency, peak height and scale height are
  the three numbers a fit adjusts.
- No magnetic field: one refractive index, mu^2 = 1 - fp^2 / f^2, and the
  group index 1 / mu. Ordinary and extraordinary rays are not told apart.
- Vertical incidence: a frequency reflects at the lowest height where the
  plasma frequency reaches it (``reflection_height``). Its virtual height
  is the integral of the group index up to there (``virtual_height``).
- Oblique, over a ``Path``: by Martyn's theorem a frequency f at incidence
  angle i behaves as the vertical frequency f cos(i), with the same true
  and virtual heights. The angle depends on the virtual height through
  the curved-Earth triangle of ``geometry``, so the two are solved
  together (``oblique``). Layers are taken as flat and the same along the
  path. The theorem is exact only for a flat layer; for a curved one
  Davies (1965, Section 4.3.2) corrects the secant law by a factor of 1.0
  to about 1.2, which is not applied here.

Sources: K. Davies, Ionospheric Radio Propagation, NBS Monograph 80
(1965), Sections 1.4.3 and 1.4.4 (Chapman layer), 4.2.1.1 to 4.2.1.3
(secant law, Breit and Tuve's theorem, Martyn's equivalent path theorem);
see ``docs/plans/references.md``.

Differences from the script: nothing runs at import, there is no random
generator, the profile is a ``Profile``, and the integral uses a fixed
Gauss-Legendre rule in place of an adaptive one (the same value to about
a metre away from a layer's critical frequency; see ``virtual_height``).
The oblique equation is solved to a tighter tolerance, by a secant step
once the script's damped iteration is close, so that a fit can take
derivatives of the result.

Units: MHz and km.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np
from scipy.optimize import brentq, minimize_scalar

from .geometry import C_KM_S, Path

LAYERS = ("E", "F1", "F2")


@dataclass(frozen=True)
class Profile:
    fo_f2_mhz: float
    """Critical frequency of the F2 layer on its own."""
    hm_f2_km: float
    """Height of the F2 peak."""
    scale_f2_km: float
    """Chapman scale height H of F2."""
    fo_e_mhz: float = 0.0
    """Critical frequency of the E layer; 0 for none (night)."""
    fo_f1_mhz: float = 0.0
    """Critical frequency of the F1 ledge; 0 for none."""
    hm_e_km: float = 110.0
    scale_e_km: float = 10.0
    hm_f1_km: float = 190.0
    scale_f1_km: float = 30.0
    base_km: float = 60.0
    """Below this the path is free space."""

    def __post_init__(self):
        if not (self.fo_f2_mhz > 0 and self.scale_f2_km > 0 and self.hm_f2_km > self.base_km):
            raise ValueError("bad F2 layer")
        if self.fo_e_mhz < 0 or self.fo_f1_mhz < 0 or not (self.scale_e_km > 0 and self.scale_f1_km > 0):
            raise ValueError("bad E or F1 layer")

    def replace(self, **changes) -> "Profile":
        return replace(self, **changes)

    def _terms(self, h_km):
        """Each layer's plasma frequency squared at ``h_km``: E, F1, F2."""
        h = np.asarray(h_km, dtype=np.float64)

        def chapman(fo, hm, scale):
            z = (h - hm) / scale
            return fo**2 * np.exp(1 - z - np.exp(-z))

        return (chapman(self.fo_e_mhz, self.hm_e_km, self.scale_e_km),
                chapman(self.fo_f1_mhz, self.hm_f1_km, self.scale_f1_km),
                chapman(self.fo_f2_mhz, self.hm_f2_km, self.scale_f2_km))

    def plasma_frequency_sq(self, h_km):
        """Plasma frequency squared, MHz^2, at a height or heights."""
        e, f1, f2 = self._terms(h_km)
        return e + f1 + f2

    def layer_at(self, h_km: float) -> str:
        """The layer that contributes most at this height: "E", "F1" or "F2"."""
        return LAYERS[int(np.argmax([float(t) for t in self._terms(h_km)]))]

    def _grid(self) -> np.ndarray:
        peaks = [h for h, fo in ((self.hm_e_km, self.fo_e_mhz), (self.hm_f1_km, self.fo_f1_mhz)) if fo > 0]
        return np.unique(np.concatenate([np.linspace(self.base_km, self.hm_f2_km, 800),
                                         [h for h in peaks if self.base_km < h < self.hm_f2_km]]))

    @property
    def critical_mhz(self) -> float:
        """Highest frequency reflected at vertical incidence: the largest
        plasma frequency up to the F2 peak (a little above ``fo_f2_mhz``
        when other layers add to it there)."""
        return float(np.sqrt(self.plasma_frequency_sq(self._grid()).max()))


NOMINAL_DAY = Profile(8.0, 250.0, 45.0, fo_e_mhz=3.0)
"""The report's nominal daytime profile."""
NOMINAL_NIGHT = Profile(5.5, 300.0, 55.0)
"""The report's nominal night profile."""


# -- vertical incidence -----------------------------------------------------------------


def reflection_height(f_mhz: float, profile: Profile) -> float:
    """True height, km, at which a vertical ray of this frequency reflects:
    the lowest height, up to the F2 peak, where the plasma frequency equals
    it. NaN if it goes through the layer, or would reflect at the base."""
    grid = profile._grid()
    above = profile.plasma_frequency_sq(grid) - f_mhz**2 > 0
    i = int(np.argmax(above))
    if not above[i] or i == 0:
        return float("nan")
    return float(brentq(lambda h: float(profile.plasma_frequency_sq(h)) - f_mhz**2, grid[i - 1], grid[i],
                        xtol=1e-10))


_PANELS, _ORDER = 24, 16
_NODES, _WEIGHTS = np.polynomial.legendre.leggauss(_ORDER)
_NODES = ((np.arange(_PANELS)[:, None] + 0.5 * (_NODES + 1)) / _PANELS).ravel()      # on (0, 1)
_WEIGHTS = np.tile(0.5 * _WEIGHTS / _PANELS, _PANELS)


def virtual_height(f_mhz: float, profile: Profile, reflection_km: float | None = None) -> float:
    """Virtual height, km, of a vertical ray of this frequency:

        h' = base + integral from base to h_r of dh / sqrt(1 - fp^2(h) / f^2)

    NaN if it does not reflect. The integrand is infinite at h_r; with
    h = h_r - s^2 it is finite, and the integral over s is taken with a
    fixed Gauss-Legendre rule (24 panels of 16 points). Against an adaptive
    rule that agrees to about a metre, except within a few parts in a
    thousand of a layer's critical frequency, where the virtual height
    itself goes to infinity (see the tests).

    ``reflection_km``: the reflection height, if already known.
    """
    hr = reflection_height(f_mhz, profile) if reflection_km is None else reflection_km
    if not np.isfinite(hr):
        return float("nan")
    top = np.sqrt(hr - profile.base_km)
    s = top * _NODES
    mu_sq = 1 - profile.plasma_frequency_sq(hr - s * s) / f_mhz**2
    return float(profile.base_km + top * np.sum(_WEIGHTS * 2 * s / np.sqrt(np.maximum(mu_sq, 1e-12))))


# -- oblique incidence ------------------------------------------------------------------


@dataclass(frozen=True)
class Oblique:
    """One frequency over one path. Every number is NaN (and ``layer``
    empty) if no reflection was found."""

    f_mhz: float
    virtual_height_km: float
    """h': height of the equivalent mirror."""
    reflection_height_km: float
    """h_r: true height of reflection."""
    group_path_km: float
    """P'."""
    group_delay_s: float
    """P' / c: what a tick's arrival time measures, up to constants."""
    vertical_mhz: float
    """The equivalent vertical frequency, f cos(i)."""
    elevation_deg: float
    layer: str
    """The layer the reflection is in: "E", "F1", "F2"."""

    @property
    def reflects(self) -> bool:
        return bool(np.isfinite(self.virtual_height_km))


def _none(f_mhz: float) -> Oblique:
    nan = float("nan")
    return Oblique(float(f_mhz), nan, nan, nan, nan, nan, nan, "")


def oblique(f_mhz: float, profile: Profile, path: Path, *, start_km: float = 250.0, tol_km: float = 1e-7,
            max_iter: int = 200) -> Oblique:
    """Where and how high a frequency reflects on a one-hop path.

    Solves h' = virtual_height(f cos i(h')) for h', i being the incidence
    angle of the path's triangle for a mirror at h'.

    The equation can have several solutions: one in the E layer by day,
    the ordinary (low) ray in F2, and near the maximum usable frequency
    the high (Pedersen) ray. The one returned is the one the iteration
    reaches from ``start_km``: from the default, the low ray in the F
    region in every case of the report. A start of about 100 finds the
    E-layer solution where there is one.

    If the frequency goes through the layer at the starting height, lower
    starts are tried (a lower mirror means a lower vertical frequency).
    NaN if none reflects or the iteration does not settle: above the
    maximum usable frequency, in practice.
    """
    if not f_mhz > 0:
        raise ValueError("f_mhz must be positive")

    def vertical(h):
        """Virtual and true height at the vertical frequency for a mirror at h."""
        fv = f_mhz * float(path.cos_incidence(h))
        hr = reflection_height(fv, profile)
        return virtual_height(fv, profile, hr), hr

    h = float(start_km)
    hv, hr = vertical(h)
    while not np.isfinite(hv) and h > profile.base_km + 1:
        h = max(0.9 * h, profile.base_km + 1)
        hv, hr = vertical(h)
    if not np.isfinite(hv):
        return _none(f_mhz)

    # The script's iteration, h <- (h + h'(h)) / 2, until it is within a
    # km; then secant steps on g(h) = h'(h) - h.
    previous = None
    for _ in range(max_iter):
        g = hv - h
        if abs(g) < tol_km:
            break
        if previous is not None and abs(g) < 1.0 and g != previous[1]:
            step = -g * (h - previous[0]) / (g - previous[1])
            if not abs(step) < 5.0:
                step = 0.5 * g
        else:
            step = 0.5 * g
        previous = (h, g)
        h = h + step
        hv, hr = vertical(h)
        if not np.isfinite(hv):
            return _none(f_mhz)
    else:
        return _none(f_mhz)
    group = float(path.group_path_km(h))
    return Oblique(float(f_mhz), h, float(hr), group, group / C_KM_S, f_mhz * float(path.cos_incidence(h)),
                   float(path.elevation_deg(h)), profile.layer_at(hr))


def muf(profile: Profile, path: Path, layer: str = "F2") -> float:
    """Maximum usable frequency of the path for reflection in one layer, MHz.

    Every vertical frequency fv that reflects, at virtual height h'(fv),
    is the equivalent of the oblique frequency fv / cos i(h'(fv)); the
    largest of these over the fv that reflect in ``layer`` is its MUF.
    NaN if nothing reflects in that layer.
    """
    if layer not in LAYERS:
        raise ValueError("layer must be one of " + ", ".join(LAYERS))

    def oblique_mhz(fv):
        hr = reflection_height(fv, profile)
        if not np.isfinite(hr) or profile.layer_at(hr) != layer:
            return float("nan")
        return fv / float(path.cos_incidence(virtual_height(fv, profile, hr)))

    fv = np.linspace(0, profile.critical_mhz, 402)[1:-1]
    f = np.array([oblique_mhz(x) for x in fv])
    if not np.isfinite(f).any():
        return float("nan")
    i = int(np.nanargmax(f))
    lo, hi = fv[max(i - 1, 0)], fv[min(i + 1, fv.size - 1)]
    best = minimize_scalar(lambda x: -np.nan_to_num(oblique_mhz(x), nan=0.0), bounds=(lo, hi), method="bounded",
                           options={"xatol": 1e-9})
    return float(max(f[i], -best.fun))
