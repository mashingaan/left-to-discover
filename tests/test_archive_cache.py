"""The archive cache and the archive fetch must not fail a member for free.

A cached FITS body is only a shortcut. If it does not verify, the analysis
should fetch it again instead of stopping on a local file the member cannot
repair. And a transient archive status should be retried, not surfaced as a
failed submission.
"""

import io

import numpy as np
import pytest
import requests
from astropy.io import fits

from ltd import archive

TIC = 303911833
SECTOR = 1
NAME = f"tess2018206045859-s{SECTOR:04d}-{TIC:016d}-0120-s_lc.fits"
RECORD = {"name": NAME, "pipeline": "SPOC", "sector": SECTOR,
          "uri": f"mast:TESS/product/{NAME}"}


def product(tic=TIC, sector=SECTOR):
    """A minimal two-HDU light curve with a valid FITS checksum."""
    primary = fits.PrimaryHDU()
    primary.header["TICID"] = tic
    primary.header["SECTOR"] = sector
    columns = [fits.Column(name="TIME", format="D", array=np.arange(5.0)),
               fits.Column(name="PDCSAP_FLUX", format="D", array=np.ones(5)),
               fits.Column(name="PDCSAP_FLUX_ERR", format="D", array=np.full(5, 1e-3))]
    table = fits.BinTableHDU.from_columns(columns)
    buffer = io.BytesIO()
    fits.HDUList([primary, table]).writeto(buffer, checksum=True)
    return buffer.getvalue()


def corrupt(payload):
    """Flip a byte inside the table data, keeping the header readable."""
    body = bytearray(payload)
    body[-2048] ^= 0xFF
    return bytes(body)


def test_a_valid_cached_body_is_used_without_network(monkeypatch, tmp_path):
    payload = product()
    (tmp_path / NAME).write_bytes(payload)

    def refuse(*args, **kwargs):
        raise AssertionError("the archive must not be contacted for a valid cache body")

    monkeypatch.setattr(archive, "fetch", refuse)
    assert archive.product_bytes(RECORD, TIC, tmp_path) == payload


def test_a_checksum_broken_cache_body_is_refetched(monkeypatch, tmp_path):
    (tmp_path / NAME).write_bytes(corrupt(product()))
    fresh = product()
    monkeypatch.setattr(archive, "fetch", lambda *args, **kwargs: fresh)

    assert archive.product_bytes(RECORD, TIC, tmp_path) == fresh
    assert (tmp_path / NAME).read_bytes() == fresh


def test_a_mislabelled_cache_body_is_refetched(monkeypatch, tmp_path):
    (tmp_path / NAME).write_bytes(product(tic=TIC + 1))
    fresh = product()
    monkeypatch.setattr(archive, "fetch", lambda *args, **kwargs: fresh)

    assert archive.product_bytes(RECORD, TIC, tmp_path) == fresh


@pytest.mark.filterwarnings("ignore::astropy.io.fits.verify.VerifyWarning")
def test_a_truncated_cache_body_is_refetched(monkeypatch, tmp_path):
    payload = product()
    (tmp_path / NAME).write_bytes(payload[: len(payload) // 2])
    fresh = product()
    monkeypatch.setattr(archive, "fetch", lambda *args, **kwargs: fresh)

    assert archive.product_bytes(RECORD, TIC, tmp_path) == fresh


def test_a_fresh_download_still_has_to_verify(monkeypatch, tmp_path):
    """Refetching must not weaken the check that the cache path now also runs."""
    monkeypatch.setattr(archive, "fetch", lambda *args, **kwargs: product(tic=TIC + 1))
    with pytest.raises(ValueError):
        archive.product_bytes(RECORD, TIC, tmp_path)
    assert not (tmp_path / NAME).exists()


class Response:
    def __init__(self, status, body=b"", headers=None, url="https://mast.stsci.edu/api/v0.1/Download/file"):
        self.status_code = status
        self.body = body
        self.headers = headers or {}
        self.url = url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")

    def iter_content(self, size):
        yield self.body


def test_a_transient_status_is_retried(monkeypatch):
    attempts = []

    def get(*args, **kwargs):
        attempts.append(1)
        return Response(503) if len(attempts) < 3 else Response(200, b"payload")

    monkeypatch.setattr(archive.requests, "get", get)
    monkeypatch.setattr(archive.time, "sleep", lambda seconds: None)
    assert archive.fetch("https://mast.stsci.edu/x") == b"payload"
    assert len(attempts) == 3


def test_retry_after_is_honoured_within_a_bound(monkeypatch):
    slept = []
    monkeypatch.setattr(archive.time, "sleep", slept.append)

    def get(*args, **kwargs):
        return Response(429, headers={"Retry-After": "45"}) if not slept else Response(200, b"ok")

    monkeypatch.setattr(archive.requests, "get", get)
    assert archive.fetch("https://mast.stsci.edu/x") == b"ok"
    assert slept == [45.0]


def test_a_client_error_is_not_retried(monkeypatch):
    attempts = []

    def get(*args, **kwargs):
        attempts.append(1)
        return Response(404)

    monkeypatch.setattr(archive.requests, "get", get)
    monkeypatch.setattr(archive.time, "sleep", lambda seconds: None)
    with pytest.raises(requests.HTTPError):
        archive.fetch("https://mast.stsci.edu/x")
    assert len(attempts) == 1


def test_a_persistent_failure_gives_up_after_the_attempt_budget(monkeypatch):
    attempts = []

    def get(*args, **kwargs):
        attempts.append(1)
        return Response(503)

    monkeypatch.setattr(archive.requests, "get", get)
    monkeypatch.setattr(archive.time, "sleep", lambda seconds: None)
    with pytest.raises(requests.HTTPError):
        archive.fetch("https://mast.stsci.edu/x")
    assert len(attempts) == archive.ATTEMPTS


def test_an_unexpected_host_is_still_refused(monkeypatch):
    monkeypatch.setattr(archive.requests, "get",
                        lambda *args, **kwargs: Response(200, b"payload", url="https://example.org/x"))
    with pytest.raises(ValueError):
        archive.fetch("https://example.org/x")
