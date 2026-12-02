"""Shared protocols decoupling domain orchestration from native Rust implementations.

Zero-friction rule (Section 3.2): domain modules depend on these protocols, allowing
seamless switching or testing between pure-Python reference engines and `bormosklad_core` (Rust).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from bormosklad_core import CostLayerInput, LedgerMoveInput, ReplayResult


class CostingEngine(Protocol):
    """Batch-first costing engine protocol (implemented by `bormosklad_core` Rust crate)."""

    def replay_fifo_batch(
        self,
        initial_layers: list[CostLayerInput],
        moves: list[LedgerMoveInput],
    ) -> ReplayResult: ...

    def allocate_overhead_largest_remainder(
        self,
        total_overhead_minor: int,
        weights: list[int],
    ) -> list[int]: ...
