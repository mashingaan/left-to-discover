"""Bounded access to public archive products. Archive text is parsed as data."""

import csv
import hashlib
import io
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import requests
import numpy as np
from astropy.io import fits

MAST = "https://mast.stsci.edu/api/v0.1/Download/file/"
MANIFEST = "https://archive.stsci.edu/missions/tess/download_scripts/sector/"
NASA = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
GAIA = "https://gaia.ari.uni-heidelberg.de/tap/sync"
EXOFOP = "https://exofop.ipac.caltech.edu/tess/json/ctois.csv"
EB = "https://archive.stsci.edu/hlsps/tess-ebs/hlsp_tess-ebs_tess_lcf-ffi_s0001-s0026_tess_v1.0_cat.csv"
SPOC = re.compile(r"tess\d{13}-s(\d{4})-(\d{16})-\d{4}-[a-z]_lc\.fits")
QLP = re.compile(r"hlsp_qlp_tess_ffi_s(\d{4})-(\d{16})_tess_v01_llc\.fits")
ARCHIVE_SUFFIXES = (".stsci.edu", ".caltech.edu", ".uni-heidelberg.de", ".amazonaws.com")
LIMIT = 32 * 1024 * 1024
ATTEMPTS = 3
# A catalogue snapshot is the exact bytes a query returned, with the version
# that defines the labelling. Archived reports keep the version they were made
# with; a new version is a new label, never a rewrite of an old one.
CATALOGUE_SNAPSHOT_VERSION = "catalogue-snapshot-v1"
CATALOGUE_SOURCES = ("confirmed", "toi", "eb", "exofop", "gaia", "literature")
# The catalogues that could have identified a signal. If one of these did not
# answer, absence of a match is not evidence of novelty.
NOVELTY_SOURCES = ("confirmed", "toi", "eb", "exofop")
# Statuses where the archive is asking for patience rather than reporting a fault.
RETRY_STATUS = (429, 500, 502, 503, 504)


def retry_after(response, attempt):
    """Wait as long as the archive asks, within a bound that keeps a job moving."""
    header = response.headers.get("Retry-After", "")
    try:
        requested = float(header)
    except ValueError:
        requested = 0.0
    return min(max(requested, 2 ** attempt), 60)


def fetch(url, params=None, limit=LIMIT):
    """Fetch an archive body, retrying the failures that a retry can fix."""
    for attempt in range(ATTEMPTS):
        last = attempt + 1 == ATTEMPTS
        try:
            with requests.get(url, params=params, timeout=(8, 25), stream=True) as response:
                if response.status_code in RETRY_STATUS:
                    if last:
                        response.raise_for_status()
                    time.sleep(retry_after(response, attempt))
                    continue
                response.raise_for_status()
                if not (requests.utils.urlparse(response.url).hostname or "").endswith(ARCHIVE_SUFFIXES):
                    raise ValueError("Unexpected archive download host")
                payload = bytearray()
                for chunk in response.iter_content(131072):
                    payload.extend(chunk)
                    if len(payload) > limit:
                        raise ValueError("Archive response exceeded the transfer limit")
                return bytes(payload)
        except (requests.Timeout, requests.ConnectionError):
            if last:
                raise
            time.sleep(min(2 ** attempt, 8))


def csv_rows(payload, expected):
    reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig"), newline=""))
    if not expected.issubset(reader.fieldnames or []):
        raise ValueError(f"Unexpected archive schema, expected {sorted(expected)}")
    rows = list(reader)
    if any(None in row or any(value is None for value in row.values()) for row in rows):
        raise ValueError("Malformed archive CSV")
    return rows


def digest(data):
    return hashlib.sha256(data).hexdigest()


def now_iso():
    return datetime.now(UTC).isoformat(timespec="seconds")


def sector_products(sector):
    if not 1 <= sector <= 9999:
        raise ValueError("Sector must be in the range 1–9999")
    source = f"{MANIFEST}tesscurl_sector_{sector}_lc.sh"
    payload = fetch(source)
    manifest_sha256 = digest(payload)
    records = {}
    for match in SPOC.finditer(payload.decode("ascii")):
        listed_sector, tic = map(int, match.groups())
        if listed_sector == sector:
            name = match.group()
            records[int(tic)] = {
                "uri": f"mast:TESS/product/{name}", "name": name,
                "sector": sector, "pipeline": "SPOC", "manifest": source,
                "manifest_sha256": manifest_sha256,
            }
    if not records:
        raise ValueError(f"No SPOC light curves parsed in sector {sector}")
    return records


def verified_product(payload, tic, sector):
    """Reject a body whose identity, structure or FITS checksum does not match."""
    with fits.open(io.BytesIO(payload), memmap=False) as hdus:
        if len(hdus) < 2:
            raise ValueError("FITS product is missing its light curve table")
        if int(hdus[0].header["TICID"]) != tic or int(hdus[0].header["SECTOR"]) != sector:
            raise ValueError("FITS header identity does not match the assignment")
        # A body cut short loses whole trailing HDUs without complaint, so the
        # block structure has to be checked as well as the checksum.
        end = max(hdu.fileinfo()["datLoc"] + hdu.fileinfo()["datSpan"] for hdu in hdus)
        if len(payload) % 2880 or end != len(payload):
            raise ValueError("FITS product is truncated or has trailing bytes")
        verify_fits(payload, hdus)
    return payload


def product_bytes(record, tic, cache):
    name = record["name"]
    is_qlp = record["pipeline"] == "QLP"
    match = (QLP if is_qlp else SPOC).fullmatch(name)
    if not match or tuple(map(int, match.groups())) != (record["sector"], tic):
        raise ValueError("Product does not match the assigned TIC and sector")
    if is_qlp:
        expected = qlp_product(record["sector"], tic)
        uri = expected["uri"]
    else:
        uri = f"mast:TESS/product/{name}"
    if record["uri"] != uri:
        raise ValueError("Unexpected MAST product path")
    cache.mkdir(parents=True, exist_ok=True)
    destination = cache / name
    if destination.exists():
        # A cache body is only a shortcut. If it does not verify, refetch it
        # rather than failing the analysis on a local file we cannot trust.
        payload = destination.read_bytes()
        try:
            if len(payload) > LIMIT:
                raise ValueError("Cached FITS exceeds the transfer limit")
            return verified_product(payload, tic, record["sector"])
        except (ValueError, OSError, KeyError):
            destination.unlink(missing_ok=True)
    if is_qlp:
        payload = fetch(expected["download_url"])
    else:
        try:
            payload = fetch(MAST, {"uri": uri})
        except requests.RequestException:
            padded = match[2]
            prefix = "/".join(padded[i:i + 4] for i in range(0, 16, 4))
            payload = fetch(f"https://stpubdata.s3.amazonaws.com/tess/public/tid/s{match[1]}/{prefix}/{name}")
    verified_product(payload, tic, record["sector"])
    cached_write(destination, payload)
    return payload


def qlp_product(sector, tic):
    if not 1 <= sector <= 93 or not 1 <= tic < 10 ** 16:
        raise ValueError("QLP v01 adapter supports Sectors 1–93 and valid TIC integers")
    padded = f"{tic:016d}"
    groups = "/".join(padded[i:i + 4] for i in range(0, 16, 4))
    name = f"hlsp_qlp_tess_ffi_s{sector:04d}-{padded}_tess_v01_llc.fits"
    path = f"qlp/s{sector:04d}/{groups}/{name}"
    return {"name": name, "uri": "mast:HLSP/" + path, "sector": sector, "pipeline": "QLP",
            "download_url": "https://archive.stsci.edu/hlsps/" + path,
            "dataset_doi": "10.17909/t9-r086-e880"}


def cached_write(destination, payload):
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as temporary:
        temp = Path(temporary.name)
        temporary.write(payload)
    try:
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)


def verify_fits(payload, hdus):
    # SPOC products may have CHECKSUM without DATASUM. Sum raw HDU bytes
    # including FITS padding so the data contribution is still verified.
    for hdu in hdus:
        if "CHECKSUM" not in hdu.header:
            continue
        info = hdu.fileinfo()
        words = np.frombuffer(memoryview(payload)[info["hdrLoc"]:info["datLoc"] + info["datSpan"]], dtype=">u4")
        total = int(words.sum(dtype=np.uint64))
        while total > 0xffffffff:
            total = (total & 0xffffffff) + (total >> 32)
        if total != 0xffffffff:
            raise ValueError(f"FITS checksum mismatch in {hdu.name}")


def tap(url, query, expected):
    params = {"query": query, "format": "csv"}
    if url == GAIA:
        params.update(REQUEST="doQuery", LANG="ADQL")
    payload = fetch(url, params)
    return csv_rows(payload, expected), digest(payload)


def catalogs(tic, ra, dec, cache):
    queries = {
        "confirmed": (NASA, f"select tic_id,pl_name,pl_orbper,pl_tranmid,pl_trandur,st_rad,st_raderr1,st_raderr2,disc_refname,tran_flag,pl_tranmid_systemref,pl_orbpererr1,pl_orbpererr2,pl_tranmiderr1,pl_tranmiderr2 from pscomppars where tic_id='TIC {tic}'", {"tic_id", "pl_name", "pl_orbper"}),
        "toi": (NASA, f"select tid,toi,tfopwg_disp,pl_orbper,pl_tranmid,pl_trandurh,pl_orbpererr1,pl_orbpererr2,pl_tranmiderr1,pl_tranmiderr2 from toi where tid={tic}", {"tid", "toi", "pl_orbper"}),
        "gaia": (GAIA, f"SELECT TOP 151 source_id,ra,dec,phot_g_mean_mag FROM gaiadr3.gaia_source_lite WHERE 1=CONTAINS(POINT('ICRS',ra,dec),CIRCLE('ICRS',{ra:.8f},{dec:.8f},0.0333333))", {"source_id", "ra", "dec", "phot_g_mean_mag"}),
    }
    def query_one(parameters):
        url, query, columns = parameters
        return collect(url, lambda: tap(url, query, columns), query=query)

    with ThreadPoolExecutor(max_workers=5) as pool:
        pending = {name: pool.submit(query_one, parameters) for name, parameters in queries.items()}
        pending["eb"] = pool.submit(collect, EB, lambda: binary_catalog(tic, cache))
        pending["exofop"] = pool.submit(collect, EXOFOP, lambda: community_catalog(tic, cache))
        results = {name: task.result() for name, task in pending.items()}
    results["literature"] = {"status": "not_queried", "source": "https://ui.adsabs.harvard.edu/"}
    return snapshot(results)


def snapshot(results):
    """Label each source matched, no_match or unavailable, and pin its bytes.

    A query that succeeded and returned nothing is a scientific statement: the
    catalogue was consulted and has no entry. A query that failed is not. Both
    used to arrive as an empty row list, so a network failure read as novelty.
    """
    labelled = {}
    for name, result in results.items():
        if result.get("status") == "ok":
            status = "matched" if result.get("rows") else "no_match"
        else:
            status = result.get("status", "unavailable")
        labelled[name] = {**result, "status": status,
                          "snapshot": {"version": CATALOGUE_SNAPSHOT_VERSION,
                                       "source": result.get("source"),
                                       "sha256": result.get("sha256"),
                                       "retrieved_at": result.get("retrieved_at")}}
    return labelled


def coverage(results):
    """Which catalogues answered, and whether a novelty claim is supported.

    `novelty_available` is False when a catalogue that could have identified the
    signal did not answer. The verdict must then say so instead of reporting an
    unexplained signal.
    """
    sources = {name: (results.get(name) or {}).get("status", "unavailable")
               for name in CATALOGUE_SOURCES}
    unavailable = [name for name in NOVELTY_SOURCES if sources.get(name) == "unavailable"]
    return {"snapshot_version": CATALOGUE_SNAPSHOT_VERSION, "sources": sources,
            "unavailable": unavailable, "novelty_available": not unavailable}


def collect(url, operation, **provenance):
    result = {"source": url, "retrieved_at": now_iso(), **provenance}
    try:
        rows, sha256 = operation()
    except (requests.RequestException, ValueError) as error:
        return {**result, "status": "unavailable", "error": str(error)[:240]}
    return {**result, "status": "ok", "rows": rows, "sha256": sha256}


def binary_catalog(tic, cache):
    file = Path(cache) / "tess-ebs-v1.csv"
    if not file.exists():
        payload = fetch(EB)
        csv_rows(payload, {"tess_id", "period"})
        cached_write(file, payload)
    else:
        payload = file.read_bytes()
    rows = csv_rows(payload, {"tess_id", "period"})
    return [row for row in rows if int(row["tess_id"]) == tic], digest(payload)


def community_catalog(tic, cache):
    file = Path(cache) / "exofop-ctois.csv"
    fields = {"TIC ID", "CTOI", "Period (days)", "Transit Epoch (BJD)", "Duration (hrs)"}
    cached = file.exists() and time.time() - file.stat().st_mtime < 24 * 3600
    payload = file.read_bytes() if cached else fetch(EXOFOP)
    rows = csv_rows(payload, fields)
    if not cached:
        cached_write(file, payload)
    return [row for row in rows if row["TIC ID"] == str(tic)], digest(payload)
