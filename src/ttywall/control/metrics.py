"""A tiny Prometheus-style metrics registry (counters, gauges, histograms)."""

from __future__ import annotations

import math
from typing import Iterable, Sequence

DEFAULT_BUCKETS: tuple[float, ...] = (0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)


def _esc(v: str) -> str:
    return v.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(names: Sequence[str], values: Sequence[str], extra: str = "") -> str:
    parts = [f'{n}="{_esc(v)}"' for n, v in zip(names, values)]
    if extra:
        parts.append(extra)
    return "{" + ",".join(parts) + "}" if parts else ""


def _num(v: float) -> str:
    if math.isinf(v):
        return "+Inf" if v > 0 else "-Inf"
    return repr(int(v)) if float(v).is_integer() else repr(float(v))


class _Metric:
    kind = ""

    def __init__(self, name: str, help: str, labelnames: Sequence[str] = ()) -> None:
        self.name, self.help, self.labelnames = name, help, tuple(labelnames)
        self._children: dict[tuple[str, ...], object] = {}

    def _key(self, labels: dict[str, str]) -> tuple[str, ...]:
        if set(labels) != set(self.labelnames):
            raise ValueError(f"{self.name}: expected labels {self.labelnames}, got {tuple(labels)}")
        return tuple(str(labels[n]) for n in self.labelnames)

    def remove(self, **labels: str) -> None:
        self._children.pop(self._key(labels), None)

    def remove_matching(self, **labels: str) -> None:
        """Remove every series whose given labels match (the others are free)."""
        idx = [(self.labelnames.index(k), str(v)) for k, v in labels.items()]
        for key in [k for k in self._children if all(k[i] == v for i, v in idx)]:
            del self._children[key]

    def clear(self) -> None:
        self._children.clear()

    def _samples(self) -> Iterable[str]:
        raise NotImplementedError

    def expose(self) -> str:
        head = f"# HELP {self.name} {self.help.replace(chr(10), ' ')}\n# TYPE {self.name} {self.kind}\n"
        return head + "".join(s + "\n" for s in self._samples())


class Counter(_Metric):
    kind = "counter"

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        if amount < 0:
            raise ValueError("counters only go up")
        k = self._key(labels)
        self._children[k] = self._children.get(k, 0.0) + amount  # type: ignore[operator]

    def set_total(self, value: float, **labels: str) -> None:
        """Mirror a count kept elsewhere (never lower than what was exported)."""
        k = self._key(labels)
        self._children[k] = max(float(value), self._children.get(k, 0.0))  # type: ignore[type-var]

    def value(self, **labels: str) -> float:
        return self._children.get(self._key(labels), 0.0)  # type: ignore[return-value]

    def _samples(self) -> Iterable[str]:
        for k, v in sorted(self._children.items()):
            yield f"{self.name}{_labels(self.labelnames, k)} {_num(v)}"  # type: ignore[arg-type]


class Gauge(_Metric):
    kind = "gauge"

    def set(self, value: float, **labels: str) -> None:
        self._children[self._key(labels)] = float(value)

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        k = self._key(labels)
        self._children[k] = self._children.get(k, 0.0) + amount  # type: ignore[operator]

    def dec(self, amount: float = 1.0, **labels: str) -> None:
        self.inc(-amount, **labels)

    def value(self, **labels: str) -> float:
        return self._children.get(self._key(labels), 0.0)  # type: ignore[return-value]

    def _samples(self) -> Iterable[str]:
        for k, v in sorted(self._children.items()):
            yield f"{self.name}{_labels(self.labelnames, k)} {_num(v)}"  # type: ignore[arg-type]


class Histogram(_Metric):
    kind = "histogram"

    def __init__(
        self,
        name: str,
        help: str,
        labelnames: Sequence[str] = (),
        buckets: Sequence[float] = DEFAULT_BUCKETS,
    ) -> None:
        super().__init__(name, help, labelnames)
        self.buckets = tuple(sorted(buckets))

    def observe(self, value: float, **labels: str) -> None:
        k = self._key(labels)
        st = self._children.get(k)
        if st is None:
            st = self._children[k] = [[0] * len(self.buckets), 0.0, 0]
        counts, _, _ = st  # type: ignore[misc]
        for i, b in enumerate(self.buckets):
            if value <= b:
                counts[i] += 1
        st[1] += value  # type: ignore[index]
        st[2] += 1  # type: ignore[index]

    def count(self, **labels: str) -> int:
        st = self._children.get(self._key(labels))
        return st[2] if st else 0  # type: ignore[index]

    def _samples(self) -> Iterable[str]:
        for k, st in sorted(self._children.items()):
            counts, total, n = st  # type: ignore[misc]
            for b, c in zip(self.buckets, counts):
                yield f"{self.name}_bucket{_labels(self.labelnames, k, 'le=' + chr(34) + _num(b) + chr(34))} {c}"
            yield f'{self.name}_bucket{_labels(self.labelnames, k, "le=" + chr(34) + "+Inf" + chr(34))} {n}'
            yield f"{self.name}_sum{_labels(self.labelnames, k)} {_num(total)}"
            yield f"{self.name}_count{_labels(self.labelnames, k)} {n}"


class Metrics:
    """Registry. ``counter/gauge/histogram`` are get-or-create by name."""

    def __init__(self) -> None:
        self._metrics: dict[str, _Metric] = {}

    def _get(self, cls: type[_Metric], name: str, help: str, labelnames: Sequence[str], **kw) -> _Metric:
        m = self._metrics.get(name)
        if m is None:
            m = self._metrics[name] = cls(name, help, labelnames, **kw)
        elif not isinstance(m, cls) or m.labelnames != tuple(labelnames):
            raise ValueError(f"metric {name} already registered with a different type or labels")
        return m

    def counter(self, name: str, help: str = "", labelnames: Sequence[str] = ()) -> Counter:
        return self._get(Counter, name, help, labelnames)  # type: ignore[return-value]

    def gauge(self, name: str, help: str = "", labelnames: Sequence[str] = ()) -> Gauge:
        return self._get(Gauge, name, help, labelnames)  # type: ignore[return-value]

    def histogram(
        self, name: str, help: str = "", labelnames: Sequence[str] = (), buckets: Sequence[float] = DEFAULT_BUCKETS
    ) -> Histogram:
        return self._get(Histogram, name, help, labelnames, buckets=buckets)  # type: ignore[return-value]

    def exposition(self) -> str:
        """Prometheus text format 0.0.4 (content type ``text/plain; version=0.0.4``)."""
        return "".join(m.expose() for _, m in sorted(self._metrics.items()))
