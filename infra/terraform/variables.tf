variable "project" {
  type        = string
  description = "GCP project id"
}

variable "region" {
  type        = string
  default     = "us-central1"
  description = "Region for Cloud Run, Cloud SQL and Artifact Registry"
}

variable "environment" {
  type        = string
  default     = "staging"
  description = <<-EOT
    Drives the safety posture. "production" turns on regional HA, deletion
    protection, 30-day backups and a warm minimum instance.
  EOT

  validation {
    condition     = contains(["staging", "production"], var.environment)
    error_message = "environment must be either staging or production."
  }
}

variable "image_tag" {
  type        = string
  default     = "latest"
  description = <<-EOT
    Container tag to deploy. Pin to a commit SHA in production: "latest" makes
    a rollback impossible because the tag has already moved.
  EOT
}

variable "frontend_origin" {
  type        = string
  description = <<-EOT
    Comma-separated allowed browser origins, e.g. https://luna.example.com.
    Must be https in production; the application refuses to start otherwise.
  EOT

  validation {
    condition     = !strcontains(var.frontend_origin, "*")
    error_message = "frontend_origin must list explicit origins, not a wildcard."
  }
}

# ── database ─────────────────────────────────────────────────────────────────

variable "db_tier" {
  type        = string
  default     = "db-custom-2-8192"
  description = "Cloud SQL machine type. HNSW wants the index resident in RAM."
}

variable "db_disk_size" {
  type        = number
  default     = 20
  description = "Cloud SQL disk in GB (autoresize is enabled)"
}

# ── Cloud Run sizing ─────────────────────────────────────────────────────────

variable "backend_cpu" {
  type    = string
  default = "2"
}

variable "backend_memory" {
  type        = string
  default     = "2Gi"
  description = "Needs headroom for numpy plus concurrent SSE streams."
}

variable "max_instances" {
  type        = number
  default     = 10
  description = "Upper bound on scale-out; also caps worst-case model spend."
}

variable "web_concurrency" {
  type        = number
  default     = 2
  description = <<-EOT
    Uvicorn workers per instance. Each streaming chat occupies a worker thread
    and a database connection for its whole duration, so raise this together
    with DB_POOL_SIZE and the Cloud SQL connection limit.
  EOT
}

variable "request_timeout_seconds" {
  type        = number
  default     = 900
  description = "Cloud Run request timeout. Long generations exceed the 300s default."
}

# ── application ──────────────────────────────────────────────────────────────

variable "openai_model" {
  type        = string
  default     = "gpt-5.6-luna"
  description = <<-EOT
    Generation model. "gpt-5.6" is the alias for Sol (frontier tier); Luna is
    the fast, high-volume tier this workload is sized for.
  EOT
}

variable "dashscope_region" {
  type        = string
  default     = "intl"
  description = <<-EOT
    "intl" (Singapore) or "cn" (Beijing). tongyi-embedding-vision-* models are
    served only from Singapore; the wrong region fails every embedding call.
  EOT

  validation {
    condition     = contains(["intl", "cn"], var.dashscope_region)
    error_message = "dashscope_region must be intl or cn."
  }
}

variable "allow_registration" {
  type        = bool
  default     = false
  description = "Open sign-up. Off by default; the first account is the admin."
}

variable "expose_backend_publicly" {
  type        = bool
  default     = false
  description = <<-EOT
    Grant allUsers invoker on the backend. Off by default so the API is only
    reachable through the frontend. Enable only to run the harness or curl
    against the deployed API directly.
  EOT
}

# ── secrets ──────────────────────────────────────────────────────────────────
# Leave empty and populate the Secret Manager entries out of band to keep keys
# out of tfvars and out of Terraform state.

variable "openai_api_key" {
  type      = string
  sensitive = true
  default   = ""
}

variable "dashscope_api_key" {
  type      = string
  sensitive = true
  default   = ""
}

variable "tavily_api_key" {
  type      = string
  sensitive = true
  default   = ""
}
