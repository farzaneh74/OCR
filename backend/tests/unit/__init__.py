"""Pure-logic tests: no database, no HTTP, no GPU, no clock.

Everything under this package exercises functions that take values and return
values. The pipeline's model calls, the storage layer and the API all live
behind their own suites; what is tested here is the part of the archive that
decides *what a drawing is called*, *which version of it this is*, *where it
belongs in the tree*, and *whether the models' answers may be believed at all*.

Those four questions are the ones that cannot be re-run later. A sheet filed
under the wrong number is not a bug an operator ever sees — it is a drawing that
simply is not in the archive any more.
"""
