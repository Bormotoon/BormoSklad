class BormoSkladCostingError(ValueError): ...
class BormoSkladPrintingError(ValueError): ...
class RemapFilterSyntaxError(ValueError): ...

class CostLayerInput:
    layer_seq: int
    receipt_ts_micros: int
    remaining_qty_scaled: int
    unit_cost_minor: int
    expiry_date_days: int | None
    remaining_cost_minor: int | None

    def __init__(
        self,
        layer_seq: int,
        receipt_ts_micros: int,
        remaining_qty_scaled: int,
        unit_cost_minor: int,
        expiry_date_days: int | None = None,
        remaining_cost_minor: int | None = None,
    ) -> None: ...

class LedgerMoveInput:
    seq_id: int
    moment_micros: int
    direction: int
    qty_scaled: int
    inward_unit_cost_minor: int | None
    is_sales_return: bool
    expiry_date_days: int | None
    inward_total_cost_minor: int | None

    def __init__(
        self,
        seq_id: int,
        moment_micros: int,
        direction: int,
        qty_scaled: int,
        inward_unit_cost_minor: int | None = None,
        is_sales_return: bool = False,
        expiry_date_days: int | None = None,
        inward_total_cost_minor: int | None = None,
    ) -> None: ...

class ReplayResult:
    line_costs: list[tuple[int, int, bool]]
    remaining_layers: list[CostLayerInput]
    final_qty_scaled: int
    final_cost_minor: int
    last_outward_unit_cost_minor: int

class FilterClause:
    field: str
    operator: str
    value: str

def replay_fifo_batch(
    initial_layers: list[CostLayerInput],
    moves: list[LedgerMoveInput],
    initial_deficit_qty_scaled: int = 0,
    initial_last_outward_unit_cost_minor: int = 0,
) -> ReplayResult: ...
def replay_fefo_batch(
    initial_layers: list[CostLayerInput],
    moves: list[LedgerMoveInput],
    initial_deficit_qty_scaled: int = 0,
    initial_last_outward_unit_cost_minor: int = 0,
) -> ReplayResult: ...
def replay_avco_batch(
    initial_qty_scaled: int,
    initial_cost_minor: int,
    moves: list[LedgerMoveInput],
    initial_last_outward_unit_cost_minor: int = 0,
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
def build_zpl_label(
    title: str,
    barcode_data: str,
    price_text: str = "",
    barcode_type: str = "datamatrix",
    dpi: int = 203,
    width_mm: int = 58,
    height_mm: int = 40,
) -> str: ...
def build_tspl_label(
    title: str,
    barcode_data: str,
    price_text: str = "",
    barcode_type: str = "datamatrix",
    dpi: int = 203,
    width_mm: int = 58,
    height_mm: int = 40,
) -> str: ...
def render_document_pdf(template_name: str, data_json: str) -> bytes: ...
