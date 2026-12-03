import { useState, type ClipboardEvent } from "react";
import { DataGrid, type Column } from "react-data-grid";
import "react-data-grid/lib/styles.css";
import { FileText, Plus, Printer } from "lucide-react";
import type {
  ApiClient,
  AssortmentItem,
  DocumentRecord,
  Organization,
  Warehouse,
} from "../api/client";
import { formatMinorMoney } from "../api/client";

interface GridLine {
  assortment_id: string;
  quantity: string;
  price_kopeks: string;
}

type EditCellProps = Parameters<NonNullable<Column<GridLine>["renderEditCell"]>>[0];

function GridTextEditor({ row, column, onRowChange, onClose }: EditCellProps) {
  const key = column.key as keyof GridLine;
  return (
    <input
      autoFocus
      className="h-full w-full px-2 text-sm outline-none"
      value={row[key]}
      onChange={(e) => onRowChange({ ...row, [key]: e.target.value })}
      onBlur={() => onClose(true)}
    />
  );
}

const columns: Column<GridLine>[] = [
  { key: "assortment_id", name: "UUID товара", renderEditCell: GridTextEditor },
  { key: "quantity", name: "Количество", renderEditCell: GridTextEditor },
  { key: "price_kopeks", name: "Цена (коп.)", renderEditCell: GridTextEditor },
];

export function DocumentsScreen({
  client,
  documents,
  organizations,
  warehouses,
  selectedWarehouseId,
  assortment,
  onCreated,
}: {
  client: ApiClient;
  documents: DocumentRecord[];
  organizations: Organization[];
  warehouses: Warehouse[];
  selectedWarehouseId: string;
  assortment: AssortmentItem[];
  onCreated: () => void;
}) {
  const [docType, setDocType] = useState("demand");
  const [docNumber, setDocNumber] = useState("DOC-001");
  const [rows, setRows] = useState<GridLine[]>(() => [
    {
      assortment_id: assortment[0]?.id ?? "",
      quantity: "1.000000",
      price_kopeks: "10000",
    },
  ]);
  const [error, setError] = useState<string | null>(null);

  const handlePaste = (e: ClipboardEvent<HTMLDivElement>) => {
    const raw = e.clipboardData.getData("text/plain").trim();
    if (!raw.includes("\t") && !raw.includes("\n")) return;
    e.preventDefault();
    const parsed: GridLine[] = raw
      .split(/\r?\n/)
      .filter(Boolean)
      .map((line) => {
        const [assortment_id = "", quantity = "1", price_kopeks = "0"] = line.split("\t");
        return {
          assortment_id: assortment_id.trim(),
          quantity: quantity.trim(),
          price_kopeks: price_kopeks.trim(),
        };
      });
    if (parsed.length > 0) setRows(parsed);
  };

  const handleCreate = async () => {
    setError(null);
    const warehouseId = selectedWarehouseId || warehouses[0]?.id;
    if (!organizations[0] || !warehouseId) {
      setError("Сначала создайте организацию и склад");
      return;
    }
    try {
      await client.createDocument({
        doc_type: docType,
        doc_number: docNumber,
        applicable: true,
        organization_id: organizations[0].id,
        warehouse_id: warehouseId,
        positions: rows
          .filter((r) => r.assortment_id)
          .map((r) => ({
            assortment_id: r.assortment_id,
            quantity: r.quantity,
            price_minor: Number.parseInt(r.price_kopeks || "0", 10) * 100,
            discount_bps: 0,
            vat_rate: 0,
          })),
      });
      onCreated();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="space-y-6">
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm" onPaste={handlePaste}>
        <div className="mb-3 flex flex-wrap items-center gap-3">
          <FileText className="h-5 w-5 text-slate-600" />
          <h2 className="text-base font-semibold">Новый документ (поддержка Ctrl+V из Excel)</h2>
          <select
            value={docType}
            onChange={(e) => setDocType(e.target.value)}
            className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm"
          >
            <option value="supply">Приёмка (supply)</option>
            <option value="demand">Отгрузка (demand)</option>
            <option value="customerorder">Заказ покупателя</option>
            <option value="purchaseorder">Заказ поставщику</option>
          </select>
          <input
            value={docNumber}
            onChange={(e) => setDocNumber(e.target.value)}
            className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm"
            placeholder="Номер"
          />
          <button
            type="button"
            onClick={handleCreate}
            className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
          >
            <Plus className="h-4 w-4" /> Провести
          </button>
        </div>
        {error && <p className="mb-2 text-sm text-red-600">{error}</p>}
        <DataGrid columns={columns} rows={rows} onRowsChange={setRows} className="rdg-light h-44" />
      </div>

      <div className="rounded-xl border border-slate-200 bg-white shadow-sm">
        <div className="border-b border-slate-200 px-4 py-3">
          <h2 className="text-base font-semibold">Реестр документов ({documents.length})</h2>
        </div>
        <table className="w-full text-left text-sm">
          <thead className="bg-slate-100 text-xs uppercase text-slate-600">
            <tr>
              <th className="px-3 py-2">Тип</th>
              <th className="px-3 py-2">Номер</th>
              <th className="px-3 py-2">Дата</th>
              <th className="px-3 py-2">Проведён</th>
              <th className="px-3 py-2">Сумма</th>
              <th className="px-3 py-2">Печать</th>
            </tr>
          </thead>
          <tbody>
            {documents.map((doc) => (
              <tr key={doc.id} className="border-b border-slate-100">
                <td className="px-3 py-2 font-mono text-xs">{doc.doc_type}</td>
                <td className="px-3 py-2 font-medium">{doc.doc_number}</td>
                <td className="px-3 py-2 text-slate-500">{doc.moment.slice(0, 19)}</td>
                <td className="px-3 py-2">{doc.applicable ? "Да" : "Нет"}</td>
                <td className="px-3 py-2">{formatMinorMoney(doc.sum_minor)}</td>
                <td className="px-3 py-2">
                  <button
                    type="button"
                    onClick={() => void client.openPrintPdf(doc.id, "upd")}
                    className="inline-flex items-center gap-1 text-slate-700 hover:text-slate-950"
                  >
                    <Printer className="h-4 w-4" /> УПД (PDF)
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
