# LuminaMed AI - System Architecture

**Version**: 0.1.0
**Last Updated**: December 2026
**Author**: Christopher Crilly Pienaah

> **Status: research preview.** This document describes what is built. Where
> something is designed but not implemented, it says so. Nothing here should be
> read as a validated capability — the system has not been clinically evaluated
> and is not a regulated medical device.

---

## 🎯 Executive Summary

LuminaMed AI generates draft radiology reports by running a vision-language
model through a four-stage agent graph, then puts the draft in front of a
radiologist who edits and signs it. The signed report, the model's original
draft, and every edit in between are kept as a record.

The design bet is that the valuable artefact is not the generated text but the
**gap between what the model wrote and what a human signed**. That gap is
measurable, auditable, and is what the report store exists to capture.

A separate path renders the same report as a plain-language explanation for the
patient who received the scan.

---

## 🏗️ System Components

### 1. API Gateway (FastAPI)

**Responsibilities:**
- Request routing and validation
- API-client authentication (`X-API-Key`)
- Per-IP rate limiting
- Metrics collection (Prometheus)
- Structured logging (JSON)

**Endpoints:**

| Endpoint | Purpose |
|---|---|
| `POST /v1/report` | Generate a report from an image |
| `POST /v1/explain` | Translate a report to plain language |
| `POST /v1/analyze-dicom` | Decode and analyse a DICOM study |
| `GET /v1/reports` | Worklist, newest first |
| `GET /v1/reports/{id}` | One report, including the model's draft |
| `PATCH /v1/reports/{id}` | Apply an attributed edit (409 once signed) |
| `POST /v1/reports/{id}/finalise` | Sign off against a named radiologist |
| `GET /v1/reports/{id}/audit` | Full history of one report |
| `GET /health`, `GET /metrics` | Liveness and Prometheus scrape |

Everything except `/health` and `/metrics` requires an API key. Authentication
**fails closed**: with `REQUIRE_AUTH=true` and no keys configured, protected
endpoints return 503 rather than falling open.

**Technology Stack:** FastAPI 0.115, Uvicorn, Pydantic 2.10, Python 3.11

---

### 2. Multi-Agent Orchestration (LangGraph)

**Architecture Pattern**: linear `StateGraph` with a shared state dictionary.

**Agent Flow:**
```
┌─────────────┐
│   START     │
└──────┬──────┘
       │
┌──────▼──────────┐
│ Findings Agent  │ ← Retrieval, scoped to the study's modality
│ - Extract obs.  │ ← Analyses image (multimodal)
│ - Location      │ ← Returns structured JSON
└──────┬──────────┘
       │
┌──────▼──────────┐
│Impression Agent │ ← Synthesises findings
│ - Summarise     │ ← Addresses the clinical question
└──────┬──────────┘
       │
┌──────▼──────────┐
│ Coding Agent    │ ← STUB: returns empty lists
└──────┬──────────┘
       │
┌──────▼──────────┐
│Verification Agent│← Re-reads the draft against the image
│ - Unsupported   │ ← Flags claims it cannot support
│   claims        │
└──────┬──────────┘
       │
┌──────▼──────┐
│     END      │
└──────────────┘
```

**On the Coding Agent.** It is deliberately inert. It previously returned
`R91.8` / `71046` for every study regardless of modality or findings, which
meant fabricated billing codes on MRI and ultrasound exams. Emitting nothing is
the correct behaviour until a real coder exists and has been validated.

**Failure behaviour.** The agents' value is in being distrusted, so failures
resolve towards *less* confidence, never more:

| Failure | Result |
|---|---|
| Findings output unparseable | `severity: "unknown"`, confidence `0.0`, `supported_by_image: false` — **never** `"normal"` |
| Verification disabled, unparseable or errored | `is_verified: false` |
| Retrieval unavailable | Generation proceeds ungrounded; the skip is logged at warning level |
| Provider timeout or rate limit | Bounded retries, then an error — not an unbounded backoff that presents as a hang |

The findings path is the one that matters most. An unparseable response once
defaulted to `"normal"`, and the DICOM overlay coloured by
`severity != 'normal'`, so a parse failure rendered a clean, green, confident
study.

---

### 3. Report Store

**Technology**: SQLAlchemy 2.0. SQLite locally, PostgreSQL in deployment
(`postgres://` URLs from Railway and Heroku are rewritten before SQLAlchemy
sees them).

Two invariants shape the schema:

1. **The model's draft is never overwritten.** It is snapshotted to
   `Report.ai_draft` at creation. What the system proposed can always be
   compared against what a human signed.
2. **Every change is an event with an actor.** Generation, each edit, and the
   attestation are rows in `report_events` with a timestamp and a name.

**Lifecycle:**
```
generated (preliminary)
     ↓  PATCH, attributed to an editor
   edited  ──────────────┐
     ↓  POST /finalise   │ repeatable
  finalised (read-only) ←┘
     ↓
  further edits rejected with 409
```

Finalising requires a named attesting radiologist; a blank name is refused.
The finalise event records whether the signed content differed from the
model's draft.

**Schema management is `create_all()` on startup.** This is adequate while
there is no stored data and **must move to Alembic before there is**:
`create_all` adds missing tables but will not alter an existing one, so a
column change fails silently.

---

### 4. Retrieval (RAG)

**Vector Database**: Qdrant
**Embeddings**: `all-MiniLM-L6-v2` via fastembed (ONNX Runtime), 384
dimensions, cosine distance

**Knowledge base: 10 passages, all chest radiography.** They are hardcoded in
`services/rag/load_knowledge.py` — normal findings, pneumonia, pneumothorax,
cardiomegaly, pleural effusion, pulmonary oedema, atelectasis, rib fracture,
lung nodule, COPD. There is no ontology import, no guideline corpus and no
literature ingestion.

**Pipeline:**
```
Passage (stored whole; no chunking)
      ↓
Embedding (fastembed / ONNX all-MiniLM-L6-v2)
      ↓
Qdrant (384 dims, COSINE)
      ↓
Query: clinical indication, filtered to the study's modality
      ↓
score_threshold = 0.35, top K = 3
      ↓
Context injected into the findings prompt, with source attribution
```

**Why the modality filter and the score floor matter.** Every passage is
`modality: xray`. An unfiltered nearest-neighbour lookup always returns
*something*, so a brain MR would retrieve chest-radiograph passages and receive
them labelled `Medical Reference:` under an instruction to cite them. That is
worse than no grounding at all.

The 0.35 floor is measured, not chosen. Against the loaded passages:

| Indication | Best score |
|---|---|
| cough and fever, rule out pneumonia | 0.40 |
| pleuritic chest pain, query pneumothorax | 0.66 |
| heart failure, assess pulmonary oedema | 0.40 |
| headache, rule out intracranial haemorrhage | 0.26 |
| right flank pain, query renal calculus | 0.24 |
| knee pain, query meniscal tear | 0.28 |
| *(the empty `"No clinical context provided"` default)* | 0.23 |

0.35 sits in the gap. The separation is asserted in `tests/unit/test_rag.py`
against the real model, so it breaks loudly if the knowledge base or the
embedding model change.

**Not implemented**: chunking, re-ranking, query expansion, hybrid search.
A non-chest study retrieves nothing — by design, now, rather than by accident.

---

### 5. DICOM Processing

**Capabilities:**
- Parsing via pydicom, compatible with both 2.x and 3.x pixel APIs
- Modality LUT (`RescaleSlope` / `RescaleIntercept` → Hounsfield units)
- VOI windowing: the DICOM PS3.3 C.11.2.1.2.1 LINEAR transform, with presets
  for lung, mediastinum, bone, brain, abdomen, liver, soft tissue and angio
- MONOCHROME1 inversion; multi-frame series; colour (`SamplesPerPixel > 1`)
- Percentile stretch fallback when no window is recorded
- PHI stripping: patient name, ID and study dates removed from headers before
  they leave the process (`STRIP_PHI`, on by default)

**Why windowing is not cosmetic.** Without a modality LUT and a window, CT is
rendered by min/max across the full stored range. Measured on a synthetic
phantom, 40 HU against 60 HU — the difference between normal and abnormal soft
tissue — separated by **1.3 grey levels**. With a soft-tissue window applied,
**13.0**. The model was being shown an image in which the finding was not
visible.

Quantisation rounds rather than truncates; truncation lost the top of the range
on MONOCHROME1 inversion.

**Known limits**: only the middle frame of a multi-slice series is analysed.
There is no 3D or volumetric reasoning.

**Orthanc**: a service exists in `docker-compose.yml` for local development.
There is **no DICOMweb client code** — no WADO-RS, QIDO-RS or STOW-RS
integration. Studies are uploaded by file.

---

### 6. User Interfaces

#### Radiologist Portal (Streamlit)

- Upload, with server-side DICOM rendering
- Report shown in ACR dictation order: clinical indication → technique →
  comparison → findings → impression
- Worklist, read from and written to the API — **not** browser session state.
  A report generated on one machine is readable on another, and an attestation
  survives a page reload
- Editing through a row editor covering every finding; edits and sign-off are
  both disabled until a radiologist name is entered, because an unattributed
  write has nothing to record
- "Model's original draft" panel on any report edited before signing
- Audit trail per report
- Quality tab: verification outcomes, severity distribution in clinical order,
  and **edited-before-signing**, which is the oversight figure that matters

#### Patient Portal (Next.js 15)

- Report input, reading-level selection, plain-language explanation
- Medical glossary built from the API response
- Requests proxied through a server-side route so the API key is never exposed
  to the browser
- Renders **only** fields the API actually returns. An earlier version read
  `plain_explanation` and `next_steps`, which the API has never returned, so
  hardcoded reassurance fired on every request regardless of findings

#### AI Overlay Viewer (HTML5)

Canvas rendering of a study with per-finding highlighting.

**Bounding boxes are disabled.** They were previously generated as a fixed
diagonal staircase unrelated to image content. Localisation needs a real
detection model before anything is drawn on a medical image.

---

## 🔄 Data Flow

### Report Generation
```
1. Upload (PNG/JPEG/DICOM)
        ↓
2. Content type, modality and window validated — before the body is read
        ↓
3. DICOM decoded: modality LUT → window → inversion → 8-bit PNG
        ↓
4. Downscaled to 1536px, then base64 encoded
        ↓
5. LangGraph agent sequence:
   a. Retrieval, scoped to modality
   b. Gemini analyses image + context → structured JSON findings
   c. Impression synthesised
   d. Coding skipped (stub)
   e. Verification re-reads the draft against the image
        ↓
6. Report assembled (Pydantic) and written to the report store,
   with the draft snapshotted
        ↓
7. Returned to the caller and visible in the worklist
```

Downscaling matters because a request makes two image-carrying calls. A phone
screenshot at 1080×2400 reduces to 691×1536 — 41% of the pixels — with no loss
of diagnostic content.

### Explanation
```
Report text + reading level → Gemini → plain-language explanation
                                     → glossary
                                     → 1-2 sentence summary
```

Reading level accepts both `basic`/`intermediate`/`advanced` and
`grade6`/`grade8`/`grade12`. The web client sent the first vocabulary while the
API only understood the second, so the selector silently did nothing.

---

## 🔒 Security Architecture

### Implemented

| Control | Detail |
|---|---|
| API-client authentication | `X-API-Key`, constant-time comparison, fails closed with 503 when enabled but unconfigured |
| Rate limiting | Per-IP fixed window (default 20 / 60s) with `Retry-After` |
| CORS | Restricted to configured origins, credentials off |
| Upload limits | Chunked reads aborted at the ceiling; empty bodies rejected |
| Error disclosure | Generic details; exception text can carry paths, prompts and provider errors |
| DICOM PHI | Patient name, ID and study dates stripped from headers |
| Audit trail | Generation, edits and attestation recorded with actor and timestamp |
| Secret handling | The patient portal's API key is server-side only, never `NEXT_PUBLIC_` |

### Not implemented

These are listed so they are not assumed:

- **No user authentication.** Only API clients are authenticated. The
  radiologist name on an attestation is a text field with no identity behind
  it. There is no JWT, no RBAC and no session management.
- **No encryption at rest** beyond whatever the database provides.
- **Rate limiting is in-process**, not Redis-backed. It is correct for a single
  instance and must move before running more than one replica.
- **No regulatory compliance.** Not HIPAA-, PIPEDA- or PHIPA-assessed. For
  Canadian patients the applicable regime is PIPEDA plus provincial health
  privacy law; in Ghana, the Data Protection Act 2012 (Act 843).
- **No data residency control.** Images are sent to Google. A Canadian
  deployment would need Vertex AI in `northamerica-northeast1` / `-2`.
- **Reports contain clinical text.** The store persists findings, impressions
  and the free-text clinical indication. DICOM header stripping does not
  change this.

---

## 📊 Monitoring & Observability

### Metrics (Prometheus)

Three series are exported. That is the complete list:
```python
luminamed_requests_total{endpoint, method}
luminamed_request_latency_seconds{endpoint}
luminamed_errors_total{endpoint, error_type}
```

Per-agent timing, verification-score and vector-search metrics are **not**
instrumented.

### Logging (Structlog, JSON to stdout)
```json
{
  "timestamp": "2026-12-14T08:22:07.086998Z",
  "level": "info",
  "event": "Report generated successfully",
  "study_id": "study_1765000000001",
  "processing_time_ms": 17234,
  "verification_passed": true
}
```

Filenames are deliberately not logged — they routinely carry patient
identifiers.

---

## 🚀 Scalability

**No load testing has been done.** The figures a previous version of this
document gave for concurrency, p95 vector-search latency and throughput were
not measured. They are removed rather than restated.

What is known from the structure:

- Report generation makes **three sequential model calls**, two carrying the
  image. Latency is dominated by the provider, in the region of 15-25 seconds.
- The rate limiter holds state in process, so horizontal scaling needs Redis
  first.
- SQLite is the default store. On an ephemeral container filesystem the
  worklist is wiped on every redeploy; PostgreSQL is required for any
  deployment that must retain reports.
- Redis appears in configuration but **no caching or queue is implemented**.

### Paths if scale becomes real
- Redis-backed rate limiting and result caching
- Async or parallel agent execution where the graph allows
- Read replicas for the worklist
- Batched embedding at knowledge-load time

---

## 🔧 Configuration

See `.env.example` for the full list.

```bash
# Model
GOOGLE_API_KEY=...
MODEL_NAME=gemini-2.0-flash-exp   # a preview build: low quota, retired without notice
LLM_REQUEST_TIMEOUT_SECONDS=90
LLM_MAX_RETRIES=2

# Auth (required — endpoints return 503 without it)
API_KEYS=...
REQUIRE_AUTH=true

# Report store
DATABASE_URL=sqlite:///./luminamed.db

# Retrieval (optional; degrades gracefully)
QDRANT_URL=http://localhost:6333
QDRANT_API_KEY=
FASTEMBED_CACHE_DIR=              # mount this, or ~90MB re-downloads on cold start

# Privacy
STRIP_PHI=true
```

`MODEL_NAME` defaults to a preview build. Preview models carry low free-tier
quotas and are retired without notice; a quota rejection is retried with
backoff inside the client, which is a common cause of apparent hangs. Prefer a
GA model id in deployment.

---

## ⚠️ Known Limitations

1. **Not clinically validated.** No reader study, no labelled test set, no
   comparison against radiologist ground truth.
2. **Confidence figures are the model's self-estimates**, not accuracy against
   a reference standard.
3. **The knowledge base is 10 chest-radiograph passages.** Other modalities
   retrieve nothing.
4. **Billing codes are not generated.**
5. **No lesion localisation.** No bounding boxes, no segmentation.
6. **Single-frame analysis** of multi-slice studies.
7. **Schema migrations are not set up** — see the Report Store section.
8. **No prior-study comparison.** Every report is read in isolation, which is
   not how radiology is practised.

---

## 🛣️ Future Enhancements

### Short-term
- [ ] Alembic migrations (**blocking for any real data**)
- [ ] PostgreSQL in deployment (**blocking for retention**)
- [ ] GA model id in place of the preview build
- [ ] Knowledge base beyond chest radiography
- [ ] FHIR `DiagnosticReport` output (not started)

### Medium-term
- [ ] Real user authentication and role-based access
- [ ] Redis-backed rate limiting and caching
- [ ] Data residency via regional Vertex AI inference
- [ ] Prior-study retrieval and comparison
- [ ] Voice dictation
- [ ] Multi-language patient explanations

### Long-term
- [ ] Clinical validation against a labelled dataset
- [ ] Lesion localisation with a real detection model
- [ ] EHR integration (Epic, Cerner)
- [ ] Regulatory pathway assessment — Health Canada SaMD, FDA 510(k)

---

## 📚 References

1. LangGraph: https://langchain-ai.github.io/langgraph/
2. Qdrant: https://qdrant.tech/documentation/
3. fastembed: https://qdrant.github.io/fastembed/
4. DICOM PS3.3 C.11.2 (VOI LUT): https://dicom.nema.org/medical/dicom/current/output/chtml/part03/sect_C.11.2.html
5. Health Canada, Software as a Medical Device: https://www.canada.ca/en/health-canada/services/drugs-health-products/medical-devices/application-information/guidance-documents/software-medical-device-guidance-document.html
6. FDA AI/ML guidance: https://www.fda.gov/medical-devices/software-medical-device-samd/

---

**Last Updated**: December 14, 2026
