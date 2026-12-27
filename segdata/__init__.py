"""SegData: incremental document ingestion and segmented archives."""
__version__ = "0.3.0"
from .engine import Ingestor, verify_archive, recover, export_active_jsonl

__all__ = ["Ingestor", "verify_archive", "recover", "export_active_jsonl", "__version__"]
