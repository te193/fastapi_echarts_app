"""Shared metric bands and transitions for diagnostics."""
from __future__ import annotations

from typing import Any
from .dashboard_values import (
    to_float,
)


class ComparisonMetrics:
    def _margin_layer(self, margin: float | None) -> str:
        if margin is None:
            return "\u65e0\u6bdb\u5229"
        if margin == 0:
            return "\u65e0\u6bdb\u5229"
        if margin < 0:
            return "<0%"
        if margin < 0.10:
            return "0-10%"
        if margin < 0.15:
            return "10-15%"
        if margin < 0.25:
            return "15-25%"
        if margin < 0.35:
            return "25-35%"
        return ">35%"

    def _rank_layer(self, rank: int | None) -> str:
        if not rank or rank <= 0:
            return "无排名"
        if rank <= 50:
            return "1-50"
        if rank <= 100:
            return "51-100"
        if rank <= 200:
            return "101-200"
        if rank <= 500:
            return "201-500"
        return ">500"

    def _apply_transition_filter(self, items: list[dict[str, Any]], raw_filter: str | None) -> list[dict[str, Any]]:
        if not raw_filter or ":" not in raw_filter or "|" not in raw_filter:
            return items
        kind, value = raw_filter.split(":", 1)
        previous_layer, recent_layer = value.split("|", 1)
        if kind == "margin":
            return [
                item for item in items
                if item.get("previous_margin_layer") == previous_layer
                and item.get("recent_margin_layer") == recent_layer
            ]
        if kind == "rank":
            return [
                item for item in items
                if item.get("previous_rank_layer") == previous_layer
                and item.get("recent_rank_layer") == recent_layer
            ]
        return items

    def _transition_analysis(
        self,
        items: list[dict[str, Any]],
        previous_key: str,
        recent_key: str,
        layers: list[str],
        improvement_order: list[str],
    ) -> dict[str, Any]:
        previous_counts = {layer: 0 for layer in layers}
        recent_counts = {layer: 0 for layer in layers}
        link_counts: dict[tuple[str, str], int] = {}
        improvement_index = {layer: index for index, layer in enumerate(improvement_order)}
        summary = {"improved": 0, "worsened": 0, "stable": 0, "missing": 0}

        for item in items:
            previous_layer = item.get(previous_key) or layers[0]
            recent_layer = item.get(recent_key) or layers[0]
            previous_counts.setdefault(previous_layer, 0)
            recent_counts.setdefault(recent_layer, 0)
            previous_counts[previous_layer] += 1
            recent_counts[recent_layer] += 1
            link_counts[(previous_layer, recent_layer)] = link_counts.get((previous_layer, recent_layer), 0) + 1

            if previous_layer not in improvement_index or recent_layer not in improvement_index:
                summary["missing"] += 1
            elif improvement_index[recent_layer] > improvement_index[previous_layer]:
                summary["improved"] += 1
            elif improvement_index[recent_layer] < improvement_index[previous_layer]:
                summary["worsened"] += 1
            else:
                summary["stable"] += 1

        total = max(len(items), 1)
        rows = []
        for layer in layers:
            previous_count = previous_counts.get(layer, 0)
            recent_count = recent_counts.get(layer, 0)
            rows.append(
                {
                    "layer": layer,
                    "previous_count": previous_count,
                    "recent_count": recent_count,
                    "delta": recent_count - previous_count,
                    "share": round(recent_count / total, 4),
                }
            )

        nodes = (
            [{"name": f"\u200b{layer}", "layer": layer, "period": "previous", "value": previous_counts.get(layer, 0)} for layer in layers]
            + [{"name": f"\u200c{layer}", "layer": layer, "period": "recent", "value": recent_counts.get(layer, 0)} for layer in layers]
        )
        nodes = [node for node in nodes if node["value"] > 0]
        links = [
            {
                "source": f"\u200b{source}",
                "target": f"\u200c{target}",
                "value": value,
                "transition_filter": f"{source}|{target}",
            }
            for (source, target), value in sorted(link_counts.items(), key=lambda pair: (-pair[1], pair[0][0], pair[0][1]))
            if value > 0
        ]
        return {"nodes": nodes, "links": links, "rows": rows, "summary": summary}

    def _top_dimension(self, items: list[dict[str, Any]], key: str, value_key: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        grouped: dict[str, dict[str, Any]] = {}
        for item in items:
            name = str(item.get(key) or "-")
            bucket = grouped.setdefault(name, {"name": name, "count": 0, "value": 0.0})
            bucket["count"] += 1
            if value_key:
                bucket["value"] += to_float(item.get(value_key))
        return sorted(grouped.values(), key=lambda row: (-row["value"], -row["count"], row["name"]))[:limit]

    def _type_distribution(self, summary: dict[str, int], labels: dict[str, str], total: int) -> list[dict[str, Any]]:
        denominator = max(total, 1)
        return [
            {
                "key": key,
                "label": labels.get(key, key),
                "count": count,
                "share": round(count / denominator, 4),
            }
            for key, count in summary.items()
        ]
