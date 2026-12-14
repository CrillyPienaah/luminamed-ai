"""Tests for retrieval grounding.

Two things are under test. First that the embedding dependency is actually
declared -- the embedder's import was absent from requirements.txt, so
retrieval was silently off in every deployment installed from that file.
Second that turning it back on cannot ground a study on passages about a
different modality: the knowledge base is chest radiography only, and an
unfiltered nearest-neighbour lookup always returns something.
"""
import sys
from pathlib import Path

import pytest

from services.inference import agent_graph

REPO_ROOT = Path(__file__).resolve().parents[2]


# --- The dependency is declared ------------------------------------------

def _requirements():
    return (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8-sig")


def _pyproject():
    return (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8-sig")


def test_fastembed_is_in_requirements():
    assert "fastembed==" in _requirements()


def test_fastembed_is_in_pyproject():
    assert "fastembed" in _pyproject()


@pytest.mark.parametrize("manifest", [_requirements, _pyproject])
def test_the_embedder_does_not_drag_in_pytorch(manifest):
    """fastembed exists in this project to keep PyTorch out of the image.
    A stray sentence-transformers or torch pin would quietly put back the
    2.5 GB this swap removed."""
    declared = [
        line.split("#")[0].strip().lower()
        for line in manifest().splitlines()
        if line.split("#")[0].strip()
    ]
    for line in declared:
        assert not line.startswith(("torch==", "torch=", "torch ", 'torch =')), line
        assert "sentence-transformers" not in line, line
    assert "download.pytorch.org" not in manifest()


def test_fastembed_is_importable():
    """Guards against the declaration drifting out of the installed set."""
    pytest.importorskip("fastembed")


# --- Retrieval is scoped to the study's modality --------------------------

class FakeHit:
    def __init__(self, payload, score=0.8):
        self.payload = payload
        self.score = score


class FakeQueryResponse:
    def __init__(self, points):
        self.points = points


class FakeQdrant:
    """Records what the store asked for."""

    def __init__(self, points=None):
        self.points = points or []
        self.queries = []

    def get_collections(self):
        class _C:
            collections = []
        return _C()

    def create_collection(self, **kwargs):
        pass

    def query_points(self, **kwargs):
        self.queries.append(kwargs)
        return FakeQueryResponse(self.points)


class FakeEmbedder:
    dimension = 384

    def embed_text(self, text):
        return [0.0] * self.dimension


@pytest.fixture
def store(monkeypatch):
    """A knowledge store wired to a fake Qdrant and a fake embedder.

    Imported inside the fixture so the module is only loaded when
    qdrant_client is installed.
    """
    qdrant_client = pytest.importorskip("qdrant_client")
    from services.rag import vector_store as vs

    fake = FakeQdrant(points=[
        FakeHit({
            "text": "Pneumonia presents with focal consolidation.",
            "source": "Radiology Atlas",
            "modality": "xray",
        })
    ])
    monkeypatch.setattr(vs, "QdrantClient", lambda **kwargs: fake)
    monkeypatch.setattr(vs, "get_embedder", lambda: FakeEmbedder())
    monkeypatch.setattr(vs, "_store", None)
    return vs.MedicalKnowledgeStore(), fake, vs


def test_search_filters_by_modality(store):
    knowledge, fake, vs = store
    knowledge.search("consolidation", modality="ct")

    query_filter = fake.queries[0]["query_filter"]
    assert query_filter is not None
    [condition] = query_filter.must
    assert condition.key == "modality"
    assert condition.match.value == "ct"


def test_modality_is_matched_case_insensitively(store):
    knowledge, fake, vs = store
    knowledge.search("consolidation", modality="XRay")
    [condition] = fake.queries[0]["query_filter"].must
    assert condition.match.value == "xray"


def test_search_without_a_modality_is_unfiltered(store):
    knowledge, fake, vs = store
    knowledge.search("consolidation")
    assert fake.queries[0]["query_filter"] is None


def test_search_applies_a_real_score_floor_by_default(store):
    """A threshold of 0.0 returns the nearest passages whatever they are,
    which in a single-topic knowledge base means always returning something."""
    knowledge, fake, vs = store
    knowledge.search("consolidation")
    assert fake.queries[0]["score_threshold"] == vs.DEFAULT_SCORE_THRESHOLD
    assert vs.DEFAULT_SCORE_THRESHOLD > 0.0


def test_the_qdrant_api_key_is_passed_through(monkeypatch):
    pytest.importorskip("qdrant_client")
    from apps.api.app.config import get_settings
    from services.rag import vector_store as vs

    captured = {}

    def _client(**kwargs):
        captured.update(kwargs)
        return FakeQdrant()

    monkeypatch.setattr(get_settings(), "qdrant_api_key", "secret-key")
    monkeypatch.setattr(vs, "QdrantClient", _client)
    monkeypatch.setattr(vs, "get_embedder", lambda: FakeEmbedder())
    vs.MedicalKnowledgeStore()

    assert captured["api_key"] == "secret-key"


def test_an_empty_api_key_is_sent_as_none(monkeypatch):
    pytest.importorskip("qdrant_client")
    from apps.api.app.config import get_settings
    from services.rag import vector_store as vs

    captured = {}
    monkeypatch.setattr(get_settings(), "qdrant_api_key", "")
    monkeypatch.setattr(vs, "QdrantClient",
                        lambda **kw: captured.update(kw) or FakeQdrant())
    monkeypatch.setattr(vs, "get_embedder", lambda: FakeEmbedder())
    vs.MedicalKnowledgeStore()

    assert captured["api_key"] is None


# --- The findings agent's use of retrieval --------------------------------

class RecordingStore:
    def __init__(self, results=None, raises=None):
        self.results = results or []
        self.raises = raises
        self.calls = []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        if self.raises:
            raise self.raises
        return self.results


class FakeResponse:
    def __init__(self, content):
        self.content = content


class FakeLLM:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def invoke(self, messages):
        self.calls.append(messages)
        if not self._responses:
            return FakeResponse("")
        return FakeResponse(self._responses.pop(0))


FINDINGS_JSON = (
    '{"findings": [{"text": "Clear lung fields.", "location": "chest", '
    '"severity": "normal", "confidence": 0.9, "supported_by_image": true}]}'
)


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


def _run_findings(monkeypatch, knowledge_store, state, retrieval_on=True):
    """Invoke the graph and return the prompt the findings agent built."""
    llm = FakeLLM([FINDINGS_JSON, "Impression.", '{"is_verified": true}'])
    monkeypatch.setattr(agent_graph, "ChatGoogleGenerativeAI", lambda **kw: llm)

    import types
    module = types.ModuleType("services.rag.vector_store")
    module.get_knowledge_store = lambda: knowledge_store
    # The agent gates retrieval on this, so the stub has to offer the same
    # interface the real module does or the import inside the agent fails.
    module.retrieval_enabled = lambda: retrieval_on
    monkeypatch.setitem(sys.modules, "services.rag.vector_store", module)

    graph = agent_graph.create_report_graph()
    graph.invoke(state)

    first = llm.calls[0][0].content
    if isinstance(first, list):
        return " ".join(
            part.get("text", "") for part in first if isinstance(part, dict)
        )
    return str(first)


def test_the_study_modality_is_passed_to_retrieval(monkeypatch):
    knowledge = RecordingStore()
    _run_findings(monkeypatch, knowledge, _state(modality="mri"))
    assert knowledge.calls[0]["modality"] == "mri"


# --- Retrieval is off unless it is configured ----------------------------

def test_retrieval_is_skipped_entirely_when_no_qdrant_url_is_configured(
    monkeypatch,
):
    """qdrant_url used to default to localhost, which is not a Qdrant on a
    deployed container. Production spent a year paying a failed connection on
    every report and generating ungrounded, with nothing in the logs to
    separate that from retrieval working. With no URL set the agent must not
    reach for the store at all."""
    knowledge = RecordingStore(results=[{
        "text": "Pneumonia presents with focal consolidation.",
        "source": "Radiology Atlas",
    }])
    prompt = _run_findings(monkeypatch, knowledge, _state(), retrieval_on=False)

    assert knowledge.calls == []
    assert "focal consolidation" not in prompt
    assert "Medical Reference" not in prompt


def test_retrieval_enabled_follows_the_configured_url(monkeypatch):
    from services.rag import vector_store

    monkeypatch.setattr(vector_store.settings, "qdrant_url", "")
    assert vector_store.retrieval_enabled() is False

    monkeypatch.setattr(vector_store.settings, "qdrant_url", "   ")
    assert vector_store.retrieval_enabled() is False

    monkeypatch.setattr(
        vector_store.settings, "qdrant_url", "http://qdrant.internal:6333"
    )
    assert vector_store.retrieval_enabled() is True


def test_the_store_refuses_to_construct_without_a_url(monkeypatch):
    """Constructing it anyway would quietly fall back to a default host and
    fail per request instead of failing loudly once."""
    from services.rag import vector_store

    monkeypatch.setattr(vector_store.settings, "qdrant_url", "")
    with pytest.raises(RuntimeError, match="QDRANT_URL"):
        vector_store.MedicalKnowledgeStore()


def test_the_default_config_leaves_retrieval_off(monkeypatch):
    """A localhost default reads like configuration and behaves like an
    outage. The deployment must opt in explicitly.

    Asserted against the class default with _env_file=None: a developer's local
    .env may well point at a Qdrant they actually run, and that must not be
    what decides the default a deployment inherits.
    """
    monkeypatch.delenv("QDRANT_URL", raising=False)
    from apps.api.app.config import Settings

    assert Settings(_env_file=None).qdrant_url == ""


def test_retrieved_passages_reach_the_prompt(monkeypatch):
    knowledge = RecordingStore(results=[{
        "text": "Pneumonia presents with focal consolidation.",
        "source": "Radiology Atlas",
    }])
    prompt = _run_findings(monkeypatch, knowledge, _state())
    assert "focal consolidation" in prompt
    assert "Radiology Atlas" in prompt


def test_a_passage_without_a_source_does_not_crash_the_agent(monkeypatch):
    """The payload key was indexed directly; a passage loaded without a
    source would have raised KeyError and disabled grounding for that study."""
    knowledge = RecordingStore(results=[{"text": "Some guidance."}])
    prompt = _run_findings(monkeypatch, knowledge, _state())
    assert "Some guidance." in prompt
    assert "unattributed" in prompt


def test_no_references_are_claimed_when_retrieval_returns_nothing(monkeypatch):
    knowledge = RecordingStore(results=[])
    prompt = _run_findings(monkeypatch, knowledge, _state())
    assert "Medical Reference" not in prompt
    assert "Medical Knowledge References" not in prompt


def test_a_retrieval_failure_still_produces_a_report(monkeypatch):
    knowledge = RecordingStore(raises=RuntimeError("qdrant unreachable"))
    prompt = _run_findings(monkeypatch, knowledge, _state())
    assert "Medical Reference" not in prompt
    assert "specialist radiologist" in prompt


# --- The embedder itself --------------------------------------------------

def _real_embedder():
    """The real model, or a skip when its weights cannot be reached."""
    pytest.importorskip("fastembed")
    from services.rag.embeddings import MedicalEmbedder

    try:
        return MedicalEmbedder()
    except Exception as e:  # no cached weights and no network
        pytest.skip(f"embedding model unavailable: {e}")


def test_the_dimension_is_read_from_metadata_without_running_the_model():
    """Qdrant's collection is created with this width before anything is
    embedded, so it has to be right without an inference pass."""
    pytest.importorskip("fastembed")
    from services.rag.embeddings import DEFAULT_MODEL, MedicalEmbedder

    assert MedicalEmbedder._lookup_dimension(DEFAULT_MODEL) == 384


def test_an_unsupported_model_name_fails_loudly():
    pytest.importorskip("fastembed")
    from services.rag.embeddings import MedicalEmbedder

    with pytest.raises(ValueError, match="fastembed supports"):
        MedicalEmbedder._lookup_dimension("not-a-real/model")


def test_the_embedder_produces_vectors_of_the_declared_dimension():
    """Runs the real model. Skipped when it is not installed or not cached."""
    embedder = _real_embedder()

    vector = embedder.embed_text("focal consolidation in the right lower lobe")
    assert len(vector) == embedder.dimension == 384
    # Must be plain floats: these go to Qdrant as JSON, and numpy scalars
    # are not serialisable.
    assert all(type(v) is float for v in vector)

    batch = embedder.embed_batch(["pneumothorax", "pleural effusion"])
    assert len(batch) == 2
    assert all(len(v) == embedder.dimension for v in batch)


def test_batch_order_is_preserved():
    """fastembed yields lazily; draining the generator must not reorder."""
    embedder = _real_embedder()
    texts = ["pneumothorax", "cardiomegaly", "pleural effusion"]

    batch = embedder.embed_batch(texts)
    singles = [embedder.embed_text(t) for t in texts]

    for got, expected in zip(batch, singles):
        assert got == pytest.approx(expected, abs=1e-5)


def test_the_score_threshold_separates_covered_from_uncovered_indications():
    """The threshold is the only thing stopping an uncovered indication from
    retrieving chest-radiograph passages, so the separation it relies on is
    asserted rather than assumed."""
    numpy = pytest.importorskip("numpy")

    from services.rag.load_knowledge import RADIOLOGY_KNOWLEDGE
    from services.rag.vector_store import DEFAULT_SCORE_THRESHOLD

    embedder = _real_embedder()

    passages = [
        numpy.array(embedder.embed_text(d["text"])) for d in RADIOLOGY_KNOWLEDGE
    ]

    def best_score(query):
        q = numpy.array(embedder.embed_text(query))
        return max(
            float(q @ p / (numpy.linalg.norm(q) * numpy.linalg.norm(p)))
            for p in passages
        )

    covered = [
        "54F, persistent cough and fever for 3 weeks. Rule out pneumonia.",
        "Sudden onset pleuritic chest pain and breathlessness. Query pneumothorax.",
        "Known heart failure, worsening dyspnoea. Assess for pulmonary oedema.",
    ]
    uncovered = [
        "Headache and confusion. Rule out intracranial haemorrhage.",
        "Right flank pain. Query renal calculus.",
        "Knee pain after a fall. Query meniscal tear.",
        # main.py's default when the radiologist supplies no indication.
        "No clinical context provided",
    ]

    for query in covered:
        assert best_score(query) >= DEFAULT_SCORE_THRESHOLD, query
    for query in uncovered:
        assert best_score(query) < DEFAULT_SCORE_THRESHOLD, query
