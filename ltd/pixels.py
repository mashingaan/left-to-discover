"""Event-stacked TESS pixel vetting for high-priority transit hypotheses."""

import io

import numpy as np
import requests
from astropy.io import fits

from . import archive

PIXEL_LIMIT = 100 * 1024 * 1024


def vet(record, tic, signal, cache):
    name = record["name"].removesuffix("_lc.fits") + "_tp.fits"
    uri = "mast:TESS/product/" + name
    path = cache / name
    try:
        if path.exists() and path.stat().st_size > PIXEL_LIMIT:
            raise ValueError("Cached pixel product exceeds the transfer limit")
        payload = path.read_bytes() if path.exists() else archive.fetch(archive.MAST, {"uri": uri}, limit=PIXEL_LIMIT)
        with fits.open(io.BytesIO(payload), memmap=False) as hdus:
            archive.verify_fits(payload, hdus)
            if int(hdus[0].header["TICID"]) != tic or int(hdus[0].header["SECTOR"]) != record["sector"]:
                raise ValueError("Pixel product belongs to another observation")
            table = hdus[1]
            if table.header["BJDREFI"] != 2457000 or table.header["BJDREFF"] != 0 or table.header["TIMESYS"] != "TDB":
                raise ValueError("Unexpected pixel time system")
            data = table.data
            good = np.isfinite(data["TIME"]) & (data["QUALITY"] == 0)
            time = np.asarray(data["TIME"][good], dtype=float)
            flux = np.asarray(data["FLUX"][good], dtype=float)
            of_interest = np.isfinite(flux).sum(axis=0) >= 0.9 * len(time)
            aperture = (np.asarray(hdus[2].data) & 2) > 0
        if not path.exists():
            archive.cached_write(path, payload)
        result = measure(time, flux, of_interest, aperture, signal)
        return {**result, "uri": uri, "sha256": archive.digest(payload), "sector": record["sector"]}
    except (requests.RequestException, OSError, ValueError, KeyError) as error:
        return {"status": "unavailable", "uri": uri, "sector": record["sector"], "reason": str(error)[:200]}


def measure(time, flux, valid, aperture, signal):
    if flux.ndim != 3 or not np.any(valid & aperture):
        return {"status": "insufficient_coverage"}
    period, epoch, duration = (signal[key] for key in ("period_days", "epoch_btjd", "duration_days"))
    event = np.zeros_like(time, dtype=int) if period is None else np.rint((time - epoch) / period).astype(int)
    distance = time - epoch if period is None else time - (epoch + period * event)
    differences, references, asymmetry = [], [], []
    for index in np.unique(event):
        primary = (event == index) & (np.abs(distance) < duration / 2)
        before = (event == index) & (distance < -duration) & (distance >= -2 * duration)
        after = (event == index) & (distance > duration) & (distance <= 2 * duration)
        if min(primary.sum(), before.sum(), after.sum()) < 4:
            continue
        low = np.median(np.where(valid, flux[before], 0), axis=0)
        high = np.median(np.where(valid, flux[after], 0), axis=0)
        ref = (low + high) / 2
        inside = np.median(np.where(valid, flux[primary], 0), axis=0)
        references.append(ref)
        differences.append(ref - inside)
        asymmetry.append((high - low) / 2)
    if len(differences) < (1 if period is None else 3):
        return {"status": "insufficient_coverage", "events": len(differences)}
    difference = np.nanmedian(differences, axis=0)
    baseline = np.nanmedian(references, axis=0)
    noise = np.nanmedian(np.abs(asymmetry), axis=0)
    significant = np.isfinite(difference) & (difference > 3 * noise)
    signal_center = image_center(np.where(significant & valid, difference, 0))
    source_center = image_center(np.where(valid & aperture, baseline, 0))
    offset = None if signal_center is None or source_center is None else float(np.linalg.norm(np.subtract(signal_center, source_center)))
    return {"status": "measured", "events": len(differences), "centroid_offset_pixels": offset,
            "difference_centroid_local_xy": signal_center, "aperture_centroid_local_xy": source_center,
            "difference_flux_image": [[float(v) if np.isfinite(v) else None for v in row] for row in difference],
            "method": "Median difference of transit and symmetric local baselines",
            "limitations": "Screening centroid without PRF fitting, absolute astrometry, or a calibrated offset uncertainty"}


def image_center(image):
    image = np.where(np.isfinite(image), np.maximum(image, 0), 0)
    total = image.sum()
    if total <= 0:
        return None
    y, x = np.indices(image.shape)
    return [float((x * image).sum() / total), float((y * image).sum() / total)]
