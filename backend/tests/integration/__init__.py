"""Integration tests for the ingest → pipeline flow.

`tests/` holds unit tests of pure functions; this package holds the tests that
run real code across a real boundary — a Session against the schema, the Celery
task bodies, the pipeline's stage graph — with only the four GPU/network
dependencies replaced (see `tests/fakes/` and the fakes in `tests/conftest.py`).

The three modules here exist because of three production incidents, and each
test is named after the rule it protects rather than the function it calls:

    test_ingest_dedup.py     one sheet's content is stored exactly once, even
                             when two scans race for it
    test_scan_folder.py      one bad file costs one file, and an interrupted
                             scan is repaired by re-running it
    test_pipeline_outages.py a model server being down is never recorded as
                             "this drawing is unreadable"

The archive being protected is ~800,000 scanned industrial drawings. Every
failure mode below is silent: it produces a plausible-looking row, a "success"
count, or a `ready` sheet, and nobody finds out until someone goes looking for
a drawing that is no longer there. That is why these are integration tests and
not unit tests — every one of these bugs lived in the seam between two
components that were each individually correct.
"""
