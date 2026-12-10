pub mod costing;
pub mod printing;
pub mod remap_filter;

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

create_exception!(bormosklad_core, BormoSkladCostingError, PyValueError);
create_exception!(bormosklad_core, BormoSkladPrintingError, PyValueError);
create_exception!(bormosklad_core, RemapFilterSyntaxError, PyValueError);

#[pymodule(name = "_native")]
fn native(py: Python<'_>, m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add(
        "BormoSkladCostingError",
        py.get_type::<BormoSkladCostingError>(),
    )?;
    m.add(
        "BormoSkladPrintingError",
        py.get_type::<BormoSkladPrintingError>(),
    )?;
    m.add(
        "RemapFilterSyntaxError",
        py.get_type::<RemapFilterSyntaxError>(),
    )?;

    m.add_class::<costing::CostLayerInput>()?;
    m.add_class::<costing::LedgerMoveInput>()?;
    m.add_class::<costing::ReplayResult>()?;
    m.add_function(wrap_pyfunction!(costing::replay_fifo_batch, m)?)?;
    m.add_function(wrap_pyfunction!(costing::replay_fefo_batch, m)?)?;
    m.add_function(wrap_pyfunction!(costing::replay_avco_batch, m)?)?;
    m.add_function(wrap_pyfunction!(
        costing::allocate_overhead_largest_remainder,
        m
    )?)?;

    m.add_class::<remap_filter::FilterClause>()?;
    m.add_function(wrap_pyfunction!(remap_filter::parse_remap_filter, m)?)?;

    m.add_function(wrap_pyfunction!(printing::build_zpl_datamatrix_label, m)?)?;
    m.add_function(wrap_pyfunction!(printing::build_zpl_label, m)?)?;
    m.add_function(wrap_pyfunction!(printing::build_tspl_label, m)?)?;
    m.add_function(wrap_pyfunction!(printing::render_document_pdf, m)?)?;
    Ok(())
}
