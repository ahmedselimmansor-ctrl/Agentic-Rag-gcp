output "frontend_url" {
  value       = google_cloud_run_v2_service.frontend.uri
  description = "Public application URL"
}

output "backend_url" {
  value       = google_cloud_run_v2_service.backend.uri
  description = "API URL. Not publicly invokable unless expose_backend_publicly is set."
}

output "sql_connection_name" {
  value       = google_sql_database_instance.rag.connection_name
  description = "Pass to cloud-sql-proxy to run migrations"
}

output "uploads_bucket" {
  value = google_storage_bucket.uploads.name
}

output "vpc_connector" {
  value       = google_vpc_access_connector.connector.id
  description = "Attach the migration job to this to reach the private database"
}

output "runtime_service_account" {
  value = google_service_account.run.email
}

output "next_steps" {
  value = <<-EOT

    1. Run migrations (the containers deliberately do not, to avoid a
       multi-replica race on startup):

         gcloud run jobs execute luna-migrate --region ${var.region} --wait

       or locally through the proxy:

         cloud-sql-proxy ${google_sql_database_instance.rag.connection_name} &
         cd backend && alembic upgrade head

    2. Create the first account. It is automatically the administrator:

         curl -X POST ${google_cloud_run_v2_service.frontend.uri}/api/auth/register \
           -H 'content-type: application/json' \
           -d '{"email":"you@example.com","password":"<a strong password>"}'

    3. If ALLOW_REGISTRATION was left on, turn it off now and re-apply.
  EOT
}
