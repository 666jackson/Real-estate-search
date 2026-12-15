"""WGS84 lat/lng -> TWD97 TM2 (EPSG:3826), vectorised. GRS80, central meridian 121E, k0 0.9999, FE 250000."""
from __future__ import annotations

import numpy as np

_A = 6378137.0
_F = 1 / 298.257222101
_E2 = _F * (2 - _F)
_EP2 = _E2 / (1 - _E2)
_K0 = 0.9999
_LON0 = np.radians(121.0)
_FE = 250000.0


def _meridian_arc(phi):
    e2, e4, e6 = _E2, _E2 ** 2, _E2 ** 3
    return _A * ((1 - e2 / 4 - 3 * e4 / 64 - 5 * e6 / 256) * phi
                 - (3 * e2 / 8 + 3 * e4 / 32 + 45 * e6 / 1024) * np.sin(2 * phi)
                 + (15 * e4 / 256 + 45 * e6 / 1024) * np.sin(4 * phi)
                 - (35 * e6 / 3072) * np.sin(6 * phi))


def to_twd97(lat, lng):
    phi, lam = np.radians(np.asarray(lat, float)), np.radians(np.asarray(lng, float))
    s, c, t = np.sin(phi), np.cos(phi), np.tan(phi)
    n = _A / np.sqrt(1 - _E2 * s * s)
    tt, cc = t * t, _EP2 * c * c
    a = (lam - _LON0) * c
    e = _FE + _K0 * n * (a + (1 - tt + cc) * a ** 3 / 6
                         + (5 - 18 * tt + tt * tt + 72 * cc - 58 * _EP2) * a ** 5 / 120)
    nn = _K0 * (_meridian_arc(phi) + n * t * (a * a / 2 + (5 - tt + 9 * cc + 4 * cc * cc) * a ** 4 / 24
                                             + (61 - 58 * tt + tt * tt + 600 * cc - 330 * _EP2) * a ** 6 / 720))
    return e, nn
