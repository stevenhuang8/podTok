# Task 24: Analytics pipeline (v1 success metrics)

**Status:** done · **Depends on:** 15

## What was built

- A new workspace package, **`services/analytics`** (`podtok_analytics`), with the CLI
  `podtok-analytics`:
  - `compute [--date YYYY-MM-DD] [--days N]` computes and upserts metrics. The default is
    yesterday (UTC).
  - `report [--date] [--days 14]` prints the stored metrics as a day-by-metric table.
- **`make metrics`** runs compute for yesterday and then report. Use `DAYS=30 make metrics`
  to backfill.
- **A new table, `daily_metrics`** (`day`, `metric`, `value` nullable, `sample_size`,
  `computed_at`), with primary key `(day, metric)` and migration `86d0f43e7069`.
- **A Grafana dashboard** in docker-compose (`grafana/grafana-oss:12.0.2`, port 3000,
  `GRAFANA_PORT`). The Postgres datasource and the "pod_tok v1 success metrics" dashboard
  are provisioned from files, and the dashboard is the home page. It has one time-series
  panel per metric, with the sample size in the tooltip.

## Metrics

All metrics for day D cover the **drive sessions that started on D (UTC)**, including their
events after midnight. A **play** is one segment within one session: all of that segment's
events in the session are folded together.

| Metric (`daily_metrics.metric`) | Definition | `sample_size` |
| --- | --- | --- |
| `satisfied_minutes_per_drive` | mean over drives of Σ listened seconds / 60 for *satisfied* plays: completed, with no `not_for_me` and no skip under 30 s | drives |
| `early_skip_rate` | plays with a skip under 15 s / plays | plays |
| `completion_rate` | completed plays / plays; *completed* = a `complete` event or max `seconds_played` ≥ 90% of segment duration | plays |
| `segments_to_first_completion` | mean, over drives with at least one completion, of segments started before the first completed one | drives with a completion |
| `week4_retention` | share of users who signed up on D−28 with a drive in [sign-up + 21 d, sign-up + 28 d) | cohort size |
| `screen_touches_per_drive_hour` | events with `metadata.input == "touch"` and `vehicle_moving` true / total hours of ended drives | ended drives |
| `voice_command_success_rate` | `voice_command` events with `metadata.success == true` / all `voice_command` events | commands |
| `drives` | number of drives | drives |

## How

- **`metrics.py`** is pure Python with no DB:
  - `Event` / `Drive` dataclasses;
  - `plays()` folds events into `Play`s (max `seconds_played`, complete, early or
    unsatisfying skip, not-for-me);
  - `drive_metrics()` and `week4_retention()`.
- **`job.py`:**
  - `load_drives` reads the day's sessions, their events and the segment durations from
    Postgres;
  - `compute_week4_retention` queries the D−28 cohort and its sessions;
  - `store_day` upserts with `ON CONFLICT (day, metric) DO UPDATE`.
- **`infra/grafana/generate_dashboard.py`** writes `dashboards/v1-metrics.json`. Panels are
  edited in the script, not the JSON.
- **Tests:**
  - `test_metrics.py`: two drives computed by hand (every metric checked), duplicate
    events, empty / all-skip / no-completion drives, unended and over-long drives, the
    retention window boundaries.
  - `test_job.py`: computing from the DB, including a drive that crosses midnight and the
    next day's drive being excluded; upserts being idempotent; an empty day; retention from
    the DB; the CLI.
- **Verified live:** `make metrics` against the dev DB, Grafana up and healthy, the dashboard
  provisioned, and a panel's SQL run through Grafana's `/api/ds/query` returning rows.

## Decisions

- **Metrics are computed in Python over a day's drives, not in SQL.** The definitions are
  easier to read, and the tests can check hand-computed values. At prototype volume a day's
  events fit in memory easily. If volume grows, move the aggregation into SQL; the
  definitions are the spec to match.
- **Read from Postgres `playback_events`, not the Redis stream.** Postgres is the durable,
  de-duplicated record. The stream is best-effort and capped (task 15).
- **Attribute everything to the day the drive started**, so a drive across midnight isn't
  split and every metric for a day describes the same set of drives.
- **Per-play counting, not per-event.** The spec's formulas count events, so duplicate or
  repeated `skip`/`complete` events would inflate them. Folding by (session, segment) makes
  the rates real proportions (0–1).
- **"Shown" means any event for the segment**, not only a `shown` event, so a play is
  counted even if the client missed logging `shown`.
- **`seconds_played` is treated as cumulative within a play** (the max is used). The player
  in task 21 should send cumulative values.
- **Satisfied minutes count the listened seconds of satisfied plays** (capped at the segment
  duration; the full duration for a `complete` event without seconds). Drives with zero
  satisfied plays count as 0, so they pull the mean down.
- **Week-4 retention uses the D−28 cohort** (not D−27), so every cohort member's window has
  closed by the end of D and the number is final when computed.
- **The two mobile-only metrics depend on how the client logs events.** There are no
  separate touch analytics. Instead, the app should tag any event triggered by a screen
  touch with `metadata.input = "touch"`, and voice commands with `metadata.success`. This is
  a contract for task 21.
- **Drive hours** come from ended sessions only, each capped at 12 h to limit damage from
  bad timestamps. They include parked time, because there is no per-second motion data.
- **`value` is null when there's no denominator** (e.g. no voice commands), so a missing
  value is never confused with a real 0. `sample_size` is always stored so small samples
  can be discounted.
- **Grafana rather than a custom page.** Admin auth doesn't exist yet (that comes with the
  review tool, task 7). The local Grafana is anonymous read-only plus admin/admin, which is
  only for local development.
- **Scheduling is left to the deployment** (cron or a scheduler running `make metrics` /
  `podtok-analytics compute` daily). Re-running a day is safe.
