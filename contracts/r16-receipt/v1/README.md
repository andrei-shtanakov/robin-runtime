# R16 receipt, v1

Every attempt of the runner `r16_runner.py` leaves a file
`<state-dir>/receipts/<cycle_id>.json`, where `cycle_id` is the date of the
Tuesday on which the cycle starts (Tuesday 09:30 → the next Tuesday 09:30,
`Asia/Tbilisi`). The form is `schema.json` (JSON Schema 2020-12, closed);
the examples are in `examples/`. Design: `docs/superpowers/specs/2026-09-25-r16-runner-graduation-design.md`.

Two forms:
- **an executed attempt** (`execution: completed | failed`) — with `producer`,
  `revisions`, `coverage`, `statuses`, `problems`, `audit_tail`;
- **a miss** (`execution: missed`, `attempt: 0`) — a cycle that nobody ran;
  there is no data about it.

## Reading rules

- A cycle is closed = a file `<cycle_id>.json` with `ok: true`.
- `missed` means "nobody ran the cycle", not "it passed without findings".
- `ok: false` with `attempt < 3` — the cycle may still close; with
  `attempt = 3` — the runner gave up until the next cycle.
- `problems` > 0 with `ok: true` is a normal outcome: the findings were
  delivered to the `kb-freshness` issue in prograph-vault.
- `producer.host` is a label of the executor, not a SHA; it shows that the
  receipts were written by one executor.
- `delivery.action: dry-run` does not occur in the files: a dry run does not
  write a receipt.
- A timestamp without an offset (`started_at`, `finished_at`, `noted_at` in
  the files transferred from the Mac, `missed` ones included) means
  `Asia/Tbilisi`. The devtools runner writes only timestamps with an offset.

## Receipts before the contract

The receipts directory moves from the Mac to the VPS as a whole (spec §2.1).
Some of the files written on the Mac by the former runner are **history before
the contract**:
- **an executed attempt before the handover** (`execution: completed | failed`)
  carries `schema_version: 1`, but has no `producer.host` and its timestamps
  have no offset (such a timestamp means `Asia/Tbilisi`). It does not conform
  to the v1 schema;
- `legacy/` — an even earlier format, the runner does not read it.

The runner reads these files as before (the issue number, the attempt counter,
the boundary of misses). The sign of history before the contract is **an
executed attempt** (`execution: completed | failed`) without `producer.host`;
a consumer does not reject such a file as corrupted. `missed` receipts do not
fall under this rule and are always checked against the schema: `producer` is
forbidden in their form by the schema, so the absence of `producer.host` in
them is the norm, not a sign of history; the `missed` receipts written on the
Mac conform to the schema. The first receipt written on the VPS and all later
ones conform to the schema.

## Evolution

The schema is closed, and consumers hold a pinned copy. Therefore **any**
change of the form, even a new optional field, is a new version:
1. `v2/` appears next to `v1/`; `v1/` is not changed;
2. the consumer vendors `v2/` and accepts both versions;
3. only after the consumer's confirmation does the runner write `schema_version: 2`.

`schema_version` in a receipt always equals the number of the directory under
which it is valid.
