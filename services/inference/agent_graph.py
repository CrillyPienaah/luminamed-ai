"""LangGraph-based multi-agent orchestration for report generation."""
import base64
import json
import re
from typing import TypedDict, Annotated, Sequence, Any
from langgraph.graph import StateGraph, END
from langchain_core.messages import BaseMessage, HumanMessage
from langchain_google_genai import ChatGoogleGenerativeAI
import operator
import structlog

from packages.types import Finding, VerificationResult, Modality
from apps.api.app.config import get_settings


settings = get_settings()
log = structlog.get_logger()

VALID_SEVERITIES = {"normal", "mild", "moderate", "severe", "unknown"}


def _sniff_mime(image_base64: str) -> str:
    """Identify the image type from its magic bytes.

    The DICOM path produces PNG and direct uploads may be either PNG or JPEG,
    so the data URL must not hardcode one of them.
    """
    try:
        header = base64.b64decode(image_base64[:32], validate=False)
    except Exception:
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return "image/png"


def _image_message(text: str, image_base64: str) -> HumanMessage:
    """Build a multimodal message with a correctly typed data URL."""
    mime = _sniff_mime(image_base64)
    return HumanMessage(
        content=[
            {"type": "text", "text": text},
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{image_base64}"},
            },
        ]
    )


def _parse_json_response(content: Any) -> Any:
    """Extract a JSON object from an LLM response.

    Returns None when the response cannot be parsed. Callers must treat None as
    a failure and must not substitute a reassuring default in its place.
    """
    if not isinstance(content, str):
        return None

    text = content.strip()

    # Strip ```json ... ``` fences if present
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Fall back to the outermost JSON object or array in the response
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = text.find(opener), text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    return None


def _coerce_confidence(value: Any) -> float:
    """Clamp a model-supplied confidence into [0.0, 1.0], defaulting to 0.0."""
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


class GraphState(TypedDict):
    """State schema for LangGraph."""
    messages: Annotated[Sequence[BaseMessage], operator.add]
    study_id: str
    image_base64: str
    clinical_hint: str
    modality: str
    findings: list[dict]
    impression: str
    codes: dict
    verification: dict


def create_report_graph():
    """Create the multi-agent report generation graph."""
    
    # Initialize LLM
    llm = ChatGoogleGenerativeAI(
        model=settings.model_name,
        temperature=settings.model_temperature,
        max_tokens=settings.max_tokens,
        google_api_key=settings.google_api_key,
        # Fail with a real error instead of retrying with backoff until the
        # caller gives up. A report makes three calls, two of them carrying the
        # image, so an unbounded retry on any one of them exhausts the budget.
        timeout=settings.llm_request_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )
    
    # Define agent nodes
    def findings_agent(state: GraphState) -> GraphState:
        """Extract findings from image with optional RAG grounding."""
        
        # Retrieval is optional: the report is still generated without it, but
        # the degradation is logged rather than printed, so an outage is
        # visible in production instead of vanishing into stdout.
        knowledge_context = ""
        from services.rag.vector_store import retrieval_enabled

        if not retrieval_enabled():
            # A deliberate configuration state, not a failure: say so plainly
            # rather than logging a connection error once per report.
            log.info(
                "Retrieval not configured; generating without grounding",
                study_id=state.get('study_id'),
            )
        else:
            try:
                from services.rag.vector_store import get_knowledge_store
                knowledge_store = get_knowledge_store()
                relevant_knowledge = knowledge_store.search(
                    query=state['clinical_hint'],
                    limit=3,
                    # Restricted to the study's own modality. The knowledge base
                    # is chest radiography only, and an unrestricted lookup
                    # handed a brain MR or abdominal CT three radiograph
                    # passages labelled "Medical Reference" -- worse than no
                    # grounding at all.
                    modality=state['modality'],
                )
                knowledge_context = "\n\n".join([
                    f"Medical Reference: {k['text']} "
                    f"(Source: {k.get('source', 'unattributed')})"
                    for k in relevant_knowledge
                ])
                log.info(
                    "Retrieval grounding applied",
                    study_id=state.get('study_id'),
                    modality=state['modality'],
                    passages=len(relevant_knowledge),
                )
            except Exception as e:
                log.warning(
                    "Retrieval unavailable; generating without grounding",
                    study_id=state.get('study_id'),
                    error=str(e),
                    error_type=type(e).__name__,
                )
                knowledge_context = ""

        # Build prompt with or without RAG context
        ref_instruction = 'Reference the medical knowledge sources when applicable.' if knowledge_context else ''

        # Extract the knowledge section separately to avoid f-string backslash issue
        knowledge_section = f"Medical Knowledge References:\n{knowledge_context}\n" if knowledge_context else ""

        base_prompt = f"""You are a specialist radiologist analyzing a {state['modality']} image.

Clinical Context: {state['clinical_hint']}

{knowledge_section}
Task: Identify ALL clinically significant findings.

Be thorough but ONLY report findings actually visible in the image. If the study
is normal, return a single finding describing the normal appearance with
severity "normal".
{ref_instruction}

Respond with ONLY a JSON object in exactly this shape, and no other text:

{{
  "findings": [
    {{
      "text": "precise description of the finding",
      "location": "specific anatomical location",
      "severity": "normal" | "mild" | "moderate" | "severe",
      "confidence": 0.0
    }}
  ]
}}

"confidence" is your confidence in that specific finding, from 0.0 to 1.0.
Assign severity per finding based on what you actually observe. Do not default
to "normal" for a finding you would not describe as normal."""

        if settings.use_multimodal and state.get('image_base64'):
            message = _image_message(base_prompt, state['image_base64'])
        else:
            message = HumanMessage(content=base_prompt)

        response = llm.invoke([message])

        parsed = _parse_json_response(response.content)
        raw_findings = parsed.get('findings') if isinstance(parsed, dict) else parsed

        findings: list[dict] = []
        if isinstance(raw_findings, list):
            for item in raw_findings:
                if not isinstance(item, dict) or not item.get('text'):
                    continue
                severity = str(item.get('severity', 'unknown')).strip().lower()
                findings.append({
                    "text": str(item['text']),
                    "location": str(item['location']) if item.get('location') else None,
                    "severity": severity if severity in VALID_SEVERITIES else "unknown",
                    "confidence": _coerce_confidence(item.get('confidence')),
                    "supported_by_image": bool(state.get('image_base64')),
                })

        if not findings:
            # Structured parsing failed. Surface the raw text with an explicit
            # unknown severity rather than asserting the study is normal.
            findings = [{
                "text": str(response.content),
                "location": None,
                "severity": "unknown",
                "confidence": 0.0,
                "supported_by_image": False,
            }]

        state['findings'] = findings

        return state
    
    def impression_agent(state: GraphState) -> GraphState:
        """Synthesize impression from findings."""
        findings_summary = "\n".join([
            f"- {f['text']}" for f in state['findings']
        ])
        
        prompt = f"""You are a radiologist writing the IMPRESSION section.

Findings:
{findings_summary}

Clinical Context: {state['clinical_hint']}

Task: Write a concise, clinically actionable IMPRESSION that:
1. Summarizes key findings
2. Addresses the clinical question
3. Provides clear recommendations if needed

Keep to 2-3 sentences maximum. Be definitive where evidence supports it."""

        response = llm.invoke([HumanMessage(content=prompt)])
        state['impression'] = response.content
        
        return state
    
    def coding_agent(state: GraphState) -> GraphState:
        """Assign ICD-10 and CPT codes.

        Not implemented. This previously returned R91.8 / 71046 for every study
        regardless of modality or findings, which emitted fabricated billing
        codes for MRI and ultrasound exams. Returning nothing is the honest
        behaviour until a real coder is built and validated.
        """
        state['codes'] = {
            "icd_codes": [],
            "cpt_codes": [],
        }
        return state
    
    def verification_agent(state: GraphState) -> GraphState:
        """Verify each finding is actually supported by the image.

        A report is only marked verified when this check runs and passes. Every
        other path -- disabled, unparseable, errored -- reports unverified, so a
        missing check is never mistaken for a clean one.
        """
        if not settings.enable_verification:
            state['verification'] = {
                "is_verified": False,
                "confidence": 0.0,
                "hallucination_score": 0.0,
                "unsupported_claims": ["Verification is disabled; this report has not been checked."],
            }
            return state

        findings_list = "\n".join(
            f"{i}. [{f.get('severity', 'unknown')}] {f.get('text', '')}"
            for i, f in enumerate(state['findings'], 1)
        )

        prompt = f"""You are a quality assurance radiologist checking another
radiologist's report against the image it was written from.

Findings to verify:
{findings_list}

For each finding, decide whether it is genuinely supported by what is visible in
the image. Flag anything asserted but not visible.

Respond with ONLY a JSON object in exactly this shape, and no other text:

{{
  "is_verified": true,
  "confidence": 0.0,
  "hallucination_score": 0.0,
  "unsupported_claims": ["verbatim text of any finding not supported by the image"]
}}

"is_verified" is true only if every finding is supported.
"confidence" (0.0-1.0) is how confident you are in this verification.
"hallucination_score" (0.0-1.0) is the proportion of findings unsupported by the image."""

        if settings.use_multimodal and state.get('image_base64'):
            message = _image_message(prompt, state['image_base64'])
        else:
            message = HumanMessage(content=prompt)

        try:
            response = llm.invoke([message])
            parsed = _parse_json_response(response.content)
        except Exception as e:
            print(f"Verification call failed: {e}")
            parsed = None

        if not isinstance(parsed, dict):
            state['verification'] = {
                "is_verified": False,
                "confidence": 0.0,
                "hallucination_score": 1.0,
                "unsupported_claims": ["Verification could not be completed; treat this report as unchecked."],
            }
            return state

        claims = parsed.get('unsupported_claims')
        claims = [str(c) for c in claims] if isinstance(claims, list) else []
        hallucination_score = _coerce_confidence(parsed.get('hallucination_score'))

        state['verification'] = {
            "is_verified": bool(parsed.get('is_verified')) and not claims,
            "confidence": _coerce_confidence(parsed.get('confidence')),
            "hallucination_score": hallucination_score,
            "unsupported_claims": claims,
        }

        return state
    
    # Build graph
    workflow = StateGraph(GraphState)
    
    # Add nodes
    workflow.add_node("findings_analyzer", findings_agent)
    workflow.add_node("impression_writer", impression_agent)
    workflow.add_node("coding_specialist", coding_agent)
    workflow.add_node("quality_checker", verification_agent)
    
    # Define edges (execution flow)
    workflow.set_entry_point("findings_analyzer")
    workflow.add_edge("findings_analyzer", "impression_writer")
    workflow.add_edge("impression_writer", "coding_specialist")
    workflow.add_edge("coding_specialist", "quality_checker")
    workflow.add_edge("quality_checker", END)
    
    return workflow.compile()


# Singleton
_graph = None


def get_report_graph():
    """Get compiled report generation graph."""
    global _graph
    if _graph is None:
        _graph = create_report_graph()
    return _graph