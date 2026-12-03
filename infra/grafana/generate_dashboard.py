"""Regenerate dashboards/v1-metrics.json: python infra/grafana/generate_dashboard.py"""

import json
from pathlib import Path

PANELS = [
    ("satisfied_minutes_per_drive", "Satisfied minutes per drive", "min", None),
    ("early_skip_rate", "Early-skip rate (skip < 15 s / shown)", "percentunit", 1),
    ("completion_rate", "Completion rate (>= 90% played / shown)", "percentunit", 1),
    ("segments_to_first_completion", "Segments before first completion", "none", None),
    ("week4_retention", "Week-4 retention (cohort signed up 28 days earlier)", "percentunit", 1),
    ("screen_touches_per_drive_hour", "Screen touches while moving, per drive hour", "none", None),
    ("voice_command_success_rate", "Voice command success rate", "percentunit", 1),
    ("drives", "Drives per day", "none", None),
]
DS = {"type": "grafana-postgresql-datasource", "uid": "podtok-postgres"}


def panel(i: int, metric: str, title: str, unit: str, maximum: float | None) -> dict:
    sql = (
        f'SELECT day::timestamptz AS time, value AS "{metric}", sample_size AS "n"\n'
        f"FROM daily_metrics\nWHERE metric = '{metric}' AND $__timeFilter(day::timestamptz)\n"
        "ORDER BY 1"
    )
    defaults = {"unit": unit, "min": 0, "custom": {"drawStyle": "line", "showPoints": "always"}}
    if maximum is not None:
        defaults["max"] = maximum
    return {
        "id": i + 1,
        "type": "timeseries",
        "title": title,
        "datasource": DS,
        "gridPos": {"h": 8, "w": 12, "x": (i % 2) * 12, "y": (i // 2) * 8},
        "fieldConfig": {
            "defaults": defaults,
            # Sample size is shown in the tooltip, not drawn.
            "overrides": [
                {
                    "matcher": {"id": "byName", "options": "n"},
                    "properties": [
                        {
                            "id": "custom.hideFrom",
                            "value": {"viz": True, "legend": True, "tooltip": False},
                        },
                        {"id": "unit", "value": "none"},
                    ],
                }
            ],
        },
        "options": {"tooltip": {"mode": "multi"}, "legend": {"displayMode": "list"}},
        "targets": [
            {
                "refId": "A",
                "datasource": DS,
                "format": "time_series",
                "rawQuery": True,
                "rawSql": sql,
                "editorMode": "code",
            }
        ],
    }


dashboard = {
    "uid": "podtok-v1-metrics",
    "title": "pod_tok v1 success metrics",
    "description": "Daily metrics written by `podtok-analytics compute` (table daily_metrics).",
    "schemaVersion": 39,
    "time": {"from": "now-30d", "to": "now"},
    "refresh": "",
    "tags": ["podtok"],
    "panels": [panel(i, *p) for i, p in enumerate(PANELS)],
}
out = Path(__file__).parent / "dashboards" / "v1-metrics.json"
out.write_text(json.dumps(dashboard, indent=2) + "\n")
print(f"wrote {out}")
