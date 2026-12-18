"""OMEGA QD-Evolve: MAP-Elites Quality-Diversity Evolutionary Archive ($0 stdlib).

Replaces one-shot brainstorming with a persistent 2D behavioral niche grid
(AlphaEvolve arXiv:2506.13131 / OpenEvolve / Multi-Emitter MAP-Elites):
- Partitions the solution space into (bins_x * bins_y) behavioral niches
  (e.g., novelty x cost, or latency x simplicity).
- Each candidate is evaluated by an unfakeable numeric fitness score and enters
  its niche ONLY if the cell is empty or it strictly beats the incumbent elite.
- Samples parents from distinct occupied niches to maximize cross-pollination
  without context pollution.
"""

from __future__ import annotations

import json
import random
import time
from pathlib import Path
from typing import Any


class MAPElitesArchive:
    def __init__(
        self,
        archive_path: str | Path,
        *,
        bins_x: int = 5,
        bins_y: int = 5,
        axis_x_name: str = "novelty",
        axis_y_name: str = "simplicity",
    ) -> None:
        self.path = Path(archive_path)
        self.bins_x = max(2, int(bins_x))
        self.bins_y = max(2, int(bins_y))
        self.axis_x_name = axis_x_name
        self.axis_y_name = axis_y_name
        self.cells: dict[str, dict[str, Any]] = {}
        self.total_submissions: int = 0
        self.total_improvements: int = 0
        if self.path.exists():
            self._load()

    def _load(self) -> None:
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.bins_x = int(data.get("bins_x", self.bins_x))
        self.bins_y = int(data.get("bins_y", self.bins_y))
        self.axis_x_name = str(data.get("axis_x_name", self.axis_x_name))
        self.axis_y_name = str(data.get("axis_y_name", self.axis_y_name))
        self.cells = dict(data.get("cells", {}))
        self.total_submissions = int(data.get("total_submissions", 0))
        self.total_improvements = int(data.get("total_improvements", 0))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "bins_x": self.bins_x,
            "bins_y": self.bins_y,
            "axis_x_name": self.axis_x_name,
            "axis_y_name": self.axis_y_name,
            "total_submissions": self.total_submissions,
            "total_improvements": self.total_improvements,
            "cells": self.cells,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def _bin_index(self, val: float, bins: int) -> int:
        clamped = max(0.0, min(0.999999, float(val)))
        return int(clamped * bins)

    def submit(
        self,
        candidate_id: str,
        payload: Any,
        *,
        fitness: float,
        behavior_x: float,
        behavior_y: float,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Submit a candidate into its behavioral niche; keep strictly better elites."""
        bx = self._bin_index(behavior_x, self.bins_x)
        by = self._bin_index(behavior_y, self.bins_y)
        cell_key = f"{bx},{by}"
        self.total_submissions += 1

        incumbent = self.cells.get(cell_key)
        accepted = incumbent is None or float(fitness) > float(incumbent["fitness"])
        if accepted:
            self.total_improvements += 1
            self.cells[cell_key] = {
                "id": candidate_id,
                "cell": cell_key,
                "fitness": float(fitness),
                "behavior_x": float(behavior_x),
                "behavior_y": float(behavior_y),
                "payload": payload,
                "metadata": metadata or {},
                "ts": round(time.time(), 2),
            }
            self.save()

        return {
            "accepted": accepted,
            "cell": cell_key,
            "fitness": float(fitness),
            "incumbent_fitness": float(incumbent["fitness"]) if incumbent else None,
            "qd_score": self.qd_score(),
            "coverage": self.coverage(),
        }

    def qd_score(self) -> float:
        """Sum of elite fitnesses across all occupied niches."""
        return round(sum(float(c["fitness"]) for c in self.cells.values()), 4)

    def coverage(self) -> float:
        """Fraction of total behavioral niches occupied (0.0 to 1.0)."""
        return round(len(self.cells) / float(self.bins_x * self.bins_y), 4)

    def best_overall(self) -> dict[str, Any] | None:
        if not self.cells:
            return None
        return max(self.cells.values(), key=lambda c: float(c["fitness"]))

    def sample_diverse_parents(self, k: int = 2, *, seed: int | None = None) -> list[dict[str, Any]]:
        """Sample up to k elites from distinct occupied niches for clean crossbreeding."""
        elites = list(self.cells.values())
        if len(elites) <= k:
            return sorted(elites, key=lambda c: float(c["fitness"]), reverse=True)
        rng = random.Random(seed)
        return rng.sample(elites, k)

    def summary(self) -> dict[str, Any]:
        best = self.best_overall()
        return {
            "ok": True,
            "archive_path": str(self.path),
            "grid": f"{self.bins_x}x{self.bins_y}",
            "axes": [self.axis_x_name, self.axis_y_name],
            "occupied_niches": len(self.cells),
            "total_niches": self.bins_x * self.bins_y,
            "coverage": self.coverage(),
            "qd_score": self.qd_score(),
            "total_submissions": self.total_submissions,
            "total_improvements": self.total_improvements,
            "best_id": best["id"] if best else None,
            "best_fitness": best["fitness"] if best else None,
        }
