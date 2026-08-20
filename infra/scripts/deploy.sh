#!/usr/bin/env bash
set -euo pipefail
PROJECT="${GCP_PROJECT:?set GCP_PROJECT}"
REGION="${GCP_REGION:-us-central1}"
gcloud config set project "$PROJECT"
gcloud services enable run.googleapis.com sqladmin.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com secretmanager.googleapis.com
gcloud artifacts repositories create luna --repository-format=docker --location="$REGION" --quiet || true
SQL="${PROJECT}:${REGION}:luna-pg"
gcloud builds submit --config infra/cloudbuild.yaml --substitutions=_REGION="$REGION",_SQL_INSTANCE="$SQL"
