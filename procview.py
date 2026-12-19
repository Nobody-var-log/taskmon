"""Sorting and filtering of the process list (UI independent)."""

from __future__ import annotations

from dataclasses import dataclass

SORT_KEYS = {
    # name: (label, key function, descending by default)
    "cpu": ("CPU", lambda p: p.cpu_percent, True),
    "memory": ("Memory", lambda p: p.rss, True),
    "pid": ("PID", lambda p: p.pid, False),
    "name": ("Name", lambda p: p.name.lower(), False),
    "threads": ("Threads", lambda p: p.threads, True),
}
SORT_ORDER = tuple(SORT_KEYS)


@dataclass(frozen=True)
class ProcessView:
    sort: str = "cpu"
    descending: bool = True
    query: str = ""

    def cycle_sort(self) -> ProcessView:
        name = SORT_ORDER[(SORT_ORDER.index(self.sort) + 1) % len(SORT_ORDER)]
        return ProcessView(name, SORT_KEYS[name][2], self.query)

    def reversed(self) -> ProcessView:
        return ProcessView(self.sort, not self.descending, self.query)

    def with_query(self, query: str) -> ProcessView:
        return ProcessView(self.sort, self.descending, query.strip())

    @property
    def label(self) -> str:
        return f"sort: {SORT_KEYS[self.sort][0]} {'desc' if self.descending else 'asc'}"


def matches(proc, query: str) -> bool:
    if not query:
        return True
    needle = query.lower()
    return (
        needle in proc.name.lower()
        or needle in proc.user.lower()
        or needle in str(proc.pid)
        or needle in proc.cmdline.lower()
    )


def apply_view(procs, view: ProcessView) -> list:
    selected = [p for p in procs if matches(p, view.query)]
    selected.sort(key=lambda p: p.pid)  # stable tie-break: rows never jitter
    selected.sort(key=SORT_KEYS[view.sort][1], reverse=view.descending)
    return selected
