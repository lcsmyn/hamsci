"""One-hop geometry on a sphere, against the report's figures (Sections 8, 9)."""

import numpy as np
import pytest

from wwvdsp.iono import C_KM_S, R_EARTH_KM, WWV_LAT_LON, Path, bearing_deg, great_circle_km, midpoint

RX = (37.6, -122.1)                     # the Bay Area, as in profile_err.py
PATH = Path.between(WWV_LAT_LON, RX)


def test_the_path_from_wwv():
    assert PATH.range_km == pytest.approx(1508.0, abs=0.5)
    assert PATH.midpoint == pytest.approx((39.5, -113.8), abs=0.06)
    assert PATH.phi == pytest.approx(0.118, abs=5e-4)
    assert 255 < PATH.bearing_deg < 270                       # a little south of west
    # Point Arguello is 790 km from the midpoint (report, Section 10).
    assert great_circle_km(34.8, -120.5, *PATH.midpoint) == pytest.approx(790, abs=5)


def test_places():
    assert great_circle_km(0, 0, 0, 90) == pytest.approx(np.pi / 2 * R_EARTH_KM)
    assert great_circle_km(10, 20, 10, 20) == 0
    assert great_circle_km(*WWV_LAT_LON, *RX) == pytest.approx(great_circle_km(*RX, *WWV_LAT_LON))
    assert midpoint(0, 10, 0, 50) == pytest.approx((0, 30))
    assert midpoint(0, 170, 0, -170) == pytest.approx((0, -180))
    assert bearing_deg(0, 0, 10, 0) == pytest.approx(0) and bearing_deg(0, 0, 0, 10) == pytest.approx(90)
    assert bearing_deg(0, 0, -10, 0) == pytest.approx(180) and bearing_deg(0, 0, 0, -10) == pytest.approx(270)
    # The midpoint is as far from one end as from the other.
    m = midpoint(*WWV_LAT_LON, *RX)
    assert great_circle_km(*WWV_LAT_LON, *m) == pytest.approx(great_circle_km(*m, *RX))


def test_group_path_and_back():
    h = np.array([90.0, 110.0, 250.0, 303.0, 500.0])
    p = PATH.group_path_km(h)
    np.testing.assert_allclose(PATH.virtual_height_from_group_path_km(p), h, atol=1e-9)
    assert (np.diff(p) > 0).all() and p[0] > PATH.range_km - 5
    np.testing.assert_allclose(PATH.group_delay_s(h), p / C_KM_S)
    assert PATH.group_delay_s(250.0) == pytest.approx(5.39e-3, rel=2e-3)
    assert np.isnan(PATH.virtual_height_from_group_path_km(1400.0))        # shorter than the chord
    # The surface drops 44 km below the tangent plane over half the range.
    assert R_EARTH_KM * (1 - np.cos(PATH.phi)) == pytest.approx(44.6, abs=0.1)


def test_height_per_group_path():
    """On the sphere 1.37 km of virtual height per km of group path at
    250 km. The report's 1.6 is its flat-Earth form, which leaves out the
    44 km by which the mirror stands higher above the chord."""
    for h in (200.0, 250.0, 300.0):
        numeric = 2e-3 / (PATH.group_path_km(h + 1e-3) - PATH.group_path_km(h - 1e-3))
        assert PATH.dh_dgroup_path(h) == pytest.approx(numeric, rel=1e-6)
    assert PATH.dh_dgroup_path(250.0) == pytest.approx(1.37, abs=0.005)
    assert PATH.dh_dgroup_path(300.0) == pytest.approx(1.20, abs=0.005)
    assert np.sqrt(750.0**2 + 250.0**2) / 500.0 == pytest.approx(1.58, abs=0.005)     # the flat form
    # So a microsecond is 0.41 km of virtual height at 250 km (the report: 0.48).
    assert PATH.dh_dgroup_path(250.0) * C_KM_S * 1e-6 == pytest.approx(0.411, abs=0.002)


def test_a_short_path_is_flat():
    short = Path(20.0)
    # To the 8 m by which the surface drops over 10 km, counted twice.
    assert short.group_path_km(250.0) == pytest.approx(2 * np.hypot(10.0, 250.0), abs=0.02)
    # The horizon at an end is tilted by phi against the one at the midpoint.
    flat = np.degrees(np.arctan2(250.0, 10.0))
    assert short.elevation_deg(250.0) == pytest.approx(flat - np.degrees(short.phi), abs=0.01)
    assert short.cos_incidence(250.0) == pytest.approx(250.0 / np.hypot(10.0, 250.0), rel=1e-4)


def test_elevation():
    assert PATH.elevation_deg(250.0) == pytest.approx(14.6, abs=0.05)
    assert PATH.virtual_height_from_elevation_km(18.0) == pytest.approx(303, abs=0.5)
    e = np.array([2.0, 14.6, 18.0, 40.0])
    np.testing.assert_allclose(PATH.elevation_deg(PATH.virtual_height_from_elevation_km(e)), e, atol=1e-9)
    assert PATH.dh_delevation(14.6) == pytest.approx(15, abs=0.3)                      # km per degree
    numeric = PATH.virtual_height_from_elevation_km(14.61) - PATH.virtual_height_from_elevation_km(14.59)
    assert PATH.dh_delevation(14.6) == pytest.approx(numeric / 0.02, rel=1e-4)
    assert np.isnan(PATH.virtual_height_from_elevation_km(89.0))                       # never comes down
    assert PATH.elevation_deg(10.0) < 0                                                # below the horizon


def test_incidence():
    h = np.array([100.0, 250.0, 400.0])
    # Elevation, incidence and half the central angle make a right angle.
    np.testing.assert_allclose(PATH.incidence_deg(h) + PATH.elevation_deg(h) + np.degrees(PATH.phi), 90.0, atol=1e-9)
    np.testing.assert_allclose(np.cos(np.radians(PATH.incidence_deg(h))), PATH.cos_incidence(h))
    assert (np.diff(PATH.cos_incidence(h)) > 0).all()        # a higher mirror, a steeper ray
    assert PATH.cos_incidence(250.0) == pytest.approx(0.3646, abs=1e-4)


def test_arguments():
    for bad in (0.0, -5.0, 25000.0):
        with pytest.raises(ValueError):
            Path(bad)
    assert Path(1508.0).midpoint is None and Path(1508.0).bearing_deg is None
