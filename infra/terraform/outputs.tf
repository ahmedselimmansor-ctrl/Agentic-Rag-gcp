output "backend_url" {
  value = google_cloud_run_v2_service.backend.uri
}

output "frontend_url" {
  value = google_cloud_run_v2_service.frontend.uri
}

output "sql_connection" {
  value = google_sql_database_instance.rag.connection_name
}

output "uploads_bucket" {
  value = google_storage_bucket.uploads.name
}
