terraform {
  required_version = ">= 1.6.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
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
    "servicenetworking.googleapis.com",
    "compute.googleapis.com",
  ]

  image_base = "${var.region}-docker.pkg.dev/${var.project}/luna"
}

resource "google_project_service" "apis" {
  for_each           = toset(local.apis)
  service            = each.value
  disable_on_destroy = false
}

# ── application secret ───────────────────────────────────────────────────────
# Generated rather than accepted as a variable, so the JWT signing key never
# passes through a tfvars file or a shell history.
resource "random_password" "app_secret" {
  length  = 64
  special = false
}

# ── networking ───────────────────────────────────────────────────────────────
# Cloud SQL gets a private IP only. A public IPv4 on the database is the single
# most common way a managed Postgres ends up exposed to credential stuffing.

resource "google_compute_network" "vpc" {
  name                    = "luna-vpc"
  auto_create_subnetworks = false
  depends_on              = [google_project_service.apis]
}

resource "google_compute_subnetwork" "subnet" {
  name          = "luna-subnet"
  ip_cidr_range = "10.20.0.0/24"
  region        = var.region
  network       = google_compute_network.vpc.id
  # Required for Private Google Access from the connector subnet.
  private_ip_google_access = true
}

resource "google_compute_global_address" "private_ip" {
  name          = "luna-private-ip"
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = 16
  network       = google_compute_network.vpc.id
}

resource "google_service_networking_connection" "private_vpc" {
  network                 = google_compute_network.vpc.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.private_ip.name]
  depends_on              = [google_project_service.apis]
}

# Lets Cloud Run reach the private Cloud SQL IP and egress to the model APIs.
resource "google_vpc_access_connector" "connector" {
  name          = "luna-connector"
  region        = var.region
  ip_cidr_range = "10.21.0.0/28"
  network       = google_compute_network.vpc.name
  min_instances = 2
  max_instances = 3
  depends_on    = [google_project_service.apis]
}

# ── database ─────────────────────────────────────────────────────────────────

resource "random_password" "db" {
  length  = 32
  special = false
}

resource "google_sql_database_instance" "rag" {
  name             = "luna-pg"
  database_version = "POSTGRES_16"
  region           = var.region
  depends_on = [
    google_project_service.apis,
    google_service_networking_connection.private_vpc,
  ]

  settings {
    tier              = var.db_tier
    availability_type = var.environment == "production" ? "REGIONAL" : "ZONAL"
    disk_size         = var.db_disk_size
    disk_autoresize   = true

    database_flags {
      name  = "cloudsql.enable_pgvector"
      value = "on"
    }
    # Surfaces the slow retrieval queries that HNSW tuning is meant to fix.
    database_flags {
      name  = "cloudsql.enable_pg_stat_statements"
      value = "on"
    }

    ip_configuration {
      ipv4_enabled                                  = false
      private_network                               = google_compute_network.vpc.id
      enable_private_path_for_google_cloud_services = true
      ssl_mode                                      = "ENCRYPTED_ONLY"
    }

    backup_configuration {
      enabled                        = true
      start_time                     = "03:00"
      point_in_time_recovery_enabled = true
      transaction_log_retention_days = 7
      backup_retention_settings {
        retained_backups = var.environment == "production" ? 30 : 7
      }
    }

    maintenance_window {
      day          = 7
      hour         = 4
      update_track = "stable"
    }

    insights_config {
      query_insights_enabled = true
      query_string_length    = 1024
    }
  }

  # A `terraform destroy` must not be able to silently delete production data.
  deletion_protection = var.environment == "production"
}

resource "google_sql_database" "rag" {
  name     = "agentic_rag"
  instance = google_sql_database_instance.rag.name
}

resource "google_sql_user" "rag" {
  name     = "rag"
  instance = google_sql_database_instance.rag.name
  password = random_password.db.result
}

# ── storage ──────────────────────────────────────────────────────────────────

resource "google_storage_bucket" "uploads" {
  name                        = "${var.project}-luna-uploads"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  versioning {
    enabled = true
  }

  lifecycle_rule {
    condition {
      age                = 30
      with_state         = "ARCHIVED"
    }
    action {
      type = "Delete"
    }
  }
}

resource "google_artifact_registry_repository" "luna" {
  location      = var.region
  repository_id = "luna"
  format        = "DOCKER"
  depends_on    = [google_project_service.apis]

  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 10
    }
  }
}

# ── secrets ──────────────────────────────────────────────────────────────────

locals {
  secrets = {
    "openai-api-key"    = var.openai_api_key
    "dashscope-api-key" = var.dashscope_api_key
    "tavily-api-key"    = var.tavily_api_key
  }
}

resource "google_secret_manager_secret" "keys" {
  for_each  = local.secrets
  secret_id = each.key
  replication { auto {} }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "keys" {
  # Only create a version when a value was supplied; otherwise the secret is
  # left empty for an operator to populate out of band.
  for_each    = { for k, v in local.secrets : k => v if v != "" }
  secret      = google_secret_manager_secret.keys[each.key].id
  secret_data = each.value
}

resource "google_secret_manager_secret" "app_secret" {
  secret_id = "app-secret-key"
  replication { auto {} }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "app_secret" {
  secret      = google_secret_manager_secret.app_secret.id
  secret_data = random_password.app_secret.result
}

resource "google_secret_manager_secret" "dburl" {
  secret_id = "database-url"
  replication { auto {} }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "dburl" {
  secret = google_secret_manager_secret.dburl.id
  secret_data = format(
    "postgresql+psycopg://rag:%s@/%s?host=/cloudsql/%s",
    random_password.db.result,
    google_sql_database.rag.name,
    google_sql_database_instance.rag.connection_name,
  )
}

# ── identity ─────────────────────────────────────────────────────────────────

resource "google_service_account" "run" {
  account_id   = "luna-run"
  display_name = "Luna Cloud Run runtime"
}

resource "google_project_iam_member" "run_sql" {
  project = var.project
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.run.email}"
}

# Scoped per secret rather than granted project-wide, so the runtime cannot read
# unrelated secrets that happen to live in the same project.
resource "google_secret_manager_secret_iam_member" "run_keys" {
  for_each  = google_secret_manager_secret.keys
  secret_id = each.value.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.run.email}"
}

resource "google_secret_manager_secret_iam_member" "run_dburl" {
  secret_id = google_secret_manager_secret.dburl.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.run.email}"
}

resource "google_secret_manager_secret_iam_member" "run_app_secret" {
  secret_id = google_secret_manager_secret.app_secret.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.run.email}"
}

# objectAdmin, not admin: the runtime uploads and reads objects but must not be
# able to reconfigure or delete the bucket.
resource "google_storage_bucket_iam_member" "run_gcs" {
  bucket = google_storage_bucket.uploads.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.run.email}"
}

# ── backend ──────────────────────────────────────────────────────────────────

resource "google_cloud_run_v2_service" "backend" {
  name     = "luna-backend"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER_OR_ALL"

  depends_on = [
    google_project_service.apis,
    google_artifact_registry_repository.luna,
  ]

  template {
    service_account = google_service_account.run.email
    # A chat turn can legitimately take minutes; the 5 minute default cuts
    # long generations off mid-stream.
    timeout = "${var.request_timeout_seconds}s"

    scaling {
      # >0 in production: a cold start on a streaming endpoint shows up as a
      # multi-second stall before the first token.
      min_instance_count = var.environment == "production" ? 1 : 0
      max_instance_count = var.max_instances
    }

    vpc_access {
      connector = google_vpc_access_connector.connector.id
      egress    = "PRIVATE_RANGES_ONLY"
    }

    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [google_sql_database_instance.rag.connection_name]
      }
    }

    containers {
      image = "${local.image_base}/backend:${var.image_tag}"
      ports { container_port = 8000 }

      resources {
        limits = {
          cpu    = var.backend_cpu
          memory = var.backend_memory
        }
        # SSE streams hold a request open while idle; without always-allocated
        # CPU the instance is throttled between tokens.
        cpu_idle          = false
        startup_cpu_boost = true
      }

      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }

      startup_probe {
        http_get { path = "/health" }
        initial_delay_seconds = 5
        period_seconds        = 5
        failure_threshold     = 12
      }

      liveness_probe {
        http_get { path = "/health" }
        period_seconds    = 30
        failure_threshold = 3
      }

      env {
        name  = "APP_ENV"
        value = var.environment
      }
      env {
        name  = "CORS_ORIGINS"
        value = var.frontend_origin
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
        name  = "GCP_REGION"
        value = var.region
      }
      env {
        name  = "OPENAI_MODEL"
        value = var.openai_model
      }
      env {
        name  = "DASHSCOPE_REGION"
        value = var.dashscope_region
      }
      env {
        name  = "ALLOW_REGISTRATION"
        value = tostring(var.allow_registration)
      }
      env {
        name  = "WEB_CONCURRENCY"
        value = tostring(var.web_concurrency)
      }

      dynamic "env" {
        for_each = {
          DATABASE_URL      = google_secret_manager_secret.dburl.secret_id
          SECRET_KEY        = google_secret_manager_secret.app_secret.secret_id
          OPENAI_API_KEY    = google_secret_manager_secret.keys["openai-api-key"].secret_id
          DASHSCOPE_API_KEY = google_secret_manager_secret.keys["dashscope-api-key"].secret_id
          TAVILY_API_KEY    = google_secret_manager_secret.keys["tavily-api-key"].secret_id
        }
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = env.value
              version = "latest"
            }
          }
        }
      }
    }
  }
}

# ── frontend ─────────────────────────────────────────────────────────────────

resource "google_cloud_run_v2_service" "frontend" {
  name       = "luna-frontend"
  location   = var.region
  ingress    = "INGRESS_TRAFFIC_ALL"
  depends_on = [google_project_service.apis]

  template {
    scaling {
      min_instance_count = var.environment == "production" ? 1 : 0
      max_instance_count = var.max_instances
    }

    containers {
      image = "${local.image_base}/frontend:${var.image_tag}"
      ports { container_port = 8080 }

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
      }

      env {
        name  = "BACKEND_URL"
        value = google_cloud_run_v2_service.backend.uri
      }
      env {
        name  = "PORT"
        value = "8080"
      }
    }
  }
}

# ── access ───────────────────────────────────────────────────────────────────
# The frontend is public because it serves the login page. The backend is NOT:
# it is reachable only by the frontend's service account, so the API cannot be
# hit directly from the internet even before application auth runs.

resource "google_cloud_run_v2_service_iam_member" "frontend_public" {
  name     = google_cloud_run_v2_service.frontend.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

resource "google_cloud_run_v2_service_iam_member" "backend_from_frontend" {
  name     = google_cloud_run_v2_service.backend.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.run.email}"
}

# Opt-in escape hatch for calling the API directly (harness --live, curl).
# Defaults to off; turning it on exposes the API to the public internet with
# only application-level authentication in front of it.
resource "google_cloud_run_v2_service_iam_member" "backend_public" {
  count    = var.expose_backend_publicly ? 1 : 0
  name     = google_cloud_run_v2_service.backend.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}
