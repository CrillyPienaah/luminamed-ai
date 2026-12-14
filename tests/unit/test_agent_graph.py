"""Tests for the report generation graph.

These lock in the safety-critical behaviour: when the model's output cannot be
parsed, or verification does not run, the system must not fall back to
reporting a normal, verified study.
"""
import pytest

from services.inference import agent_graph
from services.inference.agent_graph import (
    _coerce_confidence,
    _parse_json_response,
    _sniff_mime,
    create_report_graph,
)


class FakeResponse:
    def __init__(self, content):
        self.content = content


class FakeLLM:
    """Returns scripted responses in order, one per invoke() call."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def invoke(self, messages):
        self.calls.append(messages)
        if not self._responses:
            return FakeResponse("")
        return FakeResponse(self._responses.pop(0))


@pytest.fixture
def build_graph(monkeypatch):
    """Compile the real graph against a scripted LLM."""

    def _build(findings_response, verification_response, impression="Impression."):
        llm = FakeLLM([findings_response, impression, verification_response])
        monkeypatch.setattr(agent_graph, "ChatGoogleGenerativeAI", lambda **kw: llm)
        return create_report_graph(), llm

    return _build


def _state(**overrides):
    state = {
        "messages": [],
        "study_id": "study_test",
        "image_base64": "",
        "clinical_hint": "Cough and fever",
        "modality": "xray",
        "findings": [],
        "impression": "",
        "codes": {},
        "verification": {},
    }
    state.update(overrides)
    return state


# --- JSON parsing ---------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ('{"a": 1}', {"a": 1}),
    ('```json\n{"a": 1}\n```', {"a": 1}),
    ('```\n{"a": 1}\n```', {"a": 1}),
    ('Here you go:\n{"a": 1}\nHope that helps.', {"a": 1}),
    ('[{"a": 1}]', [{"a": 1}]),
])
def test_parse_json_response_extracts_payload(raw, expected):
    assert _parse_json_response(raw) == expected


@pytest.mark.parametrize("raw", ["not json at all", "", None, 42, "{broken"])
def test_parse_json_response_returns_none_on_failure(raw):
    assert _parse_json_response(raw) is None


@pytest.mark.parametrize("value,expected", [
    (0.5, 0.5), ("0.75", 0.75), (2.0, 1.0), (-1.0, 0.0),
    (None, 0.0), ("abc", 0.0), ({}, 0.0),
])
def test_coerce_confidence_clamps(value, expected):
    assert _coerce_confidence(value) == expected


def test_sniff_mime_detects_jpeg_and_png():
    import base64
    jpeg = base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x00" * 32).decode()
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode()
    assert _sniff_mime(jpeg) == "image/jpeg"
    assert _sniff_mime(png) == "image/png"
    assert _sniff_mime("!!!not base64!!!") == "image/png"


# --- Findings -------------------------------------------------------------

def test_findings_preserve_model_assigned_severity(build_graph):
    """Severity must come from the model, not a hardcoded 'normal'."""
    graph, _ = build_graph(
        findings_response="""{"findings": [
            {"text": "Large left pleural effusion", "location": "left hemithorax",
             "severity": "severe", "confidence": 0.91},
            {"text": "Mild cardiomegaly", "location": "cardiac silhouette",
             "severity": "mild", "confidence": 0.7}
        ]}""",
        verification_response='{"is_verified": true, "confidence": 0.8, '
                              '"hallucination_score": 0.0, "unsupported_claims": []}',
    )

    result = graph.invoke(_state())

    assert len(result["findings"]) == 2
    assert result["findings"][0]["severity"] == "severe"
    assert result["findings"][0]["confidence"] == 0.91
    assert result["findings"][0]["location"] == "left hemithorax"
    assert result["findings"][1]["severity"] == "mild"
    assert [f["severity"] for f in result["findings"]] != ["normal", "normal"]


def test_unparseable_findings_are_unknown_not_normal(build_graph):
    """A parse failure must never be reported as a normal study."""
    graph, _ = build_graph(
        findings_response="The lungs show something concerning but I won't use JSON.",
        verification_response="also not json",
    )

    result = graph.invoke(_state())

    finding = result["findings"][0]
    assert finding["severity"] == "unknown"
    assert finding["severity"] != "normal"
    assert finding["confidence"] == 0.0
    assert finding["supported_by_image"] is False


def test_unrecognised_severity_is_downgraded_to_unknown(build_graph):
    graph, _ = build_graph(
        findings_response='{"findings": [{"text": "x", "severity": "catastrophic", '
                          '"confidence": 0.5}]}',
        verification_response='{"is_verified": true, "confidence": 0.9, '
                              '"hallucination_score": 0.0, "unsupported_claims": []}',
    )
    result = graph.invoke(_state())
    assert result["findings"][0]["severity"] == "unknown"


# --- Verification ---------------------------------------------------------

def test_verification_reflects_model_output(build_graph):
    graph, _ = build_graph(
        findings_response='{"findings": [{"text": "x", "severity": "mild", '
                          '"confidence": 0.6}]}',
        verification_response='{"is_verified": false, "confidence": 0.55, '
                              '"hallucination_score": 0.4, '
                              '"unsupported_claims": ["x is not visible"]}',
    )

    result = graph.invoke(_state())

    assert result["verification"]["is_verified"] is False
    assert result["verification"]["confidence"] == 0.55
    assert result["verification"]["hallucination_score"] == 0.4
    assert result["verification"]["unsupported_claims"] == ["x is not visible"]


def test_verification_never_returns_the_old_hardcoded_constants(build_graph):
    """0.92 / 0.08 were literals presented as measured metrics."""
    graph, _ = build_graph(
        findings_response="unparseable",
        verification_response="unparseable",
    )

    verification = graph.invoke(_state())["verification"]

    assert (verification["confidence"], verification["hallucination_score"]) != (0.92, 0.08)
    assert verification["is_verified"] is False


def test_unsupported_claims_force_unverified(build_graph):
    """A model claiming is_verified=true while listing gaps must not pass."""
    graph, _ = build_graph(
        findings_response='{"findings": [{"text": "x", "severity": "mild", '
                          '"confidence": 0.6}]}',
        verification_response='{"is_verified": true, "confidence": 0.9, '
                              '"hallucination_score": 0.3, '
                              '"unsupported_claims": ["not visible"]}',
    )
    assert graph.invoke(_state())["verification"]["is_verified"] is False


def test_disabled_verification_reports_unverified(build_graph, monkeypatch):
    """Skipping the check must not be recorded as passing it."""
    monkeypatch.setattr(agent_graph.settings, "enable_verification", False)
    graph, _ = build_graph(
        findings_response='{"findings": [{"text": "x", "severity": "normal", '
                          '"confidence": 0.9}]}',
        verification_response="unused",
    )

    verification = graph.invoke(_state())["verification"]

    assert verification["is_verified"] is False
    assert verification["confidence"] == 0.0
    assert verification["unsupported_claims"]


# --- Coding ---------------------------------------------------------------

def test_coding_agent_emits_no_fabricated_codes(build_graph):
    """R91.8 / 71046 were returned for every study, including MRI."""
    graph, _ = build_graph(
        findings_response='{"findings": [{"text": "x", "severity": "normal", '
                          '"confidence": 0.9}]}',
        verification_response='{"is_verified": true, "confidence": 0.9, '
                              '"hallucination_score": 0.0, "unsupported_claims": []}',
    )

    codes = graph.invoke(_state(modality="mri"))["codes"]

    assert codes["icd_codes"] == []
    assert codes["cpt_codes"] == []
