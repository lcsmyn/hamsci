"""One-hop geometry on a spherical Earth (SUMMARY_REPORT, Sections 8 and 9).

A ray from transmitter to receiver that reflects once above the path's
midpoint is, by the Breit-Tuve theorem, as long in group path as a straight
ray to a mirror at the virtual height h'. Everything here is that triangle:
Earth's centre, one end of the path, the mirror point. With Earth radius R,
ground range D and half the central angle phi = D / 2R,

    P' = 2 sqrt(R^2 + (R + h')^2 - 2 R (R + h') cos(phi))
    R + h' = R cos(eps) / cos(eps + phi)

P' the group path and eps the elevation at either end. The Earth is taken
as a sphere (the surface drops 44 km below the tangent plane over 750 km,
so a flat Earth will not do).

Units: km and degrees throughout; ``group_delay_s`` in seconds.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

R_EARTH_KM = 6371.0
C_KM_S = 299792.458

WWV_LAT_LON = (40.68, -105.04)
"""WWV, Fort Collins: latitude and longitude, degrees (as in ``profile_err.py``)."""


def great_circle_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distance along the surface between two points, degrees in, km out."""
    p1, l1, p2, l2 = np.radians([lat1, lon1, lat2, lon2])
    # Haversine: accurate for short distances as well.
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin((l2 - l1) / 2) ** 2
    return float(2 * R_EARTH_KM * np.arcsin(np.sqrt(a)))


def midpoint(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
    """Latitude and longitude, degrees, halfway along the great circle."""
    p1, l1, p2, l2 = np.radians([lat1, lon1, lat2, lon2])
    bx, by = np.cos(p2) * np.cos(l2 - l1), np.cos(p2) * np.sin(l2 - l1)
    pm = np.arctan2(np.sin(p1) + np.sin(p2), np.hypot(np.cos(p1) + bx, by))
    lm = l1 + np.arctan2(by, np.cos(p1) + bx)
    return float(np.degrees(pm)), float((np.degrees(lm) + 180) % 360 - 180)


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Direction of the second point seen from the first, degrees clockwise
    from north."""
    p1, l1, p2, l2 = np.radians([lat1, lon1, lat2, lon2])
    y = np.sin(l2 - l1) * np.cos(p2)
    x = np.cos(p1) * np.sin(p2) - np.sin(p1) * np.cos(p2) * np.cos(l2 - l1)
    return float(np.degrees(np.arctan2(y, x)) % 360)


@dataclass(frozen=True)
class Path:
    """A one-hop path of a given ground range.

    The methods take and return numbers or arrays. Heights are virtual
    heights above the surface at the midpoint, km.
    """

    range_km: float
    """Ground range D between the ends."""
    midpoint: tuple[float, float] | None = None
    """Latitude and longitude of the midpoint, degrees, if made from two
    places."""
    bearing_deg: float | None = None
    """Direction of the receiver seen from the transmitter, if made from
    two places."""

    def __post_init__(self):
        if not 0 < self.range_km < np.pi * R_EARTH_KM:
            raise ValueError("range_km must be positive and less than half way round")

    @classmethod
    def between(cls, tx: tuple[float, float], rx: tuple[float, float]) -> "Path":
        """The path from ``tx`` to ``rx``, each (latitude, longitude) in degrees."""
        return cls(great_circle_km(*tx, *rx), midpoint(*tx, *rx), bearing_deg(*tx, *rx))

    @property
    def phi(self) -> float:
        """Half the central angle, rad."""
        return self.range_km / (2 * R_EARTH_KM)

    # -- group path ------------------------------------------------------------------

    def group_path_km(self, h_virtual_km):
        """P' for a mirror at this virtual height."""
        r = R_EARTH_KM + np.asarray(h_virtual_km, dtype=np.float64)
        return 2 * np.sqrt(R_EARTH_KM**2 + r**2 - 2 * R_EARTH_KM * r * np.cos(self.phi))

    def group_delay_s(self, h_virtual_km):
        """P' / c."""
        return self.group_path_km(h_virtual_km) / C_KM_S

    def virtual_height_from_group_path_km(self, group_path_km):
        """The inverse of ``group_path_km``; NaN for a path shorter than the
        straight line to the horizon allows."""
        half = np.asarray(group_path_km, dtype=np.float64) / 2
        with np.errstate(invalid="ignore"):
            root = np.sqrt(half**2 - (R_EARTH_KM * np.sin(self.phi)) ** 2)
        return R_EARTH_KM * np.cos(self.phi) + root - R_EARTH_KM

    def dh_dgroup_path(self, h_virtual_km):
        """dh'/dP': km of virtual height per km of group path."""
        r = R_EARTH_KM + np.asarray(h_virtual_km, dtype=np.float64)
        return self.group_path_km(h_virtual_km) / 2 / (2 * (r - R_EARTH_KM * np.cos(self.phi)))

    # -- angles ----------------------------------------------------------------------

    def cos_incidence(self, h_virtual_km):
        """Cosine of the angle between the ray and the vertical at the
        mirror point: the factor of the secant law, f_vertical = f cos(i)."""
        half = self.group_path_km(h_virtual_km) / 2
        return np.sqrt(1 - (R_EARTH_KM * np.sin(self.phi) / half) ** 2)

    def incidence_deg(self, h_virtual_km):
        return np.degrees(np.arccos(self.cos_incidence(h_virtual_km)))

    def elevation_deg(self, h_virtual_km):
        """Elevation of the ray at either end; negative if the mirror is
        below the horizon."""
        r = R_EARTH_KM + np.asarray(h_virtual_km, dtype=np.float64)
        return np.degrees(np.arctan2(r * np.cos(self.phi) - R_EARTH_KM, r * np.sin(self.phi)))

    def virtual_height_from_elevation_km(self, elevation_deg):
        """The inverse of ``elevation_deg``; NaN where the ray never comes
        down (elevation + phi of 90 degrees or more)."""
        e = np.radians(np.asarray(elevation_deg, dtype=np.float64))
        c = np.cos(e + self.phi)
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.where(c > 0, R_EARTH_KM * np.cos(e) / c - R_EARTH_KM, np.nan)

    def dh_delevation(self, elevation_deg):
        """dh'/d(elevation): km of virtual height per degree."""
        e = np.radians(np.asarray(elevation_deg, dtype=np.float64))
        return np.radians(1.0) * R_EARTH_KM * np.sin(self.phi) / np.cos(e + self.phi) ** 2
