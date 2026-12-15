"""Change journal: change records from informer events (data-formats §8, ADR-0009).

A pure library. `record.build_record` turns one cache event (reduced old and new objects plus the
cache's hidden-value digests) into a `kubepulse-change/v1` record or None. The leader-only recorder
that stores records and publishes `change.recorded` lives in `kubepulse.service.journal`.

Modules: `hidden` (keyed digests of values reduction hides), `diff` (comparable forms, JSON Patch
with `before` values, named field paths), `summary` (one rule per field family), `attribution`
(manager, actor and time from managedFields), `record` (skip rules, categories, ids).
"""
