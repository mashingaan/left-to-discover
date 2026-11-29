# What verification words mean here

Three different things get called "independent verification" in exoplanet work.
They are not the same, and conflating them is how a project ends up claiming a
planet it never checked.

## Computational recomputation

The same code, run again, on the same inputs, producing the same bytes. It
answers: *did this result come from the code it says it came from, on the data it
says it used?* It catches a fabricated artifact, a stale cache, a changed input
and a non-deterministic pipeline.

It does not catch a wrong method. Re-running a biased search reproduces the bias
exactly, and byte-identical output is the strongest possible confirmation of it.

In this repository: `ltd reproduce`, the trusted worker's `replay` pass, and the
artifact SHA-256 comparisons. When the worker "recomputes independently" it is
performing this, with a changed detrending window. It is a real check and it is
not independence of method.

## Independent implementation

A different program, built from the same physical question by a different route,
producing its own answer. It answers: *is this result an artifact of how this
code was written?* It catches an indexing error, an off-by-one in a phase fold, a
grid that misses a region, a statistic that peaks on the wrong thing.

It does not catch a wrong physical assumption. Two detectors that both model the
signal as a periodic flat-bottomed dip will both miss a grazing transit, both be
fooled by a blended eclipsing binary, and both inherit any error in the archive
photometry.

In this repository: `ltd/detectors/folded.py`, which shares no scientific code
with `ltd/science.py`. A test enforces that it imports none.

## Astrophysical validation

Evidence from outside the light curve that the signal is what it is claimed to
be: radial-velocity confirmation of the mass, a centroid or difference-image
test that excludes a neighbour, a secondary eclipse of the expected depth, a
consistent transit shape across bands, absence of a spectroscopic binary.

This repository does **not** do this. It reports photometric triage and says so
in every report's limitations. A reproduced transit-like signal is a lead, and
the website is worded to keep it one.

## What the words must not do

- A recomputation must not be described as independent verification of the
  method.
- An independent implementation must not be described as confirmation that the
  signal is a planet.
- Agreement between two methods must not be described as agreement with reality.

Where a page, a report field or a document uses one of these words, it should
name which of the three it means.
