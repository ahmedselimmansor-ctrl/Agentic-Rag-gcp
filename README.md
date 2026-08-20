# Luna — Agentic RAG on GCP

React + FastAPI + LangGraph + PostgreSQL/pgvector.

Luna is a chat UI over an agentic RAG pipeline: parse → chunk → embed → retrieve (dense + keyword + RRF) → rerank → augment with memory and optional web search → stream tokens from GPT-5.6.

| Layer | Choice |
| --- | --- |
| Frontend | React (Vite), SSE token stream, toast notifications |
| Backend | FastAPI, SQLAlchemy 2, Alembic |
| Agent | LangGraph: memory → retrieve → web → augment → generate |
| Generate | GPT-5.6 Luna (OpenAI), streamed + `web_search` tool |
| Embed | `tongyi-embedding-vision-flash` (768-d, Alibaba Cloud Model Studio) |
| Rerank | `qwen3-rerank` |
| Retrieve | cosine similarity + Postgres FTS + reciprocal rank fusion |
| Memory | short-term window + long-term embedded facts + rolling summary |
| Store | Cloud SQL Postgres 16 + pgvector / local Docker |

Without API keys the app still runs (hash embeddings + grounded offline reply).

---

## System design architecture

```mermaid
flowchart LR
  subgraph Client
    UI[React UI<br/>sidebar + prompt + toasts]
  end

  subgraph Edge["GCP / local"]
    FE[Cloud Run / Vite / nginx]
    API[Cloud Run FastAPI]
  end

  subgraph Agent["LangGraph"]
    M[memory]
    R[retrieve]
    W[web]
    A[augment]
    G[generate + stream]
  end

  subgraph Data
    PG[(Cloud SQL<br/>Postgres 16 + pgvector)]
    GCS[Cloud Storage / uploads]
  end

  subgraph Models
    OA[OpenAI GPT-5.6]
    DS[DashScope<br/>embed + rerank]
    WEB[Tavily / DuckDuckGo]
  end

  UI --> FE --> API
  API --> M --> R --> W --> A --> G
  R --> PG
  M --> PG
  G --> OA
  R --> DS
  W --> WEB
  API --> GCS
  G -.->|SSE tokens| UI
```

### Request path

```mermaid
sequenceDiagram
  participant U as User
  participant FE as React
  participant API as FastAPI
  participant LG as LangGraph
  participant V as pgvector
  participant LLM as GPT-5.6

  U->>FE: message / file / web toggle
  FE->>API: POST /api/documents (optional)
  API->>V: parse → chunk → embed
  FE->>API: POST /api/chat/stream SSE
  API->>LG: memory → retrieve → web → augment
  LG->>V: dense + keyword + RRF + rerank
  LG->>LLM: stream tokens + tool calls
  LLM-->>FE: token-by-token
  API->>V: save message, sources, traces, LTM
```

### Ingestion vs query

```mermaid
flowchart TB
  subgraph Ingest
    F[File / image] --> P[Parse]
    P --> C[Chunk]
    C --> E1[Embed<br/>tongyi-embedding-vision-flash]
    E1 --> IDX[(chunks.embedding<br/>HNSW cosine)]
  end

  subgraph Query
    Q[User query] --> E2[Embed query]
    E2 --> D[Dense similarity]
    Q --> K[Keyword FTS]
    D --> RRF[RRF fuse]
    K --> RRF
    RRF --> RR[qwen3-rerank]
    RR --> CTX[Query + passages + memory + web]
    CTX --> GEN[GPT-5.6 stream]
  end

  IDX --> D
  IDX --> K
```

### LangGraph agent

```mermaid
stateDiagram-v2
  [*] --> memory
  memory --> retrieve
  retrieve --> web
  web --> augment
  augment --> generate
  generate --> [*]
```

| Node | What it does |
| --- | --- |
| `memory` | Load short-term turns, long-term facts, optional summary |
| `retrieve` | Dense + sparse search, RRF, rerank → similar passages |
| `web` | Optional Tavily / DuckDuckGo; model can also tool-call `web_search` |
| `augment` | Build system prompt + retrieved context |
| `generate` | Stream GPT-5.6; persist answer, sources, traces, new facts |

---

## Database design architecture

PostgreSQL 16 + `pgvector`. Relational data and vectors live in the same database.

```mermaid
erDiagram
  conversations ||--o{ messages : has
  conversations ||--o{ documents : has
  conversations ||--o{ memories : has
  documents ||--o{ chunks : has

  conversations {
    string id PK
    string title
    text summary
    timestamptz created_at
    timestamptz updated_at
  }

  messages {
    string id PK
    string conversation_id FK
    string role
    text content
    jsonb sources
    timestamptz created_at
  }

  documents {
    string id PK
    string conversation_id FK
    string filename
    string mime_type
    string storage_path
    string status
    timestamptz created_at
  }

  chunks {
    string id PK
    string document_id FK
    text content
    int chunk_index
    int token_count
    jsonb metadata
    vector embedding
  }

  memories {
    string id PK
    string conversation_id FK
    string kind
    text content
    float importance
    vector embedding
    timestamptz created_at
  }

  traces {
    string id PK
    string conversation_id
    text query
    jsonb retrieved
    jsonb reranked
    text augmented_prompt
    text answer
    int latency_ms
    int tokens_in
    int tokens_out
    float score
    timestamptz created_at
  }
```

### Tables

| Table | Role |
| --- | --- |
| `conversations` | Chat sessions; `summary` is the compressed context window |
| `messages` | User / assistant turns; `sources` JSON holds passages + web hits |
| `documents` | Uploaded files/images; `status` = processing / ready / failed |
| `chunks` | Parsed pieces + `vector(768)` for similarity search |
| `memories` | Long-term facts + `vector(768)` |
| `traces` | Harness / debug log of retrieve → augment → generate |

### Indexes and keys

- `chunks.embedding` — HNSW, `vector_cosine_ops`
- `memories.embedding` — cosine similarity on load
- FKs: messages/documents/memories → conversations (`CASCADE` / `SET NULL`)
- chunks → documents `ON DELETE CASCADE`

### Retrieval on this schema

```text
dense:   ORDER BY chunks.embedding <=> query_vec  LIMIT k
sparse:  to_tsvector(content) @@ plainto_tsquery(query)
fuse:    reciprocal rank fusion
rerank:  qwen3-rerank over fused list
scope:   this conversation’s docs OR global (conversation_id IS NULL)
```

---

## Local

```bash
cp .env.example .env
docker compose up postgres -d
cd backend && python -m alembic upgrade head
uvicorn app.main:app --reload --port 8000
cd ../frontend && npm install && npm run dev
```

UI: http://localhost:5173  
API: http://localhost:8000/docs  

Full stack: `docker compose up --build` → http://localhost:8080

Set `OPENAI_API_KEY` and `DASHSCOPE_API_KEY` in `.env` for GPT-5.6 + Tongyi + Qwen.

---

## Harness

```bash
PYTHONPATH=. python -m harness.runner
PYTHONPATH=. python -m harness.runner --live http://localhost:8000
```

Metrics: recall@k, precision@k, MRR, nDCG, hit rate, faithfulness, answer overlap, latency p50/p95. Output: `harness/traces/last_eval.json`.

---

## GCP

Cloud Run (frontend + backend) + Cloud SQL (Postgres 16 + pgvector) + Cloud Storage + Secret Manager + Artifact Registry.

```bash
export GCP_PROJECT=your-project
bash infra/scripts/deploy.sh
cd infra/terraform && cp terraform.tfvars.example terraform.tfvars && terraform apply
```
