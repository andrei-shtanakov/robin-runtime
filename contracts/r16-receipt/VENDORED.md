# R16 receipt contract — vendored pinned copy

Source: `andrei-shtanakov/devtools`, `contracts/r16-receipt/v1/` @ `5954925`
(devtools#399, devtools#382; README translated to English in devtools#864 — the
receipt form, `schema.json` and the examples are unchanged since `757ea5f`).
Consumed by `src/robin/external_checks.py`.

`v1/` is byte-identical to the source; `tests/test_external_checks.py` pins the
hashes below. Never edit `v1/` in place: a new upstream version arrives as a
sibling `v2/`, Robin accepts both, and only then is the runner told it may write
`schema_version: 2` (README §Evolution).

That rule is about the receipt form. A docs-only upstream change of `v1/` (as in
devtools#864) is re-vendored in place: copy the files from the pinned devtools
commit unmodified (`git show <sha>:contracts/r16-receipt/v1/<file>`) and update the
commit and the hashes here. The test checks the copy against this list, not against
devtools, so fidelity to the source rests on that procedure.

```
e59bc5d17dbd737ab0b8bc37b04f59d6623acc7900012ff0eb3536e3dd829420  v1/schema.json
869b25a37d2c12fda90a146d850439cd6d51d9b71eed800f6c79ecc915e70eb5  v1/README.md
9bad1a8aa0eb4bc692809a98755e1bfe630f7fa69ee8ab110cb66094e8f39936  v1/examples/completed-ok.json
cf93585212c535fe83fed4cc16c39154373247ef7a7aefca99215fe14336d538  v1/examples/failed.json
4396e0e64abffe098b01acbe1a7e9e9643ffdb5f8e53225077dccd362296b428  v1/examples/missed.json
```
