"""LuminaMed AI - FastAPI Application."""
import asyncio
import time
import base64
import hmac
import io
import threading
from collections import defaultdict
from contextlib import asynccontextmanager
from fastapi import FastAPI, UploadFile, File, HTTPException, Form, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.security import APIKeyHeader
from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST
# The agent graph and the LLM client are synchronous. Calling them directly from
# an `async def` handler runs them ON the event loop, so one report freezes the
# whole process -- /health included -- for as long as the model takes. Three
# calls at a 90s timeout each means minutes of total unavailability, which is
# what "the API did not respond within 20s" in the portal was. Every blocking
# call below is handed to the threadpool instead.
from starlette.concurrency import run_in_threadpool

from services.coding import (
    NO_CODE_NOTE, QUALIFIER_LABELS, REQUIRED_QUALIFIER, VALIDATION_NOTE,
    lookup_cpt, supported_qualifiers, supported_regions,
)
import structlog

from apps.api.app.config import get_settings
from packages.types import (
    RadiologyReport, ReportMetadata, Finding,
    Modality, AnatomicalRegion, VerificationResult
)
from services.explain import terms_in
from services.inference.agent_graph import get_report_graph
from services.storage import create_report, init_db, session_scope
from apps.api.app.routers import reports as reports_router
from pydantic import BaseModel

class ExplainRequest(BaseModel):
    """Request to explain a report."""
    report_text: str
    reading_level: str = "grade8"  # grade6, grade8, grade12


class ExplainResponse(BaseModel):
    """Plain language explanation."""
    plain_language: str
    reading_level: str
    key_terms: dict[str, str]
    summary: str

# Setup structured logging
structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.stdlib.add_log_level,
        structlog.processors.JSONRenderer()
    ]
)
log = structlog.get_logger()

settings = get_settings()

# Prometheus metrics
REQUESTS = Counter('luminamed_requests_total', 'Total requests', ['endpoint', 'method'])
LATENCY = Histogram('luminamed_request_latency_seconds', 'Request latency', ['endpoint'])
ERRORS = Counter('luminamed_errors_total', 'Total errors', ['endpoint', 'error_type'])

# --- Authentication -------------------------------------------------------

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


async def require_api_key(api_key: str = Depends(_api_key_header)) -> None:
    """Reject requests without a valid X-API-Key header.

    Every endpoint that reaches the model provider is gated. Without this the
    API is an open proxy to a metered account.
    """
    if not settings.require_auth:
        return

    valid_keys = settings.api_keys_list
    if not valid_keys:
        log.error("Auth required but no API keys configured; refusing request")
        raise HTTPException(
            status_code=503,
            detail="Server authentication is not configured.",
        )

    if not api_key or not any(hmac.compare_digest(api_key, k) for k in valid_keys):
        raise HTTPException(status_code=401, detail="Invalid or missing API key.")


# --- Rate limiting --------------------------------------------------------

_rate_lock = threading.Lock()
_rate_buckets: dict[str, list[float]] = defaultdict(list)


async def rate_limit(request: Request) -> None:
    """Fixed-window per-IP rate limit.

    In-process only, which is sufficient for a single instance. Move to Redis
    before running more than one replica.
    """
    limit = settings.rate_limit_requests
    window = settings.rate_limit_window_seconds
    if limit <= 0:
        return

    client = request.headers.get("x-forwarded-for", "")
    client = client.split(",")[0].strip() if client else (
        request.client.host if request.client else "unknown"
    )

    now = time.monotonic()
    with _rate_lock:
        hits = [t for t in _rate_buckets[client] if now - t < window]
        if len(hits) >= limit:
            hits.append(now)  # keep the window accurate under sustained load
            _rate_buckets[client] = hits
            retry_after = int(window - (now - hits[0])) + 1
            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded.",
                headers={"Retry-After": str(retry_after)},
            )
        hits.append(now)
        _rate_buckets[client] = hits


PROTECTED = [Depends(require_api_key), Depends(rate_limit)]


# --- Uploads --------------------------------------------------------------

async def _read_upload_within_limit(upload: UploadFile) -> bytes:
    """Read an upload, aborting as soon as it exceeds the configured limit.

    Reads in chunks so an oversized body is rejected without first being loaded
    into memory in full.
    """
    limit = settings.max_upload_bytes
    chunks: list[bytes] = []
    total = 0

    while chunk := await upload.read(1024 * 1024):
        total += len(chunk)
        if total > limit:
            raise HTTPException(
                status_code=413,
                detail=f"File too large: exceeds {limit} bytes.",
            )
        chunks.append(chunk)

    if total == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    return b"".join(chunks)


def _is_rate_limited(error: Exception) -> bool:
    """Whether a model call failed because of quota or rate limiting.

    Google raises ResourceExhausted, OpenAI RateLimitError, and langchain
    re-raises whichever the configured provider produced. Rather than import
    every provider's exception type, match the signals they all carry.
    """
    text = f"{type(error).__name__} {error}".lower()
    return (
        "resourceexhausted" in text
        or "ratelimit" in text
        or "429" in text
        or "exceeded your current quota" in text
        or "rate limit" in text
    )


def _technique_line(modality: Modality, region: AnatomicalRegion,
                    exam_detail: str) -> str:
    """Describe the exam from what was recorded about it.

    Previously a fixed "<MODALITY> examination performed", which said nothing
    the modality field did not already say and omitted the body part even when
    it was known.
    """
    parts = [modality.value.upper()]
    if region != AnatomicalRegion.UNKNOWN:
        parts.append(f"of the {region.value.replace('_', ' ')}")
    detail = QUALIFIER_LABELS.get(exam_detail or "")
    if detail:
        parts.append(f"({detail})")
    return " ".join(parts) + " examination performed"


def _prepare_image_base64(image_bytes: bytes) -> str:
    """Downscale an image if needed, then base64-encode it for the model.

    Latency and token cost scale with resolution, and a request makes two
    image-carrying calls. Beyond roughly 1500px on the long edge neither adds
    diagnostic information, so oversized uploads -- phone screenshots and
    full-resolution radiographs alike -- are reduced first.

    Any failure here is non-fatal: the original bytes are sent instead.
    """
    limit = settings.max_image_dimension
    if limit <= 0:
        return base64.b64encode(image_bytes).decode('utf-8')

    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as image:
            if max(image.size) <= limit:
                return base64.b64encode(image_bytes).decode('utf-8')

            resized = image.copy()
            resized.thumbnail((limit, limit), Image.LANCZOS)
            if resized.mode not in ("RGB", "L"):
                resized = resized.convert("RGB")

            buffer = io.BytesIO()
            resized.save(buffer, format="PNG")

            log.info(
                "Downscaled image before inference",
                original=f"{image.size[0]}x{image.size[1]}",
                resized=f"{resized.size[0]}x{resized.size[1]}",
            )
            return base64.b64encode(buffer.getvalue()).decode('utf-8')
    except Exception as e:
        log.warning("Image downscale failed; sending original", error=str(e))
        return base64.b64encode(image_bytes).decode('utf-8')


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown events."""
    log.info("Starting LuminaMed AI", version=settings.app_version)

    # Report store. Without this the worklist exists only in a browser session
    # and an attestation is lost the moment the tab closes.
    try:
        init_db()
        log.info("Report store ready")
    except Exception as e:
        # A missing store must not take the whole API down; generation still
        # works, persistence does not.
        log.error("Report store unavailable", error=str(e))

    # Initialize services
    _ = get_report_graph()  # Warm up graph compilation

    log.info("LuminaMed AI ready")
    yield
    
    log.info("Shutting down LuminaMed AI")


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Multi-agent radiology report generation with verifiable AI",
    lifespan=lifespan
)

# CORS. Credentials are off: the API authenticates with an X-API-Key header,
# not cookies, and "*" with allow_credentials=True is rejected by browsers.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_allow_origins_list,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-API-Key"],
)

# Worklist. Registered explicitly -- an unregistered router serves nothing, and
# a client coded against one will silently get nothing back.
app.include_router(reports_router.router, dependencies=PROTECTED)


@app.get("/")
async def root():
    """Root endpoint with API info."""
    return {
        "name": settings.app_name,
        "version": settings.app_version,
        "status": "operational",
        "docs": "/docs",
        "health": "/health"
    }


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    REQUESTS.labels(endpoint="/health", method="GET").inc()
    return {
        "status": "healthy",
        "version": settings.app_version,
        "environment": settings.environment
    }


@app.get("/metrics")
async def metrics():
    """Prometheus metrics endpoint."""
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/v1/coding/options", dependencies=PROTECTED)
async def coding_options():
    """Regions and exam details the CPT table can actually answer for.

    The portal builds its inputs from this rather than holding its own copy,
    so a selectable combination is always one the table covers. Derived from
    CPT_TABLE itself, so it cannot drift from the codes that get looked up.
    """
    REQUESTS.labels(endpoint="/v1/coding/options", method="GET").inc()
    return {
        "modalities": {
            m.value: {
                # Keyed by region, not flattened across the modality: the
                # table has a 4-view chest radiograph but no 4-view abdomen.
                "regions": {
                    r.value: supported_qualifiers(m, r)
                    for r in supported_regions(m)
                },
                "exam_detail_required": bool(REQUIRED_QUALIFIER.get(m)),
                "exam_detail_prompt": REQUIRED_QUALIFIER.get(m, ""),
            }
            for m in Modality
            if m != Modality.UNKNOWN and supported_regions(m)
        },
        "labels": QUALIFIER_LABELS,
        "validation_note": VALIDATION_NOTE,
        "no_code_note": NO_CODE_NOTE,
    }


@app.post("/v1/report", response_model=RadiologyReport, dependencies=PROTECTED)
async def generate_report(
    image: UploadFile = File(..., description="Medical image (PNG/JPEG/DICOM)"),
    clinical_hint: str = Form("", description="Optional clinical context"),
    modality: str = Form("xray", description="Image modality"),
    region: str = Form(
        "unknown",
        description="Body region examined. Recorded on the report and used to "
                    "look up the procedure code.",
    ),
    exam_detail: str = Form(
        "",
        description="Detail needed to pick between procedure codes for this "
                    "modality: views for radiography, contrast for CT/MRI, "
                    "complete or limited for ultrasound. Omitted means no "
                    "code is assigned.",
    ),
):
    """Generate radiology report using multi-agent system."""
    start_time = time.perf_counter()
    REQUESTS.labels(endpoint="/v1/report", method="POST").inc()

    # Validated outside the try block so client errors are not swallowed by the
    # catch-all below and re-raised as 500s.
    if image.content_type not in settings.allowed_content_types_list:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported content type: {image.content_type}"
        )

    try:
        parsed_modality = Modality(modality)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported modality: {modality}. "
                   f"Expected one of: {', '.join(m.value for m in Modality)}"
        )

    try:
        parsed_region = AnatomicalRegion(region or "unknown")
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported region: {region}. "
                   f"Expected one of: {', '.join(r.value for r in AnatomicalRegion)}"
        )

    # Rejected rather than ignored. A misspelt exam detail that is silently
    # dropped produces a report whose coding note blames the table for a gap
    # the caller could have fixed.
    if exam_detail and exam_detail not in QUALIFIER_LABELS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported exam_detail: {exam_detail}. Expected one of: "
                   f"{', '.join(sorted(QUALIFIER_LABELS))}, or empty."
        )

    image_data = await _read_upload_within_limit(image)

    try:
        # Encode for multimodal
        image_base64 = _prepare_image_base64(image_data)
        
        # Generate unique study ID
        study_id = f"study_{int(time.time() * 1000)}"
        
        log.info("Generating report", study_id=study_id, modality=modality)
        
        # Execute agent graph
        graph = get_report_graph()
        initial_state = {
            "messages": [],
            "study_id": study_id,
            "image_base64": image_base64,
            "clinical_hint": clinical_hint or "No clinical context provided",
            "modality": modality,
            "findings": [],
            "impression": "",
            "codes": {},
            "verification": {}
        }
        
        result = await run_in_threadpool(graph.invoke, initial_state)
        
        # Build structured report
        processing_time_ms = int((time.perf_counter() - start_time) * 1000)
        
        findings = [
            Finding(
                text=f['text'],
                location=f.get('location'),
                severity=f.get('severity'),
                confidence=f['confidence'],
                supported_by_image=f.get('supported_by_image', False)
            )
            for f in result['findings']
        ]

        verification = (
            VerificationResult(**result['verification'])
            if result.get('verification')
            else None
        )

        metadata = ReportMetadata(
            study_id=study_id,
            # Taken from the request, not inferred from the image. It was
            # hardcoded -- first to CHEST, which mislabelled every non-chest
            # study, then to UNKNOWN, which made procedure coding impossible.
            modality=parsed_modality,
            anatomical_region=parsed_region,
            model_version=settings.model_name,
            processing_time_ms=processing_time_ms,
            tokens_used=0,  # Not tracked yet; was hardcoded to 2000.
            verification_status=verification
        )

        # Billing codes come from a table keyed on what the exam was, never
        # from the model. The graph's coding node is deliberately inert: see
        # services/coding/procedure_codes.py.
        cpt = lookup_cpt(parsed_modality, parsed_region, exam_detail or None)
        if cpt.codes:
            log.info(
                "Procedure code assigned",
                study_id=study_id,
                cpt=cpt.code_values,
                requires_validation=cpt.requires_validation,
            )
        else:
            log.info(
                "No procedure code assigned",
                study_id=study_id,
                reason=cpt.reason,
            )

        report = RadiologyReport(
            clinical_indication=clinical_hint if clinical_hint else None,
            technique=_technique_line(parsed_modality, parsed_region, exam_detail),
            findings=findings,
            impression=result['impression'],
            icd_codes=result['codes'].get('icd_codes', []),
            cpt_codes=cpt.code_values,
            coding_note=cpt.reason or VALIDATION_NOTE,
            metadata=metadata
        )
        
        LATENCY.labels(endpoint="/v1/report").observe(processing_time_ms / 1000)

        # Persist the draft so it reaches the worklist. A storage failure must
        # not lose a report the caller has already paid for, so it is logged and
        # the report is still returned -- it simply will not appear in the
        # worklist, which the caller can see.
        try:
            with session_scope() as session:
                create_report(session, report.model_dump(mode="json"))
        except Exception as e:
            ERRORS.labels(endpoint="/v1/report", error_type="PersistenceError").inc()
            log.error("Report generated but not persisted",
                      study_id=study_id, error=str(e))

        log.info(
            "Report generated successfully",
            study_id=study_id,
            processing_time_ms=processing_time_ms,
            verification_passed=verification.is_verified if verification else None
        )
        
        return report

    except HTTPException:
        raise
    except Exception as e:
        ERRORS.labels(endpoint="/v1/report", error_type=type(e).__name__).inc()
        log.error("Report generation failed", error=str(e), exc_info=True)
        # Detail is deliberately generic: exception text can carry file paths,
        # provider errors and prompt fragments.
        raise HTTPException(status_code=500, detail="Report generation failed.")


@app.post("/v1/explain", response_model=ExplainResponse, dependencies=PROTECTED)
async def explain_report(request: ExplainRequest):
    """Explain radiology report in plain language."""
    REQUESTS.labels(endpoint="/v1/explain", method="POST").inc()
    start_time = time.perf_counter()
    
    try:
        from langchain_google_genai import ChatGoogleGenerativeAI
        from langchain_core.messages import HumanMessage
        
        llm = ChatGoogleGenerativeAI(
            model=settings.model_name,
            temperature=0.3,
            google_api_key=settings.google_api_key
        )
        
        # Reading level prompts. The web client sends basic/intermediate/advanced
        # while the API was written for grade6/grade8/grade12, so every request
        # silently fell through to the default and the selector did nothing.
        # Both vocabularies are accepted.
        level_prompts = {
            "grade6": "Explain like I'm 12 years old. Use very simple words. No medical jargon.",
            "grade8": "Explain in simple terms that a middle school student can understand. Define medical terms clearly.",
            "grade12": "Explain clearly but you can use some medical terminology with definitions."
        }
        level_aliases = {
            "basic": "grade6",
            "intermediate": "grade8",
            "advanced": "grade12",
        }
        requested_level = request.reading_level.strip().lower()
        resolved_level = level_aliases.get(requested_level, requested_level)
        
        prompt = f"""{level_prompts.get(resolved_level, level_prompts['grade8'])}

Original Radiology Report:
{request.report_text}

Task:
1. Explain what the report means in plain language
2. Focus on what the patient needs to know
3. Explain any concerning findings clearly
4. Provide reassurance where appropriate
5. Explain next steps if mentioned

Be clear, compassionate, and accurate. Don't add medical advice beyond what's in the report."""

        summary_prompt = f"In 1-2 sentences, what is the main takeaway from this report?\n\n{request.report_text}"

        # The explanation and the summary are independent -- neither reads the
        # other's output -- so they are issued together. Run in sequence this
        # endpoint took ~250s against production, which is past the point where
        # a patient waiting on a page assumes it has broken.
        response, summary_response = await asyncio.gather(
            run_in_threadpool(llm.invoke, [HumanMessage(content=prompt)]),
            run_in_threadpool(llm.invoke, [HumanMessage(content=summary_prompt)]),
        )
        plain_text = response.content

        # Only terms the report actually contains. This used to be a fixed
        # chest-radiography glossary returned with every explanation, so a
        # patient whose renal ultrasound was clear received definitions of
        # pneumothorax and cardiomegaly -- serious conditions, none of them in
        # their report and none of them relating to a kidney.
        key_terms = terms_in(request.report_text)

        processing_time = time.perf_counter() - start_time
        LATENCY.labels(endpoint="/v1/explain").observe(processing_time)
        
        log.info("Explanation generated", reading_level=request.reading_level, time_ms=int(processing_time*1000))
        
        return ExplainResponse(
            plain_language=plain_text,
            reading_level=request.reading_level,
            key_terms=key_terms,
            summary=summary_response.content
        )
        
    except HTTPException:
        raise
    except Exception as e:
        ERRORS.labels(endpoint="/v1/explain", error_type=type(e).__name__).inc()
        log.error("Explanation failed", error=str(e))

        # A model quota or rate limit is temporary and the caller should try
        # again; a 500 tells them the service is broken and invites them to
        # give up or keep hammering it. Matched on the error text because
        # langchain re-raises the provider's exception type, which differs by
        # provider and is not worth importing here.
        if _is_rate_limited(e):
            raise HTTPException(
                status_code=429,
                detail="The explanation service is temporarily over its "
                       "capacity limit. Please try again later.",
            )
        raise HTTPException(status_code=500, detail="Explanation failed.")

@app.post("/v1/analyze-dicom", dependencies=PROTECTED)
async def analyze_dicom(
    dicom_file: UploadFile = File(..., description="DICOM file"),
    clinical_hint: str = Form("", description="Clinical context"),
    window: str = Form(
        "",
        description="Display window: a preset name (lung, mediastinum, bone, "
                    "brain, abdomen, liver, soft_tissue, angio), or blank to "
                    "use the window recorded in the file."
    ),
):
    """Analyze a DICOM study and return findings."""
    start_time = time.perf_counter()
    REQUESTS.labels(endpoint="/v1/analyze-dicom", method="POST").inc()

    from services.dicom.dicom_utils import (
        DicomDecodeError, dicom_to_png, normalise_modality, validate_window_name
    )

    # This endpoint previously accepted any file of any size, unlike /v1/report.
    if dicom_file.content_type not in settings.allowed_content_types_list:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported content type: {dicom_file.content_type}"
        )

    # Checked before the upload is read so a bad parameter is not masked by a
    # later decode failure.
    try:
        validate_window_name(window)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    dicom_bytes = await _read_upload_within_limit(dicom_file)

    # Filename can itself carry patient identifiers, so it is not logged.
    log.info("Processing DICOM file", size_bytes=len(dicom_bytes))

    # Render and read metadata in one parse. Decode failures are surfaced to the
    # caller rather than being replaced with a blank placeholder image.
    try:
        png_bytes, metadata = dicom_to_png(dicom_bytes, window=window or None)
    except DicomDecodeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    try:
        image_base64 = _prepare_image_base64(png_bytes)
        
        # Generate report using existing agent system
        study_id = f"dicom_{int(time.time() * 1000)}"
        
        graph = get_report_graph()
        initial_state = {
            "messages": [],
            "study_id": study_id,
            "image_base64": image_base64,
            "clinical_hint": clinical_hint or "DICOM image analysis",
            "modality": normalise_modality(metadata.get('modality')),
            "findings": [],
            "impression": "",
            "codes": {},
            "verification": {}
        }
        
        result = await run_in_threadpool(graph.invoke, initial_state)
        
        # No bounding boxes. These were previously generated as a fixed diagonal
        # staircase unrelated to the image, and the severity colour was derived
        # from a hardcoded "normal", so every box rendered green. Localisation
        # has to come from a real detection model before it can be drawn on a
        # medical image.
        findings_out = [
            {
                "text": finding['text'],
                "confidence": finding['confidence'],
                "severity": finding.get('severity', 'unknown'),
                "bbox": None,
            }
            for finding in result['findings']
        ]

        processing_time_ms = int((time.perf_counter() - start_time) * 1000)

        log.info("DICOM analysis complete", study_id=study_id, time_ms=processing_time_ms)

        return {
            "study_id": study_id,
            "metadata": metadata,
            "findings": findings_out,
            "impression": result['impression'],
            "verification": result.get('verification'),
            "image_base64": image_base64,
            "image_width": metadata.get('image_width'),
            "image_height": metadata.get('image_height'),
            "processing_time_ms": processing_time_ms
        }

    except HTTPException:
        raise
    except Exception as e:
        ERRORS.labels(endpoint="/v1/analyze-dicom", error_type=type(e).__name__).inc()
        log.error("DICOM analysis failed", error=str(e), exc_info=True)
        raise HTTPException(status_code=500, detail="DICOM analysis failed.")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "apps.api.app.main:app",
        host=settings.api_host,
        port=settings.api_port,
        reload=settings.debug
    )