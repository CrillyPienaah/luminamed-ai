# 🏥 LuminaMed-AI v2.0

> **Multi-agent radiology report generation with verifiable AI**

[![Research Preview](https://img.shields.io/badge/Status-Research%20Preview-orange)](https://luminamed-ai-production.up.railway.app)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115.5-009688)](https://fastapi.tiangolo.com/)
[![Next.js](https://img.shields.io/badge/Next.js-15.0.3-black)](https://nextjs.org/)
[![Streamlit](https://img.shields.io/badge/Streamlit-1.29.0-FF4B4B)](https://streamlit.io/)
[![Python](https://img.shields.io/badge/Python-3.11-3776AB)](https://www.python.org/)

## 🌟 Overview

LuminaMed-AI generates draft radiology reports using multi-agent orchestration over a Gemini vision-language model, and renders them two ways: a structured report for a radiologist to edit and sign, and a plain-language explanation for the patient who received the scan.

Every report is **preliminary and unvalidated** until a qualified radiologist signs it. The platform is deployed and usable end to end, but it has not been clinically validated, is not a regulated medical device, and is not in clinical use. "Research preview" is meant literally.

**🔗 Live Deployment:**
- 🏥 **[Radiologist Portal](https://radiologist-portal-production.up.railway.app)** - Professional report generation
- 👥 **[Patient Portal](https://patient-portal-production-1b11.up.railway.app)** - Plain language explanations
- 🔌 **[API Documentation](https://luminamed-ai-production.up.railway.app/docs)** - Interactive Swagger UI

---

## ✨ Key Features

### 🤖 Multi-Agent AI System
- **Findings Agent**: Analyzes medical images using vision-language models
- **Impression Agent**: Synthesizes clinical impressions from findings  
- **Coding Agent**: ICD-10 / CPT billing codes — **stubbed, returns nothing.** It previously emitted `R91.8`/`71046` for every study regardless of modality or findings, which meant fabricated billing codes on MRI and ultrasound exams. Returning nothing is the honest behaviour until a real coder exists
- **Verification Agent**: Re-reads the draft against the image and flags statements it cannot support

Each agent's confidence is the model's own estimate. It is not accuracy measured against a reference standard, and it should not be read as one.

### 🎯 Dual-Persona Output
- **Technical Reports**: Professional radiology reports with medical terminology
- **Patient Explanations**: Plain language summaries at multiple reading levels

### 🔒 Platform Features
- **Human-in-the-Loop Sign-off**: Reports are preliminary until a named radiologist signs them, and become read-only once signed
- **Audit Trail**: Generation, every edit, and the attestation are recorded with an actor and a timestamp
- **Draft Provenance**: The model's original output is kept alongside the signed report, so the two can be compared
- **Retrieval Grounding**: Qdrant + ONNX embeddings, scoped to the study's modality and degrading gracefully when unavailable
- **Monitoring**: Prometheus metrics + structured logging

---

## 🏗️ System Architecture
```
┌─────────────────────────────────────────────────────┐
│              LuminaMed-AI Platform                   │
├─────────────────────────────────────────────────────┤
│                                                      │
│  ┌────────────┐  ┌────────────┐  ┌────────────┐   │
│  │Radiologist │  │  Patient   │  │  Backend   │   │
│  │  Portal    │─▶│  Portal    │◀─│    API     │   │
│  │(Streamlit) │  │ (Next.js)  │  │ (FastAPI)  │   │
│  └────────────┘  └────────────┘  └─────┬──────┘   │
│                                         │           │
│                                  ┌──────▼──────┐   │
│                                  │Multi-Agent  │   │
│                                  │Orchestrator │   │
│                                  │(LangGraph)  │   │
│                                  └──────┬──────┘   │
│                                         │           │
│                                  ┌──────▼──────┐   │
│                                  │Google Gemini│   │
│                                  │ 2.0 Flash   │   │
│                                  └─────────────┘   │
└─────────────────────────────────────────────────────┘
```

---

## 🛠️ Technology Stack

**Backend:**
- FastAPI 0.115 - High-performance async API framework
- LangGraph 0.2 - Multi-agent orchestration  
- Google Gemini (`gemini-2.0-flash-exp`) - Vision-language model
- SQLAlchemy 2.0 - Report store (SQLite locally, PostgreSQL in deployment)
- Qdrant - Vector database for RAG
- Redis - Caching layer

**Frontend:**
- Radiologist Portal: Streamlit 1.29
- Patient Portal: Next.js 15 + TypeScript + Tailwind CSS

**Infrastructure:**
- Deployment: Railway (3 microservices)
- Monitoring: Prometheus + Structlog

---

## 🚀 Quick Start

### Prerequisites
- Python 3.11
- Node.js 22+
- Google API Key ([Get one here](https://aistudio.google.com/app/apikey))

### Local Development
```bash
# Clone repository
git clone https://github.com/CrillyPienaah/luminamed-ai.git
cd luminamed-ai

# Configure. The API refuses unauthenticated requests, so API_KEYS must be set
# or every protected endpoint returns 503. See .env.example for the full list.
cp .env.example .env
python -c "import secrets; print('API_KEYS=' + secrets.token_urlsafe(32))"
# then set GOOGLE_API_KEY and paste the generated API_KEYS into .env

# Backend API
cd apps/api
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r ../../requirements.txt
uvicorn app.main:app --reload

# Radiologist Portal
cd apps/radiologist
pip install -r requirements.txt
streamlit run app.py

# Patient Portal
cd apps/consumer
npm install
npm run dev
```

---

## 📊 Capabilities

| | |
|--------|-------|
| Report generation | 3 model calls, 2 carrying the image; typically 15-25 seconds |
| Supported modalities | X-Ray, CT, MRI, Ultrasound, Mammography |
| DICOM | Modality LUT, windowing presets, multi-frame, MONOCHROME1 |
| Reading levels | Basic, Intermediate, Advanced |
| Test suite | 146 tests |

**No accuracy figures are published here, deliberately.** Earlier versions of this
README quoted a 92% verification confidence and an 8% hallucination rate. Those
were not measurements — they were constants returned by a code path that made a
model call and discarded the response. The bug is fixed; the numbers are gone
rather than replaced, because measuring diagnostic accuracy needs a labelled
dataset and a reference standard, and this project has neither yet.

---

## 🔬 Validation Status

**Not clinically validated.** No reader study, no labelled test set, no
comparison against radiologist ground truth.

What *has* been exercised: the DICOM rendering path against synthetic phantoms
with known Hounsfield values, the agent graph's behaviour on malformed model
output, the report store's sign-off and audit rules, and the full
generate → edit → finalise loop end to end. That is software testing, not
clinical evidence, and the distinction matters here more than most places.

---

## 📁 Project Structure
```
luminamed-ai/
├── apps/
│   ├── api/              # FastAPI backend
│   ├── radiologist/      # Streamlit radiologist interface
│   ├── consumer/         # Next.js patient portal
│   └── viewer/           # Medical image viewers
├── services/
│   ├── inference/        # LangGraph orchestration
│   ├── storage/          # Report store, audit trail, sign-off rules
│   ├── dicom/            # DICOM decode, windowing, PHI stripping
│   └── rag/              # Vector knowledge store
├── packages/
│   └── types.py          # Shared Pydantic models
├── tests/unit/           # 146 tests
└── docs/
    └── ARCHITECTURE.md   # Technical deep-dive
```

---

## 📚 Technical Documentation

- **[Architectural Blueprint](docs/ARCHITECTURE.md)** - technical deep-dive covering:
  - Multi-agent orchestration strategy
  - Google Gemini integration patterns
  - Deployment architecture
  - Implementation roadmap

- **[API Reference](https://luminamed-ai-production.up.railway.app/docs)** - Interactive OpenAPI documentation

---

## 🔐 Security & Privacy

**Implemented:**
- ✅ **API authentication** — `X-API-Key` on every endpoint that reaches the model provider, failing closed when auth is enabled and no keys are configured
- ✅ **Rate limiting** — per-IP fixed window with `Retry-After` (in-process; move to Redis before running more than one replica)
- ✅ **CORS** restricted to configured origins, credentials off
- ✅ **Upload limits** — chunked reads aborted at the configured ceiling
- ✅ **DICOM PHI stripping** — patient name, ID and study dates removed from headers before they leave the process (`STRIP_PHI`, on by default)
- ✅ **Audit trail** — who generated, edited and signed each report, with timestamps

**Not implemented — do not assume otherwise:**
- ❌ **No regulatory compliance claim.** This is not HIPAA-, PIPEDA- or PHIPA-compliant, and no compliance assessment has been done. For a deployment serving Canadian patients, PIPEDA plus provincial health privacy law applies, not HIPAA; in Ghana, the Data Protection Act 2012 (Act 843). Jurisdiction matters and none of it has been worked through.
- ❌ **Reports are stored, and they contain clinical text.** The report store keeps findings, impressions and the free-text clinical indication. Nothing is encrypted at rest beyond what the database provides.
- ❌ **Images are sent to Google.** There is no local-first or on-premise inference path. Data residency has not been addressed; a Canadian deployment would need Vertex AI in `northamerica-northeast1`/`2`.
- ❌ **No authentication of users**, only of API clients. There is no identity behind the radiologist name recorded on an attestation — it is a text field.

---

## 🎯 Use Cases

1. **Radiology Departments** - Automate preliminary reports
2. **Teleradiology** - Remote reading with AI assistance
3. **Medical Education** - Teaching tool for residents
4. **Patient Engagement** - Improve health literacy
5. **Research** - Large-scale retrospective analysis

---

## 🗺️ Roadmap

- [x] DICOM native support (windowing, multi-frame, PHI stripping)
- [x] Report persistence with audit trail and radiologist sign-off
- [ ] FHIR R4 interoperability (not started)
- [ ] Clinical validation against a labelled dataset
- [ ] Data residency: Vertex AI regional inference
- [ ] Multi-language patient explanations
- [ ] 3D CT/MRI visualization
- [ ] EHR integration (Epic/Cerner)
- [ ] Voice dictation
- [ ] Differential diagnosis suggestions

---

## 👨‍💻 Author

**Christopher Crilly Pienaah**  
Master's in Analytics (3.96 GPA) | Northeastern University  
AI/ML Product Strategist | Founder, LuminaMed-AI

- 🔗 [LinkedIn](https://linkedin.com/in/christopher-pienaah)
- 📧 pienaah.c@northeastern.edu

*Actively seeking full-time opportunities in AI/ML Engineering and Product Strategy*

---

## ⚠️ Disclaimer

**For Research and Educational Purposes Only**  
Not FDA-approved. All AI-generated reports must be reviewed by qualified radiologists.

---

**Built with ❤️ for advancing medical AI and improving patient care**

[⭐ Star this repo](https://github.com/CrillyPienaah/luminamed-ai) • [Report Issues](https://github.com/CrillyPienaah/luminamed-ai/issues)