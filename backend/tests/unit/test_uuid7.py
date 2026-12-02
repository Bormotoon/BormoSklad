"""Unit tests for monotonic RFC 9562 UUIDv7 generator."""

from __future__ import annotations

import itertools
import uuid

import pytest

from bormosklad.core.uuid7 import uuid7


@pytest.mark.unit
def test_uuid7_version_and_variant() -> None:
    u = uuid7()
    assert u.version == 7
    assert u.variant == uuid.RFC_4122


@pytest.mark.unit
def test_uuid7_strictly_monotonic_in_burst() -> None:
    batch = [uuid7() for _ in range(5000)]
    for prev, curr in itertools.pairwise(batch):
        assert prev < curr
        assert curr.version == 7
        assert curr.variant == uuid.RFC_4122
