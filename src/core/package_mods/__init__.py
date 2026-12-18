"""GUI-free readers for game package mods (archive containers that replace packages).

Nothing here writes or extracts package data: containers are only listed.
"""

from .discovery import Container, Discovery, find_containers
from .iostore import MAX_TOC_BYTES, TocIndex, read_toc

__all__ = ["Container", "Discovery", "MAX_TOC_BYTES", "TocIndex", "find_containers", "read_toc"]
