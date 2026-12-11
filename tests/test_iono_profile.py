"""The layer model, against the report's figures (Sections 10 and 11)."""

import numpy as np
import pytest
from scipy.integrate import quad

from wwvdsp.iono import (NOMINAL_DAY, NOMINAL_NIGHT, WWV_LAT_LON, Path, Profile, muf, oblique, reflection_height,
                         virtual_height)

PATH = Path.between(WWV_LAT_LON, (37.6, -122.1))


# -- the profile ------------------------------------------------------------------


def test_the_layers():
    day = NOMINAL_DAY
    assert float(day.plasma_frequency_sq(250.0)) == pytest.approx(64.0, rel=1e-3)      # foF2^2 at the peak
    assert float(day.plasma_frequency_sq(110.0)) == pytest.approx(9.0, rel=0.02)       # foE^2, plus F2's foot
    assert day.layer_at(100.0) == "E" and day.layer_at(220.0) == "F2"
    assert day.replace(fo_f1_mhz=4.5).layer_at(185.0) == "F1"
    assert NOMINAL_NIGHT.layer_at(100.0) == "F2"                                       # there is nothing else
    assert day.critical_mhz == pytest.approx(8.0, abs=1e-3)
    assert day.replace(fo_f2_mhz=9.0).fo_f2_mhz == 9.0 and day.fo_f2_mhz == 8.0
    h = np.array([80.0, 150.0, 250.0])
    assert day.plasma_frequency_sq(h).shape == (3,)


# -- vertical incidence -----------------------------------------------------------


def test_reflection_height_is_where_the_plasma_frequency_is_reached():
    for prof, f in ((NOMINAL_DAY, 2.0), (NOMINAL_DAY, 5.0), (NOMINAL_NIGHT, 3.0), (NOMINAL_NIGHT, 5.4)):
        hr = reflection_height(f, prof)
        assert float(prof.plasma_frequency_sq(hr)) == pytest.approx(f**2, rel=1e-9)
        below = np.linspace(prof.base_km, hr - 1e-6, 500)
        assert (prof.plasma_frequency_sq(below) < f**2).all()                          # the lowest such height
    assert reflection_height(2.0, NOMINAL_DAY) < 110 < reflection_height(3.2, NOMINAL_DAY)   # E, then F2
    assert np.isnan(reflection_height(8.5, NOMINAL_DAY))                               # through the layer
    assert np.isnan(virtual_height(8.5, NOMINAL_DAY))
    heights = [reflection_height(f, NOMINAL_NIGHT) for f in np.linspace(1.0, 5.4, 30)]
    assert (np.diff(heights) > 0).all()


def adaptive(f, prof):
    hr = reflection_height(f, prof)
    value, _ = quad(lambda s: 2 * s / np.sqrt(max(1 - float(prof.plasma_frequency_sq(hr - s * s)) / f**2, 1e-12)),
                    0, np.sqrt(hr - prof.base_km), limit=400)
    return prof.base_km + value


def test_virtual_height_against_an_adaptive_integral():
    """The fixed rule against ``quad``, which is what ``profile_err.py``
    uses: within 2 m everywhere tried; the worst is just above the E
    layer's critical frequency, where the virtual height goes to infinity."""
    for prof in (NOMINAL_DAY, NOMINAL_NIGHT, NOMINAL_DAY.replace(fo_f1_mhz=4.0)):
        for f in np.linspace(0.6, 0.995 * prof.critical_mhz, 40):
            if abs(f - prof.fo_e_mhz) < 0.03:
                continue
            assert virtual_height(f, prof) == pytest.approx(adaptive(f, prof), abs=2e-3)
    assert virtual_height(3.006, NOMINAL_DAY) == pytest.approx(adaptive(3.006, NOMINAL_DAY), abs=0.02)


def test_virtual_height_is_above_the_true_height_and_grows_toward_the_critical_frequency():
    for prof in (NOMINAL_DAY, NOMINAL_NIGHT):
        f = np.linspace(0.75 * prof.critical_mhz, 0.999 * prof.critical_mhz, 12)
        hv = np.array([virtual_height(x, prof) for x in f])
        hr = np.array([reflection_height(x, prof) for x in f])
        assert (hv > hr).all() and (np.diff(hv) > 0).all()
        assert hv[-1] > prof.hm_f2_km + 100 and hr[-1] < prof.hm_f2_km
    # Far below every layer's plasma frequency the ray turns at the foot: h' is close to h_r.
    assert virtual_height(0.3, NOMINAL_NIGHT) - reflection_height(0.3, NOMINAL_NIGHT) < 20
    # The cusp at foE: just above it the ray is slowed all the way through the E layer.
    assert virtual_height(3.02, NOMINAL_DAY) > virtual_height(3.5, NOMINAL_DAY) + 30
    assert virtual_height(4.0, NOMINAL_DAY, reflection_height(4.0, NOMINAL_DAY)) == virtual_height(4.0, NOMINAL_DAY)


# -- oblique: the report's numbers ------------------------------------------------


def test_which_bands_reflect_where():
    """Report, Section 10: day, 10 MHz at 186 km and 15 MHz at 201 km, 5 MHz
    in the E layer; night, 5 MHz at 212 km and 10 MHz at 248 km."""
    day = {f: oblique(f, NOMINAL_DAY, PATH) for f in (5.0, 10.0, 15.0, 20.0)}
    night = {f: oblique(f, NOMINAL_NIGHT, PATH) for f in (5.0, 10.0, 15.0)}
    assert day[10.0].reflection_height_km == pytest.approx(186, abs=0.5) and day[10.0].layer == "F2"
    assert day[15.0].reflection_height_km == pytest.approx(201, abs=0.5) and day[15.0].layer == "F2"
    assert day[5.0].layer == "E" and day[5.0].reflection_height_km < 100
    assert not day[20.0].reflects and day[20.0].layer == "" and np.isnan(day[20.0].group_delay_s)
    assert night[5.0].reflection_height_km == pytest.approx(212, abs=0.5)
    assert night[10.0].reflection_height_km == pytest.approx(248, abs=0.5)
    assert not night[15.0].reflects
    # True height difference of the two pairs: 36 km at night, 15 km by day.
    assert night[10.0].reflection_height_km - night[5.0].reflection_height_km == pytest.approx(36, abs=0.5)
    assert day[15.0].reflection_height_km - day[10.0].reflection_height_km == pytest.approx(15, abs=0.6)


def test_the_solution_is_consistent():
    for prof, f in ((NOMINAL_DAY, 10.0), (NOMINAL_DAY, 15.0), (NOMINAL_NIGHT, 5.0), (NOMINAL_NIGHT, 10.0)):
        o = oblique(f, prof, PATH)
        assert o.reflects and o.f_mhz == f
        assert o.vertical_mhz == pytest.approx(f * PATH.cos_incidence(o.virtual_height_km))
        assert virtual_height(o.vertical_mhz, prof) == pytest.approx(o.virtual_height_km, abs=1e-6)
        assert reflection_height(o.vertical_mhz, prof) == pytest.approx(o.reflection_height_km, abs=1e-6)
        assert o.group_path_km == pytest.approx(PATH.group_path_km(o.virtual_height_km))
        assert o.group_delay_s == pytest.approx(PATH.group_delay_s(o.virtual_height_km))
        assert o.elevation_deg == pytest.approx(PATH.elevation_deg(o.virtual_height_km))
        assert o.virtual_height_km > o.reflection_height_km
        # The same from another start, and smooth enough for a derivative.
        assert oblique(f, prof, PATH, start_km=300.0).virtual_height_km == pytest.approx(o.virtual_height_km, abs=1e-5)
        slopes = [(oblique(f, prof.replace(fo_f2_mhz=prof.fo_f2_mhz + d), PATH).virtual_height_km
                   - o.virtual_height_km) / d for d in (1e-3, 1e-5)]
        assert slopes[1] == pytest.approx(slopes[0], rel=0.01) and slopes[0] < 0     # denser layer, lower


def test_the_20_mhz_table():
    """Report, Section 11: the daytime profile with foF2 varied."""
    table = {7: (16.0, 191, 212, None), 8: (18.4, 186, 201, None), 9: (20.7, 182, 195, 216),
             10: (23.0, 180, 191, 205), 11: (25.3, 177, 187, 199), 12: (27.6, 175, 184, 195)}
    for fo, (m, *heights) in table.items():
        prof = NOMINAL_DAY.replace(fo_f2_mhz=float(fo))
        assert muf(prof, PATH) == pytest.approx(m, abs=0.06)
        for f, want in zip((10.0, 15.0, 20.0), heights):
            o = oblique(f, prof, PATH)
            if want is None:
                assert not o.reflects
            else:
                assert o.reflection_height_km == pytest.approx(want, abs=0.6) and o.layer == "F2"


def test_the_muf():
    # About 2.3 foF2 at hmF2 of 250 km; 2.4 at 230, 2.1 at 280. At 320 the
    # model gives 1.97 where the report says 1.9.
    for hm, ratio in ((230.0, 2.42), (250.0, 2.29), (280.0, 2.14), (320.0, 1.97)):
        assert muf(NOMINAL_DAY.replace(hm_f2_km=hm), PATH) / 8.0 == pytest.approx(ratio, abs=0.01)
    m = muf(NOMINAL_NIGHT, PATH)
    assert m == pytest.approx(11.1, abs=0.1)                 # night: 10 MHz is 10 % under it
    assert oblique(0.97 * m, NOMINAL_NIGHT, PATH).reflects and not oblique(1.01 * m, NOMINAL_NIGHT, PATH).reflects
    # 20 MHz opens at foF2 of about 8.7 MHz.
    assert muf(NOMINAL_DAY.replace(fo_f2_mhz=8.6), PATH) < 20.0 < muf(NOMINAL_DAY.replace(fo_f2_mhz=8.8), PATH)
    assert np.isnan(muf(NOMINAL_NIGHT, PATH, "E")) and np.isnan(muf(NOMINAL_NIGHT, PATH, "F1"))
    with pytest.raises(ValueError):
        muf(NOMINAL_DAY, PATH, "D")


def test_the_e_layer_by_day_gives_a_second_solution():
    """By day the model also has a one-hop E-layer path on 10 MHz (the E
    layer's MUF on this path is 13 MHz at foE of 3 MHz), 0.2 ms shorter
    than the F2 path. ``oblique`` returns the F2 one from its default start
    and the E one from a low start."""
    assert muf(NOMINAL_DAY, PATH, "E") == pytest.approx(13.3, abs=0.1)
    f2, e = oblique(10.0, NOMINAL_DAY, PATH), oblique(10.0, NOMINAL_DAY, PATH, start_km=100.0)
    assert f2.layer == "F2" and e.layer == "E"
    assert e.reflection_height_km == pytest.approx(99, abs=1) and e.elevation_deg < 5 < f2.elevation_deg
    assert f2.group_delay_s - e.group_delay_s == pytest.approx(0.21e-3, abs=0.02e-3)
    # 15 MHz is above the E layer's MUF: one solution from either start.
    assert oblique(15.0, NOMINAL_DAY, PATH, start_km=100.0).layer == "F2"
    # At night there is no E layer and a low start finds the F2 ray.
    assert oblique(5.0, NOMINAL_NIGHT, PATH, start_km=100.0).reflection_height_km == pytest.approx(212, abs=0.5)


def test_an_f1_ledge_changes_the_daytime_heights():
    plain = oblique(10.0, NOMINAL_DAY, PATH)
    ledge = oblique(10.0, NOMINAL_DAY.replace(fo_f1_mhz=4.0), PATH)
    assert ledge.reflects and ledge.reflection_height_km < plain.reflection_height_km - 5
    assert abs(ledge.virtual_height_km - plain.virtual_height_km) > 3


def test_a_start_above_the_layer_is_lowered():
    # hmF2 of 200 km: at the default start the vertical frequency goes through.
    low = Profile(8.0, 200.0, 40.0)
    o = oblique(17.0, low, PATH)
    assert o.reflects and o.virtual_height_km < 250
    assert virtual_height(o.vertical_mhz, low) == pytest.approx(o.virtual_height_km, abs=1e-6)


def test_arguments():
    for bad in (dict(fo_f2_mhz=0.0), dict(scale_f2_km=0.0), dict(hm_f2_km=50.0), dict(fo_e_mhz=-1.0),
                dict(scale_e_km=0.0)):
        with pytest.raises(ValueError):
            NOMINAL_DAY.replace(**bad)
    with pytest.raises(ValueError):
        oblique(0.0, NOMINAL_DAY, PATH)
