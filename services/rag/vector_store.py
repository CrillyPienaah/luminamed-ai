"""Qdrant vector store client."""
from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance, FieldCondition, Filter, MatchValue, PointStruct, VectorParams,
)
from typing import List, Dict, Optional
import uuid

from apps.api.app.config import get_settings
from services.rag.embeddings import get_embedder


settings = get_settings()

# Below this cosine similarity a passage is not about the query. The knowledge
# base is small and narrow, so an unfiltered nearest-neighbour lookup always
# returns something: without a floor, a brain MRI retrieves chest-radiograph
# passages and they are handed to the model as "Medical Reference".
#
# Calibrated against the ten loaded passages with all-MiniLM-L6-v2 as served by
# fastembed. Best score for a matching indication: 0.40 (pneumonia), 0.66
# (pneumothorax), 0.40 (pulmonary oedema). Best score for an indication the base
# does not cover: 0.26 (intracranial haemorrhage), 0.24 (renal calculus), 0.28
# (meniscal tear), and 0.23 for the empty "No clinical context provided"
# default. 0.35 sits in the gap, and the separation is asserted in
# tests/unit/test_rag.py. Re-measure if the knowledge base or the model change.
#
# These figures are within 0.01 of the same measurement taken through
# sentence-transformers, which is why swapping to the ONNX runtime did not move
# the threshold.
DEFAULT_SCORE_THRESHOLD = 0.35


def retrieval_enabled() -> bool:
    """True when a Qdrant endpoint is actually configured.

    Callers must check this before constructing the store. Without it the
    client falls back to a default host that does not exist in a deployed
    container, so every report pays a failed connection and is then generated
    ungrounded -- with nothing in the logs to distinguish that from retrieval
    working, because the caller swallows the error.
    """
    return bool(settings.qdrant_url and settings.qdrant_url.strip())


class MedicalKnowledgeStore:
    """Vector store for medical knowledge."""

    def __init__(self):
        if not retrieval_enabled():
            raise RuntimeError(
                "QDRANT_URL is not set, so retrieval is disabled. Check "
                "retrieval_enabled() before constructing this store."
            )
        # The API key was configurable but never passed, so a managed Qdrant
        # Cloud instance rejected every request.
        self.client = QdrantClient(
            url=settings.qdrant_url,
            api_key=settings.qdrant_api_key or None,
        )
        self.collection_name = settings.qdrant_collection
        self.embedder = get_embedder()
        self._ensure_collection()
    
    def _ensure_collection(self):
        """Create collection if it doesn't exist."""
        collections = self.client.get_collections().collections
        collection_names = [c.name for c in collections]
        
        if self.collection_name not in collection_names:
            self.client.create_collection(
                collection_name=self.collection_name,
                vectors_config=VectorParams(
                    size=self.embedder.dimension,
                    distance=Distance.COSINE
                )
            )
            print(f"✅ Created collection: {self.collection_name}")
    
    def add_knowledge(
        self,
        text: str,
        metadata: Dict,
        doc_id: Optional[str] = None
    ) -> str:
        """Add a knowledge document."""
        if doc_id is None:
            doc_id = str(uuid.uuid4())
        
        embedding = self.embedder.embed_text(text)
        
        point = PointStruct(
            id=doc_id,
            vector=embedding,
            payload={
                "text": text,
                **metadata
            }
        )
        
        self.client.upsert(
            collection_name=self.collection_name,
            points=[point]
        )
        
        return doc_id
    
    def search(
        self,
        query: str,
        limit: int = 3,
        score_threshold: float = DEFAULT_SCORE_THRESHOLD,
        modality: Optional[str] = None,
    ) -> List[Dict]:
        """Search for relevant knowledge.

        Args:
            modality: restrict results to passages recorded against this
                modality. The knowledge base is currently chest radiography
                only, so without this a CT or MR study retrieves radiograph
                guidance that does not apply to it.
        """
        query_embedding = self.embedder.embed_text(query)

        query_filter = None
        if modality:
            query_filter = Filter(must=[
                FieldCondition(
                    key="modality", match=MatchValue(value=modality.lower())
                )
            ])

        results = self.client.query_points(
            collection_name=self.collection_name,
            query=query_embedding,
            limit=limit,
            score_threshold=score_threshold,
            query_filter=query_filter,
        )

        # results is a QueryResponse object with .points attribute
        return [
            {
                "text": hit.payload["text"],
                "score": hit.score,
                **{k: v for k, v in hit.payload.items() if k != "text"}
            }
            for hit in results.points
        ]
    
    def count(self) -> int:
        """Get total number of documents."""
        return self.client.count(collection_name=self.collection_name).count


# Singleton
_store = None

def get_knowledge_store() -> MedicalKnowledgeStore:
    """Get knowledge store instance (cached)."""
    global _store
    if _store is None:
        _store = MedicalKnowledgeStore()
    return _store