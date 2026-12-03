"""Segmentation: cut transcripts into 3-15 minute standalone segments (task 5)."""

from podtok_ingest.segment.boundaries import CutParams
from podtok_ingest.segment.context import get_checker
from podtok_ingest.segment.pipeline import SegmentationResult, segment_words

__all__ = ["CutParams", "SegmentationResult", "get_checker", "segment_words"]
