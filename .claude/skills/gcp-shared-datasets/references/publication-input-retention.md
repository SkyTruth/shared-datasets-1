# Publication input retention

`Data / Publication input retention` runs weekly on main as
`shared-datasets-retention` in the protected production environment. It
expires generation-matched checkpoint copies 90 days after a newer release
commits. Manual dispatch defaults to a dry run. Review the job summary for
upcoming expirations, holds, orphans and anomalies.

Set an asset hold by adding its slug to `holds` in
`catalog/publication-input-retention.json` through review. Active publication
claims and MPAtlas source-quality owners pause expiry. Current and newer
releases, incomplete receipts, adoption evidence, referenced reusable staged
inputs and unowned objects are retained. Receipts and control records remain
available for verification and recovery.
