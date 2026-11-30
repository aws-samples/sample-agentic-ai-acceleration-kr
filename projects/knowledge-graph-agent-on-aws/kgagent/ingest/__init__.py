"""Bring-your-own-data ingestion: plain CSV files -> Neo4j or Neptune bulk-load files."""

from .neptune_bulk import write_bulk
from .tabular import Dataset, EdgeRecord, NodeRecord, read_dataset

__all__ = ["Dataset", "EdgeRecord", "NodeRecord", "read_dataset", "write_bulk"]
