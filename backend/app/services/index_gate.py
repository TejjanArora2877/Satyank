"""
Keeps grading and the swap of a re-indexed document apart, so that an answer or a batch is
graded on the old chunks or on the new ones, never on a mix.

Grading runs inside INDEX_GATE.grading(). Any number can run at once, also nested (a batch
grades answers, an answer grades its questions). The swap runs inside INDEX_GATE.swapping():
it starts when nothing is being graded, and grading that arrives meanwhile waits until it has
finished (about 2 s for a textbook). Generating a question's model answer and rubric reads the
textbook too, so it counts as grading here.

A swap that is still waiting does not hold back new grading. The old index is complete until
the swap starts, and holding grading back behind a batch would block teachers for minutes (and
nested grading for ever).
"""
import threading
from contextlib import contextmanager


class IndexGate:
    def __init__(self):
        self._changed = threading.Condition()
        self._grading = 0
        self._swapping = False

    @contextmanager
    def grading(self):
        with self._changed:
            self._changed.wait_for(lambda: not self._swapping)
            self._grading += 1
        try:
            yield
        finally:
            with self._changed:
                self._grading -= 1
                self._changed.notify_all()

    @contextmanager
    def swapping(self):
        with self._changed:
            self._changed.wait_for(lambda: not self._swapping and self._grading == 0)
            self._swapping = True
        try:
            yield
        finally:
            with self._changed:
                self._swapping = False
                self._changed.notify_all()


INDEX_GATE = IndexGate()
