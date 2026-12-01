locals {
  publication_retention_roots = [
    "100-geographic-reference/130-protected-areas/mpatlas-zone-assessments",
    "100-geographic-reference/130-protected-areas/wdpa-marine",
    "100-geographic-reference/130-protected-areas/wdpa-terrestrial",
    "200-imagery-derived/250-weather-climate/ims-sea-ice-extent",
  ]
  publication_retention_prefix = "projects/_/buckets/${var.bucket_name}/objects/"
  publication_retention_reads = join(" || ", [
    for root in local.publication_retention_roots :
    "resource.name.startsWith('${local.publication_retention_prefix}${root}/publications/')"
  ])
  publication_retention_deletes = join(" || ", [
    for root in local.publication_retention_roots :
    "resource.name.startsWith('${local.publication_retention_prefix}${root}/publications/inputs/')"
  ])
}

resource "google_project_iam_custom_role" "github_retention_delete" {
  project     = var.project_id
  role_id     = "sharedDatasetsGithubRetentionDelete"
  title       = "Protected GitHub publication input retention delete"
  permissions = ["storage.objects.delete"]
}

resource "google_project_iam_member" "github_retention_delete" {
  project = var.project_id
  role    = google_project_iam_custom_role.github_retention_delete.name
  member  = google_service_account.github_job["retention"].member
  condition {
    title      = "superseded_publication_inputs"
    expression = "(${local.publication_retention_deletes}) && !resource.name.endsWith('.catalog.json')"
  }
}
