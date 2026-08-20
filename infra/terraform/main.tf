terraform {
  required_version = ">= 1.6.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

provider "google" {
  project = var.project
  region  = var.region
}

locals {
  apis = [
    "run.googleapis.com",
    "sqladmin.googleapis.com",
    "secretmanager.googleapis.com",
    "artifactregistry.googleapis.com",
    "storage.googleapis.com",
    "cloudbuild.googleapis.com",
    "vpcaccess.googleapis.com",
    "compute.googleapis.com",
  ]
}

resource "google_project_service" "apis" {
  for_each           = toset(local.apis)
  service            = each.value
  disable_on_destroy = false
}

resource "google_sql_database_instance" "rag" {
  name             = "luna-pg"
  database_version = "POSTGRES_16"
  region           = var.region
  depends_on       = [google_project_service.apis]
  settings {
    tier              = "db-custom-2-8192"
    availability_type = "ZONAL"
    disk_size         = 20
    database_flags {
      name  = "cloudsql.enable_pgvector"
      value = "on"
    }
    ip_configuration {
      ipv4_enabled = true
    }
    backup_configuration {
      enabled = true
    }
  }
  deletion_protection = false
}

resource "google_sql_database" "rag" {
  name     = "agentic_rag"
  instance = google_sql_database_instance.rag.name
}

resource "google_sql_user" "rag" {
  name     = "rag"
  instance = google_sql_database_instance.rag.name
  password = var.db_password
}

resource "google_storage_bucket" "uploads" {
  name                        = "${var.project}-luna-uploads"
  location                    = var.region
  uniform_bucket_level_access = true
}

resource "google_artifact_registry_repository" "luna" {
  location      = var.region
  repository_id = "luna"
  format        = "DOCKER"
  depends_on    = [google_project_service.apis]
}

resource "google_secret_manager_secret" "openai" {
  secret_id = "openai-api-key"
  replication { auto {} }
}

resource "google_secret_manager_secret" "dashscope" {
  secret_id = "dashscope-api-key"
  replication { auto {} }
}

resource "google_secret_manager_secret" "dburl" {
  secret_id = "database-url"
  replication { auto {} }
}

resource "google_secret_manager_secret_version" "openai" {
  count       = var.openai_api_key == "" ? 0 : 1
  secret      = google_secret_manager_secret.openai.id
  secret_data = var.openai_api_key
}

resource "google_secret_manager_secret_version" "dashscope" {
  count       = var.dashscope_api_key == "" ? 0 : 1
  secret      = google_secret_manager_secret.dashscope.id
  secret_data = var.dashscope_api_key
}

resource "google_secret_manager_secret_version" "dburl" {
  secret = google_secret_manager_secret.dburl.id
  secret_data = format(
    "postgresql+psycopg://rag:%s@/%s?host=/cloudsql/%s",
    var.db_password,
    google_sql_database.rag.name,
    google_sql_database_instance.rag.connection_name,
  )
}

resource "google_service_account" "run" {
  account_id   = "luna-run"
  display_name = "Luna Cloud Run"
}

resource "google_project_iam_member" "run_sql" {
  project = var.project
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.run.email}"
}

resource "google_project_iam_member" "run_secrets" {
  project = var.project
  role    = "roles/secretmanager.secretAccessor"
  member  = "serviceAccount:${google_service_account.run.email}"
}

resource "google_storage_bucket_iam_member" "run_gcs" {
  bucket = google_storage_bucket.uploads.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.run.email}"
}

resource "google_cloud_run_v2_service" "backend" {
  name     = "luna-backend"
  location = var.region
  depends_on = [
    google_project_service.apis,
    google_artifact_registry_repository.luna,
  ]

  template {
    service_account = google_service_account.run.email
    scaling {
      min_instance_count = 0
      max_instance_count = 4
    }
    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [google_sql_database_instance.rag.connection_name]
      }
    }
    containers {
      image = "${var.region}-docker.pkg.dev/${var.project}/luna/backend:latest"
      ports { container_port = 8000 }
      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }
      env {
        name = "DATABASE_URL"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.dburl.secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "OPENAI_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.openai.secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "DASHSCOPE_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.dashscope.secret_id
            version = "latest"
          }
        }
      }
      env {
        name  = "GCS_BUCKET"
        value = google_storage_bucket.uploads.name
      }
      env {
        name  = "GCP_PROJECT"
        value = var.project
      }
      env {
        name  = "OPENAI_MODEL"
        value = "gpt-5.6"
      }
    }
  }
}

resource "google_cloud_run_v2_service" "frontend" {
  name     = "luna-frontend"
  location = var.region
  depends_on = [google_project_service.apis]

  template {
    containers {
      image = "${var.region}-docker.pkg.dev/${var.project}/luna/frontend:latest"
      ports { container_port = 80 }
    }
  }
}

resource "google_cloud_run_v2_service_iam_member" "backend_public" {
  name     = google_cloud_run_v2_service.backend.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

resource "google_cloud_run_v2_service_iam_member" "frontend_public" {
  name     = google_cloud_run_v2_service.frontend.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}
