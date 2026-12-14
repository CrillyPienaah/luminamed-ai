"""Embedding model for semantic search over the radiology knowledge base.

Backed by fastembed, which runs the same ``all-MiniLM-L6-v2`` weights through
ONNX Runtime. The previous implementation used sentence-transformers, which
pulls in PyTorch: roughly 250 MB installed for the CPU build and about 2.5 GB
for the default Linux wheel, to embed ten sentences and a one-line clinical
indication per study. ONNX Runtime does the same work in a fraction of that,
which keeps the container small enough to deploy comfortably.

The vectors are interchangeable with the sentence-transformers ones in
practice -- same model, same 384 dimensions, cosine scores within about 0.01 --
but fastembed returns them L2-normalised. That makes no difference to Qdrant,
which normalises internally for COSINE distance.
"""
import os
from typing import List, Optional

from fastembed import TextEmbedding

DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


class MedicalEmbedder:
    """Embedding model for medical text."""

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL,
        cache_dir: Optional[str] = None,
    ):
        """Initialise the embedder.

        Args:
            cache_dir: where the ONNX weights are kept. Defaults to
                ``FASTEMBED_CACHE_DIR`` if set. On a container with an
                ephemeral filesystem the weights are re-downloaded on every
                cold start unless this points at a mounted volume.
        """
        self.model_name = model_name
        self.model = TextEmbedding(
            model_name=model_name,
            cache_dir=cache_dir or os.getenv("FASTEMBED_CACHE_DIR") or None,
        )
        self.dimension = self._lookup_dimension(model_name)

    @staticmethod
    def _lookup_dimension(model_name: str) -> int:
        """Read the vector width from fastembed's model registry.

        Taken from metadata rather than by embedding a throwaway string, so
        constructing an embedder costs no inference.
        """
        for description in TextEmbedding.list_supported_models():
            if description["model"] == model_name:
                return int(description["dim"])
        raise ValueError(
            f"{model_name} is not a model fastembed supports. "
            f"Call TextEmbedding.list_supported_models() to see the options."
        )

    def embed_text(self, text: str) -> List[float]:
        """Embed a single string."""
        return self.embed_batch([text])[0]

    def embed_batch(self, texts: List[str]) -> List[List[float]]:
        """Embed several strings.

        fastembed yields vectors lazily, so the generator is drained here --
        callers expect a list they can index and measure.
        """
        return [vector.tolist() for vector in self.model.embed(texts)]


# Singleton
_embedder: Optional[MedicalEmbedder] = None


def get_embedder() -> MedicalEmbedder:
    """Get the embedder instance (cached)."""
    global _embedder
    if _embedder is None:
        _embedder = MedicalEmbedder()
    return _embedder
