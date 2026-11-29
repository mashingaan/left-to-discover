"""Independent detectors.

`folded` is a second periodic transit detector that shares no scientific code
with the reference engine in `ltd.science`. It exists so that a detection can be
challenged by a differently built method rather than re-confirmed by the same
one.

A detector is not a verdict. Neither the reference engine nor this package
establishes that a signal is astrophysical; that requires follow-up the network
does not perform.
"""

from . import folded

DETECTORS = {"folded": folded.detect}

__all__ = ["folded", "DETECTORS"]
