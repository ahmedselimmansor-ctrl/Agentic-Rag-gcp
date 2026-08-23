# Runbook

Operational procedures for Luna. Ordered by how likely you are to need them at
2am.

---

## Triage

Every response carries `X-Request-ID`, and every log line for that request
carries the same id. Start there.

```bash
gcloud logging read \
  'resource.labels.service_name="luna-backend" jsonPayload.request_id="<id>"' \
  --limit 100 --format json
```

| Probe    | Meaning                                                              |
| -------- | -------------------------------------------------------------------- |
| `/health`| Process is alive. Dependency-free on purpose — a database blip must not make Cloud Run restart a healthy container. |
| `/ready` | Database is reachable. 503 pulls the instance out of the load balancer without killing it. |

---

## "Answers stopped citing my documents"

Almost always an embedding-model mismatch. Dense search only compares vectors
produced by the *same* model, so rows embedded by a previous model — or by the
offline fallback — are excluded rather than silently returning nonsense.

```bash
make stats
```

```json
{
  "chunks_by_embedding_model": {
    "tongyi-embedding-vision-flash": 8412,
    "offline-hash-v1": 1203,     ← embedded while the key was missing/broken
    "legacy-unknown": 55         ← predates embedding provenance
  }
}
```

Anything that is not the currently configured model is invisible to retrieval.
Fix the provider first, then reindex:

```bash
curl -X POST "$API/api/documents/<id>/reindex" -H "authorization: Bearer $JWT"
```

To find the affected documents:

```sql
SELECT d.id, d.filename, c.embedding_model, count(*)
FROM chunks c JOIN documents d ON d.id = c.document_id
WHERE c.embedding_model <> 'tongyi-embedding-vision-flash'
GROUP BY 1, 2, 3 ORDER BY 4 DESC;
```

---

## "Everything is answering in offline mode"

```bash
curl -s "$API/api/config" | jq '{generation_enabled, embeddings_enabled}'
```

Both false means no keys are reaching the container.

```bash
gcloud run services describe luna-backend --region "$REGION" \
  --format='value(spec.template.spec.containers[0].env)'
gcloud secrets versions list openai-api-key
```

A secret can exist with **no versions** — Terraform creates the secret but only
adds a version when a value was supplied. Populate it:

```bash
printf 'sk-...' | gcloud secrets versions add openai-api-key --data-file=-
gcloud run services update luna-backend --region "$REGION"   # pick up :latest
```

---

## Embedding calls all fail

Check the region pairing first — it is the most common cause and the app now
refuses to start on a mismatch:

| Model                            | Region | Host                            |
| -------------------------------- | ------ | ------------------------------- |
| `tongyi-embedding-vision-flash`  | intl   | `dashscope-intl.aliyuncs.com`   |
| `tongyi-embedding-vision-plus`   | intl   | `dashscope-intl.aliyuncs.com`   |
| `multimodal-embedding-v1`        | cn     | `dashscope.aliyuncs.com`        |

If the container will not boot at all and the log says *"only served from"*,
that is this check firing. Set `DASHSCOPE_REGION` correctly.

For runtime failures with the right region, look for the retry warnings:

```bash
gcloud logging read \
  'jsonPayload.message="embedding call failed, retrying"' --limit 20
```

`STRICT_EMBEDDINGS=true` means ingestion now **fails loudly** instead of writing
fake vectors. Documents will show `status=failed` with the reason in `error` —
that is working as intended. Fix the provider and reindex.

---

## Streams cut off mid-answer

1. **Cloud Run timeout.** Must exceed the longest generation; Terraform sets
   900s (`request_timeout_seconds`). The default 300s is not enough.
2. **Buffering.** `proxy_buffering off` in `nginx.conf`, plus
   `X-Accel-Buffering: no` from the API. Both are required.
3. **Idle proxies.** The API sends a `: keepalive` comment frame every 15s. If
   streams die at a suspiciously round interval, something between the client
   and Cloud Run has a shorter idle timeout.
4. **CPU throttling.** `cpu_idle = false`. Without it Cloud Run throttles the
   instance between tokens and the stream stalls.

---

## Slow retrieval

```sql
SELECT calls, round(mean_exec_time::numeric, 1) AS avg_ms, left(query, 80)
FROM pg_stat_statements ORDER BY mean_exec_time DESC LIMIT 10;
```

Confirm the indexes are actually being used — a sequential scan on `chunks` here
means an index is missing or the planner is ignoring it:

```sql
EXPLAIN ANALYZE
SELECT c.id FROM chunks c JOIN documents d ON d.id = c.document_id
WHERE d.user_id = '<uuid>' AND c.embedding IS NOT NULL
ORDER BY c.embedding <=> '[...]'::vector LIMIT 20;
```

Dials, in order of what to try first:

| Setting              | Effect                                                       |
| -------------------- | ------------------------------------------------------------ |
| `HNSW_EF_SEARCH`     | Lower = faster, less recall. 100 default; 40 is the pgvector default |
| `RETRIEVAL_TOP_K`    | Fewer candidates into fusion and rerank                       |
| `RERANK_TOP_N`       | Fewer passages in the prompt — also cuts generation cost      |
| `db_tier`            | HNSW wants the index resident in RAM                          |

---

## Database connections exhausted

Each streaming chat holds a connection for its **entire** duration. Ceiling per
instance is `WEB_CONCURRENCY × (DB_POOL_SIZE + DB_MAX_OVERFLOW)`; multiply by
`max_instances` and compare against the Cloud SQL limit.

```sql
SELECT state, count(*) FROM pg_stat_activity
WHERE application_name LIKE 'Luna%' GROUP BY 1;
```

Reduce `MAX_CONCURRENT_STREAMS_PER_USER`, lower `max_instances`, or raise the
Cloud SQL tier. Raising `DB_POOL_SIZE` alone just moves the exhaustion to
Postgres.

---

## Runaway cost

```bash
curl -H "authorization: Bearer $JWT" "$API/api/traces/usage"
```

```sql
SELECT user_id, sum(tokens_in + tokens_out) AS tokens, count(*) AS turns
FROM traces WHERE created_at > now() - interval '24 hours'
GROUP BY 1 ORDER BY 2 DESC LIMIT 20;
```

Immediate levers:

- `DAILY_TOKEN_QUOTA` — enforced in Postgres, so it holds across all instances
- `MAX_OUTPUT_TOKENS` — caps the expensive half of each turn
- `max_instances` — hard ceiling on concurrent spend
- Disable a single abuser: `UPDATE users SET is_active = false WHERE id = '...'`
  (takes effect on their next request — no token needs to expire)

---

## Compromised account or leaked token

```sql
-- Invalidate every access and refresh token this user holds, immediately.
UPDATE users SET token_version = token_version + 1 WHERE email = 'user@example.com';

-- Or lock the account outright.
UPDATE users SET is_active = false WHERE email = 'user@example.com';
```

Both take effect on the next request; there is no token-expiry wait.

**Leaked signing key** — rotating `SECRET_KEY` invalidates every session
everywhere at once:

```bash
printf '%s' "$(openssl rand -hex 32)" | gcloud secrets versions add app-secret-key --data-file=-
gcloud run services update luna-backend --region "$REGION"
```

---

## Migrations

Never in the container command: with more than one replica they all race
`alembic upgrade head`, and a failure takes the service down instead of stopping
the release.

```bash
gcloud run jobs execute luna-migrate --region "$REGION" --wait
```

Locally, or to inspect first:

```bash
cloud-sql-proxy "$(terraform output -raw sql_connection_name)" &
cd backend
alembic current
alembic upgrade head --sql > /tmp/migration.sql   # review before applying
alembic upgrade head
```

**Rollback.** Take a backup first — a downgrade that drops a column loses its
data:

```bash
gcloud sql backups create --instance=luna-pg
cd backend && alembic downgrade -1
```

Index builds on a large `chunks` table lock writes. For a big table, build the
HNSW index outside the migration:

```sql
SET maintenance_work_mem = '2GB';
SET max_parallel_maintenance_workers = 4;
CREATE INDEX CONCURRENTLY ... USING hnsw (embedding vector_cosine_ops)
  WITH (m = 16, ef_construction = 200);
```

---

## Deploy and rollback

```bash
# what is live
gcloud run revisions list --service luna-backend --region "$REGION" --limit 5

# roll back
gcloud run services update-traffic luna-backend \
  --region "$REGION" --to-revisions=<previous-revision>=100
```

Pin `image_tag` to a commit SHA in production. `latest` cannot be rolled back,
because the tag has already moved.

If the rollback crosses a migration boundary, roll the schema back too — the old
image does not know about the new columns.

---

## Quality regression

CI gates on the eval harness. When it fails:

```bash
python -m harness.runner --compare-baseline   # see which metric moved
cat harness/traces/last_eval.json             # per-question detail
```

Read the per-category breakdown. A drop confined to `adversarial` or
`unanswerable` usually means the reranker or the grading threshold moved; a drop
across `direct` means retrieval itself broke.

If the change is a genuine improvement, re-record and review the diff:

```bash
make baseline && git diff harness/baselines/offline.json
```

Do not update the baseline to make a red build green. That is the one action
that turns this gate back into decoration.
