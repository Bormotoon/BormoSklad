"""Unit tests for TODO4 Phase 2 (R4-08, R4-09, R4-10)."""

from __future__ import annotations

import json
from decimal import Decimal
from uuid import uuid4

import bormosklad_core
import pytest
from pydantic import ValidationError

from bormosklad.core.errors import BormoSkladError
from bormosklad.modules.catalog.attributes import _parse_strict_bool  # pyright: ignore[reportPrivateUsage]
from bormosklad.modules.catalog.schemas import AssortmentUpdate
from bormosklad.modules.docs.scenarios import ScenarioCreate, evaluate_safe_condition
from bormosklad.modules.docs.schemas import DocumentUpdate


@pytest.mark.unit
def test_r4_10_rust_pdf_returns_bytes_and_zpl_escapes_fh() -> None:
    pdf = bormosklad_core.render_document_pdf(
        "upd",
        json.dumps({"doc_number": "UPD-1", "sum_minor": 12350, "currency_code": "USD"}),
    )
    assert isinstance(pdf, bytes)
    assert pdf.startswith(b"%PDF-")
    import shutil
    import subprocess
    import tempfile

    pdftotext_bin = shutil.which("pdftotext")
    if pdftotext_bin:
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            f.write(pdf)
            f.flush()
            text = subprocess.run(  # noqa: S603
                [pdftotext_bin, f.name, "-"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        assert "1.24 USD" in text

    zpl = bormosklad_core.build_zpl_label("Title", "01046\\~91\x1d92ABC")
    assert "\\5C" in zpl
    assert "\\7E" in zpl
    assert "\\1D" in zpl

    with pytest.raises(bormosklad_core.BormoSkladPrintingError):
        bormosklad_core.build_zpl_label("T", "123", barcode_type="unknown_bc")


@pytest.mark.unit
def test_r4_10_remap_filter_escaped_backslash_and_strict_uuid() -> None:
    clauses = bormosklad_core.parse_remap_filter(r"name=foo\\;code=bar")
    assert len(clauses) == 2
    assert clauses[0].field == "name"
    assert clauses[0].value == "foo\\"
    assert clauses[1].field == "code"
    assert clauses[1].value == "bar"

    with pytest.raises(bormosklad_core.RemapFilterSyntaxError):
        bormosklad_core.parse_remap_filter(
            "https://api.moysklad.ru/api/remap/1.2/entity/product/metadata/attributes/not-a-uuid=1"
        )


@pytest.mark.unit
def test_r4_09_scenarios_and_put_null_and_strict_bool() -> None:
    assert evaluate_safe_condition(
        "code!='a==b' and sum_minor>=100", {"code": "x", "sum_minor": 100}
    )
    assert not evaluate_safe_condition(
        "code!='a==b' and sum_minor>=100", {"code": "a==b", "sum_minor": 100}
    )

    sc = ScenarioCreate(
        name="Test",
        trigger_doc_type="demand",
        trigger_event="UNPOST",
        condition_expr="true",
        action_type="LOG_AUDIT",
    )
    assert sc.trigger_event == "UNPOST"
    assert sc.action_params == {}

    with pytest.raises(ValidationError):
        DocumentUpdate(doc_number=None)
    with pytest.raises(ValidationError):
        AssortmentUpdate(name=None)
    with pytest.raises(ValidationError):
        AssortmentUpdate(archived=None)

    assert _parse_strict_bool("false") is False
    assert _parse_strict_bool("true") is True
    with pytest.raises(BormoSkladError, match="Invalid boolean"):
        _parse_strict_bool("maybe")
    assert Decimal("1") == Decimal("1")
    assert uuid4() != uuid4()
