"""LuminaMed AI - Radiologist Portal.

Report layout follows the conventional diagnostic radiology order (clinical
indication, technique, comparison, findings, impression) so a reader can scan
it the way they scan a dictated report.
"""
import io
import json
import os
import time
from datetime import datetime, timezone

import pandas as pd
import requests
import streamlit as st
from PIL import Image

APP_VERSION = "0.1.0"

st.set_page_config(
    page_title="LuminaMed - Radiologist Portal",
    layout="wide",
    initial_sidebar_state="expanded",
)

API_BASE_URL = os.getenv("API_URL", "https://luminamed-ai-production.up.railway.app")

# A report runs three model calls, two of them carrying the image, so 60s was
# routinely too short and surfaced as "the AI is taking longer than expected".
REQUEST_TIMEOUT_SECONDS = int(os.getenv("API_TIMEOUT_SECONDS", "180"))

# Sent as X-API-Key. The API refuses unauthenticated requests.
API_KEY = os.getenv("LUMINAMED_API_KEY", "")

MODALITIES = ["xray", "ct", "mri", "ultrasound", "mammography"]

MODALITY_LABELS = {
    "xray": "Radiograph (XR)",
    "ct": "Computed Tomography (CT)",
    "mri": "Magnetic Resonance (MR)",
    "ultrasound": "Ultrasound (US)",
    "mammography": "Mammography (MG)",
}

# Display names for anatomical regions. The selectable values come from the
# API's coding options, so this only has to spell them, not decide them; an
# unlisted value falls back to its own text rather than disappearing.
REGION_LABELS = {
    "chest": "Chest",
    "abdomen": "Abdomen",
    "retroperitoneum": "Retroperitoneum (kidneys, adrenals)",
    "head": "Head",
    "spine": "Spine",
    "extremity": "Extremity",
    "pelvis": "Pelvis",
    "breast": "Breast",
    "unknown": "Not specified",
}

# Diagnosis coding is not attempted at all. The agent that used to do it
# returned the same hardcoded ICD-10 code for every study regardless of what
# the image showed, so it was switched off rather than left to look plausible.
ICD_NOT_PERFORMED = "Not generated. This system does not assign diagnosis codes."


def region_label(value) -> str:
    text = str(value or "unknown")
    return REGION_LABELS.get(text, text.replace("_", " ").title())


SEVERITY_META = {
    "normal": ("Normal", "#3FB97F"),
    "mild": ("Mild", "#E0B341"),
    "moderate": ("Moderate", "#E08B41"),
    "severe": ("Severe", "#E05A5A"),
    "unknown": ("Unclassified", "#8B97A8"),
}

STATUS_META = {
    "draft": ("Preliminary", "#E0B341"),
    "approved": ("Finalised", "#3FB97F"),
}


# --------------------------------------------------------------------------
# Styling
# --------------------------------------------------------------------------

st.markdown(
    """
<style>
  :root {
    --surface:   #171E26;
    --surface-2: #1E2631;
    --border:    #2A3441;
    --muted:     #8B97A8;
    --accent:    #4C8DFF;
  }

  .block-container { padding-top: 2.2rem; max-width: 1500px; }
  footer, #MainMenu { visibility: hidden; }

  /* Masthead */
  .lm-masthead {
    display: flex; align-items: baseline; gap: .75rem;
    border-bottom: 1px solid var(--border);
    padding-bottom: .9rem; margin-bottom: .4rem;
  }
  .lm-title { font-size: 1.45rem; font-weight: 650; letter-spacing: -.01em; }
  .lm-sub   { color: var(--muted); font-size: .85rem; }

  /* Use-restriction banner */
  .lm-banner {
    background: rgba(224,179,65,.09);
    border: 1px solid rgba(224,179,65,.35);
    border-left: 3px solid #E0B341;
    border-radius: 4px; padding: .6rem .85rem; margin: .9rem 0 1.3rem 0;
    font-size: .82rem; color: #E8D9A8; line-height: 1.5;
  }

  /* Report document */
  .lm-doc {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 6px; padding: 1.5rem 1.7rem; margin-bottom: 1rem;
  }
  .lm-sec {
    font-size: .72rem; font-weight: 700; letter-spacing: .13em;
    text-transform: uppercase; color: var(--muted);
    margin: 1.4rem 0 .5rem 0; padding-bottom: .3rem;
    border-bottom: 1px solid var(--border);
  }
  .lm-sec:first-child { margin-top: 0; }
  .lm-body { font-size: .94rem; line-height: 1.65; white-space: pre-line; }
  .lm-none { color: var(--muted); font-style: italic; font-size: .9rem; }

  /* Study header strip */
  .lm-meta { display: flex; flex-wrap: wrap; gap: 2.2rem; margin-bottom: .3rem; }
  .lm-meta-k {
    font-size: .68rem; letter-spacing: .1em; text-transform: uppercase;
    color: var(--muted); margin-bottom: .18rem;
  }
  .lm-meta-v { font-size: .9rem; font-variant-numeric: tabular-nums; }

  /* Findings */
  .lm-finding {
    border-left: 2px solid var(--border);
    padding: .1rem 0 .1rem .9rem; margin: .9rem 0;
  }
  .lm-finding-h {
    display: flex; align-items: center; gap: .55rem;
    margin-bottom: .3rem; flex-wrap: wrap;
  }
  .lm-loc { font-size: .82rem; color: var(--muted); }

  /* Chips */
  .lm-chip {
    display: inline-block; padding: .12rem .5rem; border-radius: 3px;
    font-size: .68rem; font-weight: 650; letter-spacing: .07em;
    text-transform: uppercase; border: 1px solid;
  }
  .lm-conf {
    font-size: .74rem; color: var(--muted);
    font-variant-numeric: tabular-nums;
  }

  /* QA panel */
  .lm-qa {
    border: 1px solid var(--border); border-radius: 6px;
    padding: 1rem 1.2rem; background: var(--surface-2);
  }
  .lm-qa-row {
    display: flex; justify-content: space-between;
    padding: .35rem 0; font-size: .86rem;
    border-bottom: 1px solid rgba(42,52,65,.6);
  }
  .lm-qa-row:last-child { border-bottom: none; }
  .lm-qa-k { color: var(--muted); }
  .lm-qa-v { font-variant-numeric: tabular-nums; }

  /* Attestation */
  .lm-attest {
    border: 1px solid rgba(63,185,127,.3);
    background: rgba(63,185,127,.06);
    border-radius: 6px; padding: .9rem 1.1rem;
    font-size: .84rem; line-height: 1.6;
  }

  .lm-empty {
    border: 1px dashed var(--border); border-radius: 6px;
    padding: 2.5rem 1rem; text-align: center; color: var(--muted);
    font-size: .9rem;
  }

  div[data-testid="stMetricValue"] { font-size: 1.5rem; }
</style>
""",
    unsafe_allow_html=True,
)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def show_image(image, caption=None):
    """Render an image full-width across Streamlit versions.

    st.image took use_column_width until 1.41 and use_container_width after;
    the pinned version here is 1.29, so the newer name must not be assumed.
    """
    try:
        st.image(image, caption=caption, use_container_width=True)
    except TypeError:
        st.image(image, caption=caption, use_column_width=True)


def chip(label: str, colour: str) -> str:
    return (
        f'<span class="lm-chip" style="color:{colour};border-color:{colour}55;'
        f'background:{colour}14">{label}</span>'
    )


def severity_chip(severity) -> str:
    key = str(severity or "unknown").lower()
    label, colour = SEVERITY_META.get(key, SEVERITY_META["unknown"])
    return chip(label, colour)


def status_chip(status) -> str:
    key = str(status or "draft").lower()
    label, colour = STATUS_META.get(key, STATUS_META["draft"])
    return chip(label, colour)


def api_headers() -> dict:
    return {"X-API-Key": API_KEY} if API_KEY else {}


# --------------------------------------------------------------------------
# Worklist API client
#
# The worklist is served by the API, not held in the browser session. A report
# generated on one machine is readable on another, and an attestation survives
# a page reload -- which is the whole point of recording who signed it.
# --------------------------------------------------------------------------

WORKLIST_TIMEOUT_SECONDS = 20


def api_call(method: str, path: str, **kwargs) -> tuple[bool, object]:
    """Call the worklist API.

    Returns ``(ok, payload)`` on success and ``(False, message)`` otherwise, so
    callers render an error instead of raising inside a Streamlit rerun.
    """
    try:
        response = requests.request(
            method,
            f"{API_BASE_URL}{path}",
            headers=api_headers(),
            timeout=WORKLIST_TIMEOUT_SECONDS,
            **kwargs,
        )
    except requests.exceptions.Timeout:
        return False, f"The API did not respond within {WORKLIST_TIMEOUT_SECONDS}s."
    except requests.exceptions.ConnectionError:
        return False, f"Could not reach the API at {API_BASE_URL}."
    except Exception as e:  # noqa: BLE001 - surfaced to the operator
        return False, f"Unexpected error: {e}"

    if response.status_code == 200:
        try:
            return True, response.json()
        except ValueError:
            return False, "The API returned a response that was not JSON."

    if response.status_code == 401:
        return False, (
            "Not authorised. Set LUMINAMED_API_KEY on this app to one of the "
            "keys configured as API_KEYS on the API."
        )
    if response.status_code == 404:
        # Only the worklist routes address a study. A 404 on anything else is
        # a route this API does not serve -- usually a portal newer than the
        # API it is pointed at -- and saying "no longer in the worklist" sends
        # the reader looking for a missing report instead of a version skew.
        if path.startswith("/v1/reports/"):
            return False, "That study is no longer in the worklist."
        return False, (
            f"The API at {API_BASE_URL} does not serve {path}. It is likely "
            f"running an older version than this portal."
        )
    if response.status_code == 409:
        return False, (
            "This report has already been finalised. A signed report cannot be "
            "changed; reload the worklist to see the signed version."
        )
    if response.status_code == 429:
        return False, "Rate limited. Wait a moment and try again."

    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = None
    if isinstance(detail, list) and detail:  # FastAPI validation errors
        detail = detail[0].get("msg")
    return False, str(detail or f"Request failed ({response.status_code}).")


@st.cache_data(ttl=300, show_spinner=False)
def fetch_coding_options() -> tuple[bool, object]:
    """Regions and exam details the API's CPT table can answer for.

    Fetched rather than hardcoded here: the portal offering a combination the
    table has no code for would produce exactly the silent gap this is meant
    to close. Cached because it only changes when the table does.
    """
    return api_call("GET", "/v1/coding/options")


def fetch_worklist() -> tuple[bool, object]:
    return api_call("GET", "/v1/reports", params={"limit": 100})


def fetch_report(study_id: str) -> tuple[bool, object]:
    return api_call("GET", f"/v1/reports/{study_id}")


def fetch_audit(study_id: str) -> tuple[bool, object]:
    return api_call("GET", f"/v1/reports/{study_id}/audit")


def save_report(study_id: str, actor: str, findings: list, impression: str):
    return api_call(
        "PATCH", f"/v1/reports/{study_id}",
        json={"actor": actor, "findings": findings, "impression": impression},
    )


def finalise_report(study_id: str, actor: str) -> tuple[bool, object]:
    return api_call(
        "POST", f"/v1/reports/{study_id}/finalise", json={"actor": actor}
    )


def audit_detail(detail) -> str:
    """Summarise one audit event's payload in a single readable line.

    An edit records the whole before-state, which is far too much for a table
    cell; what a reader needs there is what changed, not what it was.
    """
    detail = detail or {}
    parts = []

    findings = detail.get("findings")
    if isinstance(findings, dict):
        parts.append(
            f"findings {findings.get('before_count', '?')} → "
            f"{findings.get('after_count', '?')}"
        )
    if isinstance(detail.get("impression"), dict):
        parts.append("impression rewritten")

    labels = {
        "model_version": "model",
        "finding_count": "findings",
        "verified": "image check passed",
        "edited_from_ai_draft": "edited before signing",
    }
    for key, label in labels.items():
        if key in detail and not isinstance(detail[key], (dict, list)):
            value = detail[key]
            if isinstance(value, bool):
                value = "yes" if value else "no"
            parts.append(f"{label}: {value}")

    return ", ".join(parts) or "--"


def stored_to_report(detail: dict) -> dict:
    """Adapt a stored report into the shape the renderers already expect.

    The generation endpoint nests study descriptors under ``metadata``; the
    worklist returns them flat. Converting here keeps one rendering path for
    both, rather than two that can drift apart.
    """
    return {
        "clinical_indication": detail.get("clinical_indication"),
        "technique": detail.get("technique"),
        "findings": detail.get("findings") or [],
        "impression": detail.get("impression") or "",
        "icd_codes": detail.get("icd_codes") or [],
        "cpt_codes": detail.get("cpt_codes") or [],
        "coding_note": detail.get("coding_note") or "",
        "metadata": {
            "study_id": detail.get("study_id"),
            "modality": detail.get("modality"),
            "anatomical_region": detail.get("anatomical_region"),
            "model_version": detail.get("model_version"),
            "processing_time_ms": detail.get("processing_time_ms", 0),
            "verification_status": detail.get("verification"),
        },
        # The portal's own vocabulary predates the store's; mapped rather than
        # renamed so saved reports and freshly generated ones render alike.
        "status": "approved" if detail.get("status") == "finalised" else "draft",
        "approved_by": detail.get("approved_by"),
        "approved_at": detail.get("approved_at"),
        "generated_at": detail.get("created_at"),
        "ai_draft": detail.get("ai_draft") or {},
        "edited_from_ai_draft": bool(detail.get("edited_from_ai_draft")),
    }


def _clean_text(value) -> str:
    """Editor cells come back as NaN when a dynamic row is left blank."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).strip()


def _clean_confidence(value) -> float:
    """Coerce an edited confidence into [0.0, 1.0], defaulting to 0.0."""
    try:
        if value is None or pd.isna(value):
            return 0.0
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fmt_timestamp(value) -> str:
    if not value:
        return "--"
    try:
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return str(value)[:16]


def meta_strip(pairs) -> str:
    cells = "".join(
        f'<div><div class="lm-meta-k">{k}</div>'
        f'<div class="lm-meta-v">{v}</div></div>'
        for k, v in pairs
    )
    return f'<div class="lm-meta">{cells}</div>'


def report_to_text(report: dict) -> str:
    """Render the report as plain text, in dictation order."""
    metadata = report.get("metadata", {})
    lines = [
        "LUMINAMED AI - PRELIMINARY REPORT",
        "AI-generated. Research use only. Not for diagnostic use.",
        "",
        f"Study ID    : {metadata.get('study_id', '--')}",
        f"Modality    : {MODALITY_LABELS.get(metadata.get('modality'), metadata.get('modality', '--'))}",
        f"Region      : {region_label(metadata.get('anatomical_region'))}",
        f"Generated   : {fmt_timestamp(report.get('generated_at'))}",
        f"Status      : {STATUS_META.get(report.get('status', 'draft'), ('Preliminary',))[0]}",
        "",
        "CLINICAL INDICATION",
        report.get("clinical_indication") or "Not provided.",
        "",
        "TECHNIQUE",
        report.get("technique") or "Not recorded.",
        "",
        "COMPARISON",
        "None available.",
        "",
        "FINDINGS",
    ]

    findings = report.get("findings") or []
    if findings:
        for i, finding in enumerate(findings, 1):
            severity = SEVERITY_META.get(
                str(finding.get("severity", "unknown")).lower(),
                SEVERITY_META["unknown"],
            )[0]
            location = finding.get("location") or "Site not specified"
            lines.append(f"{i}. [{severity}] {location}")
            lines.append(f"   {finding.get('text', '')}")
    else:
        lines.append("None reported.")

    lines += ["", "IMPRESSION", report.get("impression") or "Not generated.", ""]

    icd = report.get("icd_codes") or []
    cpt = report.get("cpt_codes") or []
    lines += [
        "CODING",
        f"ICD-10: {', '.join(icd) if icd else ICD_NOT_PERFORMED}",
        f"CPT   : {', '.join(cpt) if cpt else 'None.'}",
    ]
    # Why there is or is not a CPT code. Without it an empty field reads as
    # "nothing to bill" rather than "the exam detail needed was not recorded".
    coding_note = report.get("coding_note")
    if coding_note:
        lines.append(f"        {coding_note}")
    lines += ["", "AUTOMATED QUALITY CHECK"]

    verification = metadata.get("verification_status")
    if verification:
        lines.append(
            f"Verified: {'Yes' if verification.get('is_verified') else 'No'}"
        )
        lines.append(
            f"Model self-reported confidence: {verification.get('confidence', 0):.0%}"
        )
        for claim in verification.get("unsupported_claims") or []:
            lines.append(f"  - Unsupported: {claim}")
    else:
        lines.append("Not performed.")

    if report.get("status") == "approved":
        lines += [
            "",
            "ATTESTATION",
            f"Reviewed and approved by: {report.get('approved_by', '--')}",
            f"At: {fmt_timestamp(report.get('approved_at'))}",
        ]

    return "\n".join(lines)


def render_findings(findings) -> str:
    if not findings:
        return '<div class="lm-none">None reported.</div>'

    blocks = []
    for finding in findings:
        confidence = finding.get("confidence")
        conf_html = (
            f'<span class="lm-conf">confidence {confidence:.0%}</span>'
            if isinstance(confidence, (int, float))
            else ""
        )
        location = finding.get("location") or "Site not specified"
        blocks.append(
            f'<div class="lm-finding">'
            f'<div class="lm-finding-h">{severity_chip(finding.get("severity"))}'
            f'<span class="lm-loc">{location}</span>{conf_html}</div>'
            f'<div class="lm-body">{finding.get("text", "")}</div>'
            f"</div>"
        )
    return "".join(blocks)


def _body_or_none(value, fallback: str) -> str:
    """Report body text, or an italicised note when the section is empty."""
    if value:
        return f'<div class="lm-body">{value}</div>'
    return f'<div class="lm-none">{fallback}</div>'


def render_report_document(report: dict):
    """Render a report in conventional diagnostic-radiology order."""
    metadata = report.get("metadata", {})
    modality = metadata.get("modality", "--")
    region = metadata.get("anatomical_region") or "unknown"

    parts = [
        '<div class="lm-doc">',
        meta_strip([
            ("Study ID", metadata.get("study_id", "--")),
            ("Modality", MODALITY_LABELS.get(modality, modality)),
            ("Region", region_label(region)),
            ("Generated", fmt_timestamp(report.get("generated_at"))),
            ("Status", status_chip(report.get("status"))),
        ]),
        '<div class="lm-sec">Clinical Indication</div>',
        _body_or_none(report.get("clinical_indication"), "Not provided."),
        '<div class="lm-sec">Technique</div>',
        _body_or_none(report.get("technique"), "Not recorded."),
        '<div class="lm-sec">Comparison</div>',
        '<div class="lm-none">None available. Prior studies are not retrieved '
        "by this system.</div>",
        '<div class="lm-sec">Findings</div>',
        render_findings(report.get("findings")),
        '<div class="lm-sec">Impression</div>',
        _body_or_none(report.get("impression"), "Not generated."),
        "</div>",
    ]

    st.markdown("".join(parts), unsafe_allow_html=True)


def render_qa_panel(report: dict):
    """Verification and coding status, stated plainly."""
    metadata = report.get("metadata", {})
    verification = metadata.get("verification_status")
    icd = report.get("icd_codes") or []
    cpt = report.get("cpt_codes") or []

    rows = []
    if verification:
        verified = verification.get("is_verified")
        label, colour = (
            ("Verified", "#3FB97F") if verified else ("Not verified", "#E0B341")
        )
        rows.append(("Image-support check", chip(label, colour)))
        rows.append(
            ("Model self-reported confidence",
             f'<span class="lm-qa-v">{verification.get("confidence", 0):.0%}</span>')
        )
        rows.append(
            ("Unsupported-claim rate",
             f'<span class="lm-qa-v">{verification.get("hallucination_score", 0):.0%}</span>')
        )
    else:
        rows.append(("Image-support check", chip("Not performed", "#8B97A8")))

    rows.append((
        "ICD-10 (diagnosis)",
        f'<span class="lm-qa-v">{", ".join(icd)}</span>' if icd
        else chip("Not performed", "#8B97A8"),
    ))
    rows.append((
        "CPT (procedure)",
        f'<span class="lm-qa-v">{", ".join(cpt)}</span>' if cpt
        else chip("None", "#8B97A8"),
    ))
    rows.append((
        "Processing time",
        f'<span class="lm-qa-v">{metadata.get("processing_time_ms", 0) / 1000:.1f} s</span>',
    ))

    body = "".join(
        f'<div class="lm-qa-row"><span class="lm-qa-k">{k}</span><span>{v}</span></div>'
        for k, v in rows
    )
    st.markdown(f'<div class="lm-qa">{body}</div>', unsafe_allow_html=True)

    claims = (verification or {}).get("unsupported_claims") or []
    if claims:
        st.markdown("")
        st.warning(
            "Statements the quality check could not support from the image:\n\n"
            + "\n".join(f"- {claim}" for claim in claims)
        )

    # Says why the CPT row reads as it does. Without it, an empty code field
    # looks like "nothing to bill" instead of "the exam detail that picks the
    # code was not recorded", and a populated one looks already validated.
    coding_note = report.get("coding_note")
    if coding_note:
        st.caption(f"CPT: {coding_note}")
    if not icd:
        st.caption(f"ICD-10: {ICD_NOT_PERFORMED}")

    st.caption(
        "Confidence figures are the model's own estimates, not measurements "
        "against a validated reference standard."
    )


# --------------------------------------------------------------------------
# Session state
# --------------------------------------------------------------------------

st.session_state.setdefault("radiologist_name", "")
# The most recent generation, kept only so the New study tab can show its
# result after the rerun. The worklist itself comes from the API.
st.session_state.setdefault("last_report", None)
st.session_state.setdefault("selected_study", None)

worklist_ok, worklist_payload = fetch_worklist()
summaries = worklist_payload if worklist_ok else []
worklist_error = None if worklist_ok else str(worklist_payload)


# --------------------------------------------------------------------------
# Sidebar
# --------------------------------------------------------------------------

with st.sidebar:
    st.markdown(
        """
<div style="display:flex;align-items:center;gap:.6rem;padding:.2rem 0 1rem 0">
  <svg width="30" height="30" viewBox="0 0 32 32" fill="none">
    <rect width="32" height="32" rx="7" fill="#4C8DFF" fill-opacity="0.13"/>
    <circle cx="16" cy="16" r="8.5" stroke="#4C8DFF" stroke-width="1.6"/>
    <path d="M16 7.5v17M7.5 16h17" stroke="#4C8DFF" stroke-width="1.2"
          stroke-opacity="0.55"/>
    <circle cx="16" cy="16" r="2.6" fill="#4C8DFF"/>
  </svg>
  <div style="line-height:1.2">
    <div style="font-weight:650;font-size:.95rem">LuminaMed AI</div>
    <div style="font-size:.7rem;color:#8B97A8;letter-spacing:.06em">
      RADIOLOGIST PORTAL</div>
  </div>
</div>
""",
        unsafe_allow_html=True,
    )

    st.divider()
    st.markdown("###### Worklist")

    if worklist_ok:
        finalised_count = sum(1 for r in summaries if r.get("status") == "finalised")
        col_a, col_b = st.columns(2)
        col_a.metric("Studies", len(summaries))
        col_b.metric("Finalised", finalised_count)
        st.caption("Stored on the API. Reports persist across sessions.")
    else:
        st.caption(f":orange[Worklist unavailable. {worklist_error}]")

    if st.button("Refresh", use_container_width=True):
        st.rerun()

    st.divider()
    st.markdown("###### Reporting radiologist")
    # Let the widget own the value via `key`. Assigning a widget's return value
    # back into st.session_state while the widget itself is unkeyed makes
    # Streamlit raise KeyError on its own internal widget id ("...-None") when
    # it rebuilds filtered_state. The default is seeded by the setdefault above.
    st.text_input(
        "Name and credentials",
        key="radiologist_name",
        placeholder="Dr A. Mensah, FRCPC",
        label_visibility="collapsed",
    )
    st.caption(
        "Recorded on the attestation and on every edit in the audit trail."
    )

    st.divider()
    st.markdown("###### Connection")
    st.caption(f"Endpoint · {API_BASE_URL.replace('https://', '')}")
    st.caption(f"Timeout · {REQUEST_TIMEOUT_SECONDS}s")
    st.caption(
        "Authentication · " + ("key configured" if API_KEY else "no key set")
    )
    if not API_KEY:
        st.caption(":orange[Set LUMINAMED_API_KEY to reach the API.]")

    st.divider()
    st.caption(f"Version {APP_VERSION}")


# --------------------------------------------------------------------------
# Masthead
# --------------------------------------------------------------------------

st.markdown(
    '<div class="lm-masthead"><span class="lm-title">Radiologist Portal</span>'
    '<span class="lm-sub">AI-assisted preliminary reporting</span></div>',
    unsafe_allow_html=True,
)

st.markdown(
    '<div class="lm-banner"><b>Research use only — not for diagnostic use.</b> '
    "Every report produced here is preliminary and unvalidated. It must be read "
    "against the source images and signed by a qualified radiologist before it "
    "informs any clinical decision.</div>",
    unsafe_allow_html=True,
)

tab_new, tab_worklist, tab_quality = st.tabs(
    ["New study", "Worklist", "Quality"]
)


# --------------------------------------------------------------------------
# New study
# --------------------------------------------------------------------------

with tab_new:
    col_intake, col_preview = st.columns([1, 1], gap="large")

    with col_intake:
        st.markdown("###### Study details")

        selected_modality = st.selectbox(
            "Modality",
            MODALITIES,
            format_func=lambda m: MODALITY_LABELS[m],
            key="modality_select",
        )

        # Region and exam detail are what a procedure code is chosen by. They
        # are not inferred from the image: a CPT code describes the exam that
        # was performed, so it has to be recorded, not guessed. Leaving either
        # blank yields no code and a note saying so.
        options_ok, options = fetch_coding_options()
        modality_options = (
            (options.get("modalities") or {}).get(selected_modality, {})
            if options_ok and isinstance(options, dict) else {}
        )
        region_choices = list((modality_options.get("regions") or {}).keys())
        detail_prompt = modality_options.get("exam_detail_prompt") or "exam detail"

        selected_region = st.selectbox(
            "Region examined",
            ["unknown"] + region_choices,
            format_func=region_label,
            key="region_select",
            help="Recorded on the report and used to look up the procedure "
                 "code. Not inferred from the image.",
        )

        detail_choices = (
            (modality_options.get("regions") or {}).get(selected_region) or []
        )
        if detail_choices:
            selected_detail = st.selectbox(
                f"Exam detail ({detail_prompt})",
                [""] + detail_choices,
                format_func=lambda d: (
                    "Not recorded" if not d
                    else (options.get("labels") or {}).get(d, d)
                ),
                key="exam_detail_select",
            )
        else:
            selected_detail = ""
            if not options_ok:
                st.caption(
                    "Procedure-code options unavailable: "
                    f"{options}. The report will be generated without a "
                    "procedure code."
                )
            elif selected_region != "unknown":
                st.caption(
                    "No validated procedure code exists for this combination, "
                    "so none will be assigned."
                )

        clinical_hint = st.text_area(
            "Clinical indication",
            placeholder="e.g. 54F, persistent cough and fever for 3 weeks. "
                        "Rule out pneumonia.",
            height=110,
        )
        st.caption(
            "Passed to the model verbatim. Vague or mistyped history degrades "
            "the report."
        )

        uploaded_file = st.file_uploader(
            "Image",
            type=["png", "jpg", "jpeg", "dcm"],
            help="PNG, JPEG or DICOM. Maximum 50 MB.",
        )

        generate_btn = st.button(
            "Generate preliminary report",
            type="primary",
            use_container_width=True,
            disabled=not uploaded_file,
        )

    with col_preview:
        st.markdown("###### Image")
        if uploaded_file:
            try:
                show_image(Image.open(uploaded_file))
                st.caption(
                    f"{uploaded_file.name} · {uploaded_file.size / 1024:.0f} KB"
                )
            except Exception:
                st.markdown(
                    '<div class="lm-empty">No preview available for this file '
                    "type. DICOM is rendered server-side.</div>",
                    unsafe_allow_html=True,
                )
                st.caption(
                    f"{uploaded_file.name} · {uploaded_file.size / 1024:.0f} KB"
                )
        else:
            st.markdown(
                '<div class="lm-empty">No study loaded.</div>',
                unsafe_allow_html=True,
            )

    if generate_btn and uploaded_file:
        status_slot = st.empty()
        status_slot.info(
            f"Running findings, impression and quality check. "
            f"Up to {REQUEST_TIMEOUT_SECONDS}s."
        )

        try:
            uploaded_file.seek(0)
            files = {
                "image": (uploaded_file.name, uploaded_file, uploaded_file.type)
            }
            data = {
                "clinical_hint": clinical_hint or "No clinical context provided",
                "modality": selected_modality,
                "region": selected_region,
                "exam_detail": selected_detail,
            }

            start_time = time.time()
            response = requests.post(
                f"{API_BASE_URL}/v1/report",
                files=files,
                data=data,
                headers=api_headers(),
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            elapsed = time.time() - start_time
            status_slot.empty()

            if response.status_code == 200:
                report_data = response.json()
                report_data["generated_at"] = utc_now_iso()
                report_data["status"] = "draft"
                report_data["elapsed_time"] = elapsed

                # The API writes the report to the store as it generates it;
                # this copy is only what is shown below.
                st.session_state.last_report = report_data
                study_id = (report_data.get("metadata") or {}).get("study_id")
                st.session_state.selected_study = study_id

                st.success(
                    f"Preliminary report generated in {elapsed:.1f}s and saved "
                    f"to the worklist as {study_id or '--'}. Open the Worklist "
                    "tab to review, edit and finalise."
                )
                st.divider()

                doc_col, qa_col = st.columns([2, 1], gap="large")
                with doc_col:
                    render_report_document(report_data)
                with qa_col:
                    st.markdown("###### Automated quality check")
                    render_qa_panel(report_data)

            elif response.status_code == 401:
                status_slot.error(
                    "Not authorised. Set LUMINAMED_API_KEY on this app to one "
                    "of the keys configured as API_KEYS on the API."
                )
            elif response.status_code == 429:
                status_slot.warning("Rate limited. Wait a moment and try again.")
            elif response.status_code in (400, 413, 415, 422):
                try:
                    detail = response.json().get("detail", response.text)
                except ValueError:
                    detail = response.text
                status_slot.error(detail)
            else:
                status_slot.error(
                    f"Request failed ({response.status_code})."
                )

        except requests.exceptions.Timeout:
            status_slot.error(
                f"No response within {REQUEST_TIMEOUT_SECONDS}s. A report runs "
                "three model calls, two of them carrying the image. The usual "
                "causes are provider rate limiting or a very large image. Try a "
                "smaller image, or raise API_TIMEOUT_SECONDS."
            )
        except requests.exceptions.ConnectionError:
            status_slot.error(f"Could not reach the API at {API_BASE_URL}.")
        except Exception as e:  # noqa: BLE001 - surfaced to the operator
            status_slot.error(f"Unexpected error: {e}")


# --------------------------------------------------------------------------
# Worklist
# --------------------------------------------------------------------------

with tab_worklist:
    if not worklist_ok:
        st.error(worklist_error)
        st.caption(
            "Generation may still work; only the stored worklist is "
            "unreachable."
        )
    elif not summaries:
        st.markdown(
            '<div class="lm-empty">The worklist is empty.<br>'
            "Generate a study to add one.</div>",
            unsafe_allow_html=True,
        )
    else:
        table = pd.DataFrame([
            {
                "#": i + 1,
                "Study ID": s.get("study_id", "--"),
                "Modality": MODALITY_LABELS.get(
                    s.get("modality"), s.get("modality", "--")
                ),
                "Findings": s.get("finding_count", 0),
                "Verified": "Yes" if s.get("is_verified") else "No",
                "Edited": "Yes" if s.get("edited_from_ai_draft") else "No",
                "Status": STATUS_META.get(
                    "approved" if s.get("status") == "finalised" else "draft",
                    STATUS_META["draft"],
                )[0],
                "Signed by": s.get("approved_by") or "--",
                "Generated": fmt_timestamp(s.get("created_at")),
            }
            for i, s in enumerate(summaries)
        ])
        st.dataframe(table, use_container_width=True, hide_index=True)

        st.divider()

        study_ids = [s.get("study_id") for s in summaries]
        labels = {
            s.get("study_id"): (
                f"{s.get('study_id', '--')} · "
                f"{STATUS_META.get('approved' if s.get('status') == 'finalised' else 'draft', STATUS_META['draft'])[0]}"
            )
            for s in summaries
        }

        # Keeps the open study selected across the rerun that follows a save.
        default_index = 0
        if st.session_state.selected_study in study_ids:
            default_index = study_ids.index(st.session_state.selected_study)

        selected_id = st.selectbox(
            "Open study",
            study_ids,
            index=default_index,
            format_func=lambda sid: labels.get(sid, str(sid)),
        )
        st.session_state.selected_study = selected_id

        detail_ok, detail = fetch_report(selected_id)

        if not detail_ok:
            st.error(str(detail))
        else:
            report = stored_to_report(detail)
            is_final = report.get("status") == "approved"
            radiologist = st.session_state.radiologist_name.strip()

            doc_col, side_col = st.columns([2, 1], gap="large")

            with doc_col:
                render_report_document(report)

            with side_col:
                st.markdown("###### Automated quality check")
                render_qa_panel(report)

                st.markdown("")
                st.download_button(
                    "Download report (text)",
                    data=report_to_text(report),
                    file_name=f"{selected_id}.txt",
                    mime="text/plain",
                    use_container_width=True,
                )
                st.download_button(
                    "Download report (JSON)",
                    data=json.dumps(report, indent=2),
                    file_name=f"{selected_id}.json",
                    mime="application/json",
                    use_container_width=True,
                )

            st.divider()

            if is_final:
                st.markdown(
                    f'<div class="lm-attest"><b>Finalised.</b><br>'
                    f'Reviewed and approved by {report.get("approved_by", "--")} '
                    f'on {fmt_timestamp(report.get("approved_at"))}.<br>'
                    f'This report is now read-only.</div>',
                    unsafe_allow_html=True,
                )
            else:
                st.markdown("###### Edit report")

                findings = report.get("findings") or []
                findings_df = pd.DataFrame([
                    {
                        "Severity": str(f.get("severity", "unknown")).lower(),
                        "Location": f.get("location") or "",
                        "Finding": f.get("text", ""),
                        "Confidence": float(f.get("confidence") or 0.0),
                    }
                    for f in findings
                ]) if findings else pd.DataFrame(
                    columns=["Severity", "Location", "Finding", "Confidence"]
                )

                # A data editor rather than a single text box: the previous
                # version bound only findings[0], so any additional finding was
                # invisible here and silently dropped when the report was saved.
                edited_df = st.data_editor(
                    findings_df,
                    num_rows="dynamic",
                    use_container_width=True,
                    key=f"findings_editor_{selected_id}",
                    column_config={
                        "Severity": st.column_config.SelectboxColumn(
                            "Severity", options=list(SEVERITY_META), width="small"
                        ),
                        "Location": st.column_config.TextColumn(
                            "Location", width="medium"
                        ),
                        "Finding": st.column_config.TextColumn(
                            "Finding", width="large"
                        ),
                        "Confidence": st.column_config.NumberColumn(
                            "Conf.", min_value=0.0, max_value=1.0,
                            step=0.01, format="%.2f", width="small",
                        ),
                    },
                )

                edited_impression = st.text_area(
                    "Impression",
                    value=report.get("impression", ""),
                    height=130,
                    key=f"impression_{selected_id}",
                )

                edited_findings = [
                    {
                        "text": _clean_text(row["Finding"]),
                        "location": _clean_text(row["Location"]) or None,
                        "severity": (
                            str(row["Severity"]).lower()
                            if str(row["Severity"]).lower() in SEVERITY_META
                            else "unknown"
                        ),
                        # Rows added in the editor arrive with NaN, which is not
                        # valid JSON and would be rejected by the API.
                        "confidence": _clean_confidence(row["Confidence"]),
                        "supported_by_image": False,  # edited by a human
                    }
                    for _, row in edited_df.iterrows()
                    if _clean_text(row["Finding"])
                ]

                action_save, action_final = st.columns([1, 1])

                # Every write is attributed. Without a name there is nothing to
                # record in the audit trail, so both actions are held back.
                if action_save.button(
                    "Save changes",
                    use_container_width=True,
                    disabled=not radiologist,
                    key=f"save_{selected_id}",
                ):
                    ok, result = save_report(
                        selected_id, radiologist, edited_findings,
                        edited_impression,
                    )
                    if ok:
                        st.success("Saved to the worklist.")
                        st.rerun()
                    else:
                        st.error(str(result))

                if action_final.button(
                    "Finalise report",
                    type="primary",
                    use_container_width=True,
                    disabled=not radiologist,
                    key=f"final_{selected_id}",
                ):
                    # Saved first: finalising locks the report, so an unsaved
                    # edit left in the boxes would be lost silently.
                    ok, result = save_report(
                        selected_id, radiologist, edited_findings,
                        edited_impression,
                    )
                    if ok:
                        ok, result = finalise_report(selected_id, radiologist)
                    if ok:
                        st.success(f"Finalised by {radiologist}.")
                        st.rerun()
                    else:
                        st.error(str(result))

                if not radiologist:
                    st.caption(
                        ":orange[Enter your name in the sidebar to edit or "
                        "finalise a report.]"
                    )
                else:
                    st.caption(
                        f"Edits are recorded against **{radiologist}**. "
                        "Finalising signs the report and makes it read-only; "
                        "the model's original draft is kept alongside it."
                    )

            if report.get("edited_from_ai_draft"):
                with st.expander("Model's original draft"):
                    draft = report.get("ai_draft") or {}
                    st.markdown("**Impression as generated**")
                    st.markdown(
                        _body_or_none(draft.get("impression"), "Not recorded."),
                        unsafe_allow_html=True,
                    )
                    st.markdown("**Findings as generated**")
                    st.markdown(
                        render_findings(draft.get("findings")),
                        unsafe_allow_html=True,
                    )

            with st.expander("Audit trail"):
                audit_ok, events = fetch_audit(selected_id)
                if not audit_ok:
                    st.caption(str(events))
                else:
                    st.dataframe(
                        pd.DataFrame([
                            {
                                "When": fmt_timestamp(e.get("created_at")),
                                "Event": str(e.get("event_type", "")).title(),
                                "By": e.get("actor") or "System",
                                "Detail": audit_detail(e.get("detail")),
                            }
                            for e in events
                        ]),
                        use_container_width=True,
                        hide_index=True,
                    )


# --------------------------------------------------------------------------
# Quality
# --------------------------------------------------------------------------

with tab_quality:
    if not worklist_ok:
        st.error(worklist_error)
    elif not summaries:
        st.markdown(
            '<div class="lm-empty">No data yet. Generate a study to see '
            "quality metrics.</div>",
            unsafe_allow_html=True,
        )
    else:
        # Counted from what each stored report actually carries. An earlier
        # version substituted 0.92 / 0.08 whenever a report had no verification
        # block, which charted constants as if they were measurements.
        verified = unverified = not_run = 0
        confidences = []
        for s in summaries:
            if s.get("is_verified") is None:
                not_run += 1
            elif s.get("is_verified"):
                verified += 1
            else:
                unverified += 1
            confidence = s.get("verification_confidence")
            if isinstance(confidence, (int, float)):
                confidences.append(confidence)

        total = len(summaries)
        finalised = sum(1 for s in summaries if s.get("status") == "finalised")
        edited = sum(1 for s in summaries if s.get("edited_from_ai_draft"))
        times = [s.get("processing_time_ms", 0) / 1000 for s in summaries]

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Studies", total)
        c2.metric("Finalised", f"{finalised}/{total}")
        c3.metric("Passed image check", f"{verified}/{total}")
        # The oversight figure that matters: how often a reader changed what
        # the model wrote before putting their name on it.
        c4.metric("Edited before signing", f"{edited}/{total}")

        st.divider()

        # Counts are rendered as ordered rows rather than bar charts: the
        # built-in charts sort categories alphabetically, which put severity in
        # the order Moderate, Normal, Severe. Severity has to read in clinical
        # order to be scannable.
        col_left, col_right = st.columns(2, gap="large")

        with col_left:
            st.markdown("###### Quality check outcome")
            outcomes = [
                ("Passed image-support check", verified, "#3FB97F"),
                ("Not verified", unverified, "#E0B341"),
                ("Check not run", not_run, "#8B97A8"),
            ]
            st.markdown(
                '<div class="lm-qa">' + "".join(
                    f'<div class="lm-qa-row"><span>{chip(label, colour)}</span>'
                    f'<span class="lm-qa-v">{count}</span></div>'
                    for label, count, colour in outcomes
                ) + "</div>",
                unsafe_allow_html=True,
            )
            median_time = pd.Series(times).median() if times else None
            median_label = f"{median_time:.1f}s" if median_time is not None else "--"
            st.caption(f"Median generation time · {median_label}")

        with col_right:
            st.markdown("###### Findings by severity")
            totals: dict = {}
            for s in summaries:
                for key, count in (s.get("severity_counts") or {}).items():
                    totals[key] = totals.get(key, 0) + int(count)
            rows = [
                (SEVERITY_META[key][0], totals[key], SEVERITY_META[key][1])
                for key in SEVERITY_META if totals.get(key)
            ]
            if rows:
                st.markdown(
                    '<div class="lm-qa">' + "".join(
                        f'<div class="lm-qa-row"><span>{chip(label, colour)}</span>'
                        f'<span class="lm-qa-v">{count}</span></div>'
                        for label, count, colour in rows
                    ) + "</div>",
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    '<div class="lm-empty">No findings recorded.</div>',
                    unsafe_allow_html=True,
                )

        st.divider()
        st.markdown("###### Study detail")
        st.dataframe(
            pd.DataFrame([
                {
                    "Study ID": s.get("study_id", "--"),
                    "Modality": s.get("modality", "--"),
                    "Findings": s.get("finding_count", 0),
                    "Verified": (
                        "--" if s.get("is_verified") is None
                        else ("Yes" if s.get("is_verified") else "No")
                    ),
                    "Confidence": (
                        f"{s['verification_confidence']:.0%}"
                        if isinstance(s.get("verification_confidence"), (int, float))
                        else "--"
                    ),
                    "Time (s)": round(s.get("processing_time_ms", 0) / 1000, 1),
                    "Edited": "Yes" if s.get("edited_from_ai_draft") else "No",
                    "Status": STATUS_META.get(
                        "approved" if s.get("status") == "finalised" else "draft",
                        STATUS_META["draft"],
                    )[0],
                }
                for s in summaries
            ]),
            use_container_width=True,
            hide_index=True,
        )

        if confidences:
            st.caption(
                "Confidence is the model's own estimate of its verification, "
                "not accuracy measured against a reference standard. These "
                "figures describe the stored worklist only and are not a "
                "benchmark."
            )
