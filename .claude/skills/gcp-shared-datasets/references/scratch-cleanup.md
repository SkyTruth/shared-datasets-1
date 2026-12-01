# Standing scratch cleanup

The scheduled `Data / Scratch cleanup audit` workflow is the only standing automated
scratch cleanup. Its age-based abandonment policy covers all of `_scratch/`,
grouped into units of at most three path segments below `_scratch/`:
`pending-publishes/{asset-slug}/{proposal-id}/`, one realm of a WDPA build
(`wdpa-builds/{execution}/{asset-slug}/`), one release of translation debt
(`translation-debt/{asset-slug}/{release}/`), and any shallower file as its own
unit. `_scratch/README.md`, the `_scratch/` folder placeholder and the
`_scratch/cleanup-audit/` warning markers are never cleaned.

The audit writes a warning marker at `_scratch/cleanup-audit/{unit}.json` when
the newest object in a unit is 60 days old. At 90 days, the unit becomes a
deletion candidate only if that object's name, generation, and update time still
match the warning. A first warning after day 90 can become eligible on the next
audit. Historical content matches are not proof of completed publication, and
cleanup does not inspect PR status. Deletes use each listed object's exact
generation; the unit operation is not atomic. Dry-run reports list candidates
without writing markers or deleting objects.

Held review evidence is exempt and remains until explicit reviewed cleanup:

- EAMLIS `pending-publishes/eamlis-abandoned-mine-land-inventory/source-loss-{64-character SHA-256}`
  proposals. Successful publication retains the existing exact-promoted-source
  cleanup behavior.
- WDPA build units that contain `wdpa-builds/{execution}/{asset-slug}/identity-review.json`
  (see [WDPA identity review](../../../../docs/wdpa-identity-review.md)).
