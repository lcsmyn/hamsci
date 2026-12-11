"""The ionosphere between transmitter and receiver: path geometry and a
layer model, for turning tick delays into reflection heights.

Not sample processing (``wwvdsp.dsp``) and not network analysis
(``wwvdsp.tid``): these are functions of a path and a profile.
"""

from .geometry import C_KM_S, R_EARTH_KM, WWV_LAT_LON, Path, bearing_deg, great_circle_km, midpoint
from .profile import (NOMINAL_DAY, NOMINAL_NIGHT, Oblique, Profile, muf, oblique, reflection_height,
                      virtual_height)

__all__ = ["C_KM_S", "NOMINAL_DAY", "NOMINAL_NIGHT", "Oblique", "Path", "Profile", "R_EARTH_KM", "WWV_LAT_LON",
           "bearing_deg", "great_circle_km", "midpoint", "muf", "oblique", "reflection_height", "virtual_height"]
