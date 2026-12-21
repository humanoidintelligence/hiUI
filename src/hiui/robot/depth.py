"""Depth images for the browser: metres to a false-colour picture, and the range in view.

hiRobot gives ``Observation.depth[camera]`` as HxW float32 metres, registered to the colour
image of the same name. A pixel with no reading is 0 or not finite; a RealSense D435i also
reports some as 65.535 m (the largest 16-bit value in millimetres). All of these are drawn
black and left out of the nearest / farthest readout.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import numpy as np

#: The colour scale's default ends (metres): nearer is drawn as NEAR, farther as FAR.
NEAR = 0.2
FAR = 5.0
#: At or beyond this a reading is "no reading" (a D435i's 65.535 m), not a distance.
INVALID_AT = 65.0
#: The pixel stride for the readout: a 1080p image is read at about 120 thousand points.
STATS_STRIDE = 4


def valid_mask(depth: np.ndarray) -> np.ndarray:
    """True where ``depth`` holds a distance: finite, above 0 and below :data:`INVALID_AT`."""
    d = np.asarray(depth)
    with np.errstate(invalid="ignore"):
        return np.isfinite(d) & (d > 0) & (d < INVALID_AT)


def colorize(depth: np.ndarray, near: float = NEAR, far: float = FAR) -> np.ndarray:
    """``depth`` (HxW metres) as an HxWx3 BGR uint8 image for ``cv2.imencode``.

    Turbo colours: ``near`` and nearer are blue, ``far`` and farther are red. Pixels with no
    reading are black.
    """
    import cv2

    d = np.asarray(depth, dtype=np.float32)
    ok = valid_mask(d)
    scaled = np.zeros(d.shape, dtype=np.uint8)
    t = (np.clip(d, near, far) - near) * (255.0 / (far - near))
    scaled[ok] = np.rint(t[ok]).astype(np.uint8)
    bgr = cv2.applyColorMap(scaled, cv2.COLORMAP_TURBO)
    bgr[~ok] = 0
    return bgr


def stats(depth: Optional[np.ndarray]) -> Dict[str, Any]:
    """Nearest and farthest reading (metres) and the share of pixels that have one.

    Read on every :data:`STATS_STRIDE`-th pixel of each axis. ``min`` and ``max`` are
    ``None`` when no pixel has a reading.
    """
    if depth is None:
        return {"min": None, "max": None, "valid": 0.0}
    d = np.asarray(depth)[::STATS_STRIDE, ::STATS_STRIDE]
    v = d[valid_mask(d)]
    if v.size == 0:
        return {"min": None, "max": None, "valid": 0.0}
    return {"min": float(v.min()), "max": float(v.max()), "valid": float(v.size / d.size)}
