class BormoSkladCostingError(ValueError): ...
class RemapFilterSyntaxError(ValueError): ...

class CostLayerInput:
    layer_seq: int
    receipt_ts_micros: int
    remaining_qty_scaled: int
    unit_cost_minor: int

    def __init__(
        self,
        layer_seq: int,
        receipt_ts_micros: int,
        remaining_qty_scaled: int,
        unit_cost_minor: int,
    ) -> None: ...

class LedgerMoveInput:
    seq_id: int
    moment_micros: int
    direction: int
    qty_scaled: int
    inward_unit_cost_minor: int | None
    is_sales_return: bool

    def __init__(
        self,
        seq_id: int,
        moment_micros: int,
        direction: int,
        qty_scaled: int,
        inward_unit_cost_minor: int | None = None,
        is_sales_return: bool = False,
    ) -> None: ...

class ReplayResult:
    line_costs: list[tuple[int, int, bool]]
    remaining_layers: list[CostLayerInput]
    final_qty_scaled: int
    final_cost_minor: int

class FilterClause:
    field: str
    operator: str
    value: str

def replay_fifo_batch(
    initial_layers: list[CostLayerInput],
    moves: list[LedgerMoveInput],
) -> ReplayResult: ...
def allocate_overhead_largest_remainder(
    total_overhead_minor: int,
    weights: list[int],
) -> list[int]: ...
def parse_remap_filter(raw_filter: str) -> list[FilterClause]: ...
def build_zpl_datamatrix_label(
    title: str,
    gs1_code: str,
    x: int = 30,
    y: int = 30,
) -> str: ...
