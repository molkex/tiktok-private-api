"""Generic protobuf wire encoder (OS-agnostic)."""
from __future__ import annotations

from .protobuf import ProtoBuf, ProtoField, ProtoFieldType, ProtoReader, ProtoWriter

__all__ = ["ProtoBuf", "ProtoField", "ProtoFieldType", "ProtoReader", "ProtoWriter"]
