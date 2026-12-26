import { useState, type ClipboardEvent } from "react";
import { FileText, Plus, Printer, Trash2 } from "lucide-react";
import type {
  ApiClient,
  AssortmentItem,
  Counterparty,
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

export function DocumentsScreen({
  client,
  documents,
  organizations,
  counterparties = [],
  warehouses,
  selectedWarehouseId,
  assortment,
  onCreated,
  hasNextPage,
  isFetchingNextPage,
  onLoadMore,
  onOpenDetail,
}: {
  client: ApiClient;
  documents: DocumentRecord[];
  organizations: Organization[];
  counterparties?: Counterparty[];
  warehouses: Warehouse[];
  selectedWarehouseId: string;
  assortment: AssortmentItem[];
  onCreated: () => void;
  hasNextPage?: boolean;
  isFetchingNextPage?: boolean;
  onLoadMore?: () => void;
  onOpenDetail?: (id: string) => void;
}) {
  const [docType, setDocType] = useState("demand");
  const [docNumber, setDocNumber] = useState("DOC-001");
  const [orgId, setOrgId] = useState(organizations[0]?.id ?? "");
  const [cpId, setCpId] = useState("");
  const [targetWhId, setTargetWhId] = useState("");
  const [printTemplate, setPrintTemplate] = useState("upd");
  const [searchTerm, setSearchTerm] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [rows, setRows] = useState<GridLine[]>(() => [
    {
      assortment_id: assortment[0]?.id ?? "",
      quantity: "1.000000",
      price_kopeks: "10000",
    },
  ]);
  const [error, setError] = useState<string | null>(null);
  const effectiveOrgId = orgId || organizations[0]?.id || "";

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

  const addLine = () => {
    setRows((prev) => [
      ...prev,
      { assortment_id: assortment[0]?.id ?? "", quantity: "1.000000", price_kopeks: "0" },
    ]);
  };

  const removeLine = (idx: number) => {
    setRows((prev) => (prev.length > 1 ? prev.filter((_, i) => i !== idx) : prev));
  };

  const updateLine = (idx: number, patch: Partial<GridLine>) => {
    setRows((prev) => prev.map((r, i) => (i === idx ? { ...r, ...patch } : r)));
  };

  const handleCreate = async () => {
    if (submitting) return;
    setError(null);
    const warehouseId = selectedWarehouseId || warehouses[0]?.id;
    if (!effectiveOrgId || !warehouseId) {
      setError("Сначала создайте организацию и склад.");
      return;
    }
    const resolvedRows = rows.map((r) => ({
      ...r,
      assortment_id: r.assortment_id || assortment[0]?.id || "",
    }));
    const validLines = resolvedRows.filter((r) => r.assortment_id.trim().length > 0);
    if (validLines.length === 0) {
      setError("Добавьте хотя бы одну позицию.");
      return;
    }
    const positions = [];
    for (const r of validLines) {
      const priceNum = Number(r.price_kopeks);
      if (!Number.isFinite(priceNum) || priceNum < 0) {
        setError(`Некорректная цена: "${r.price_kopeks}"`);
        return;
      }
      positions.push({
        assortment_id: r.assortment_id.trim(),
        quantity: r.quantity.trim() || "1",
        price_minor: Math.round(priceNum * 100),
        discount_bps: 0,
        vat_rate: 20,
      });
    }

    setSubmitting(true);
    try {
      const idemKey =
        typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
          ? crypto.randomUUID()
          : `${Date.now()}-${Math.random()}`;
      await client.createDocument(
        {
          doc_type: docType,
          doc_number: docNumber,
          applicable: true,
          organization_id: effectiveOrgId,
          counterparty_id: cpId || undefined,
          warehouse_id: warehouseId,
          target_wh_id:
            (docType === "move" || docType === "processing") && targetWhId
              ? targetWhId
              : undefined,
          positions,
        },
        idemKey,
      );
      onCreated();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  const filteredDocs = documents.filter((d) => {
    const q = searchTerm.trim().toLowerCase();
    return (
      !q || d.doc_number.toLowerCase().includes(q) || d.doc_type.toLowerCase().includes(q)
    );
  });

  return (
    <div className="space-y-6">
      <div
        className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm"
        onPaste={handlePaste}
      >
        <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <FileText className="h-5 w-5 text-slate-700" />
            <h2 className="text-base font-semibold">Новый документ</h2>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Тип документа"
              value={docType}
              onChange={(e) => setDocType(e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm"
            >
              <option value="supply">Приёмка (supply)</option>
              <option value="demand">Отгрузка (demand)</option>
              <option value="customerorder">Заказ покупателя</option>
              <option value="purchaseorder">Заказ поставщику</option>
              <option value="salesreturn">Возврат покупателя</option>
              <option value="purchasereturn">Возврат поставщику</option>
              <option value="move">Перемещение</option>
              <option value="enter">Оприходование</option>
              <option value="loss">Списание</option>
              <option value="inventory">Инвентаризация</option>
              <option value="processing">Производство</option>
              <option value="retaildemand">Розничная продажа</option>
              <option value="retailsalesreturn">Розничный возврат</option>
              <option value="invoiceout">Счёт покупателю (invoiceout)</option>
              <option value="invoicein">Счёт поставщика (invoicein)</option>
              <option value="factureout">Счёт-фактура выданный (factureout)</option>
              <option value="facturein">Счёт-фактура полученный (facturein)</option>
              <option value="commissionreportin">Отчёт комиссионера полученный</option>
              <option value="commissionreportout">Отчёт комиссионера выданный</option>
              <option value="internalorder">Внутренний заказ (internalorder)</option>
              <option value="pricelist">Прайс-лист (pricelist)</option>
            </select>
            {(docType === "move" || docType === "processing" || docType === "internalorder") && (
              <select
                aria-label="Целевой склад"
                value={targetWhId}
                onChange={(e) => setTargetWhId(e.target.value)}
                className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm"
              >
                <option value="">Целевой склад...</option>
                {warehouses.map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.name}
                  </option>
                ))}
              </select>
            )}
            <input
              aria-label="Номер документа"
              value={docNumber}
              onChange={(e) => setDocNumber(e.target.value)}
              className="w-32 rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm"
              placeholder="Номер"
            />
            <select
              aria-label="Организация"
              value={effectiveOrgId}
              onChange={(e) => setOrgId(e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm"
            >
              {organizations.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.name}
                </option>
              ))}
            </select>
            {counterparties.length > 0 && (
              <select
                aria-label="Контрагент"
                value={cpId}
                onChange={(e) => setCpId(e.target.value)}
                className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm"
              >
                <option value="">Контрагент (не выбран)</option>
                {counterparties.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            )}
            <button
              type="button"
              disabled={submitting}
              onClick={() => void handleCreate()}
              className="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
            >
              <Plus className="h-4 w-4" />
              {submitting ? "Проведение..." : "Провести"}
            </button>
          </div>
        </div>

        <div className="overflow-x-auto rounded-lg border border-slate-200">
          <table className="w-full text-left text-sm">
            <thead className="bg-slate-50 text-xs uppercase text-slate-600">
              <tr>
                <th className="px-3 py-2">Товар / Услуга</th>
                <th className="px-3 py-2 w-36">Количество</th>
                <th className="px-3 py-2 w-36">Цена (коп.)</th>
                <th className="px-3 py-2 w-12" />
              </tr>
            </thead>
            <tbody>
              {rows.map((row, idx) => (
                <tr key={idx} className="border-t border-slate-100">
                  <td className="px-2 py-1.5">
                    {assortment.length > 0 ? (
                      <select
                        aria-label={`Товар строка ${idx + 1}`}
                        value={row.assortment_id || assortment[0]?.id || ""}
                        onChange={(e) => updateLine(idx, { assortment_id: e.target.value })}
                        className="w-full rounded border border-slate-300 px-2 py-1 text-sm"
                      >
                        <option value="">Выберите товар...</option>
                        {assortment.map((a) => (
                          <option key={a.id} value={a.id}>
                            {a.name} ({a.code ?? a.id.slice(0, 8)})
                          </option>
                        ))}
                      </select>
                    ) : (
                      <input
                        aria-label={`UUID товара строка ${idx + 1}`}
                        value={row.assortment_id}
                        onChange={(e) => updateLine(idx, { assortment_id: e.target.value })}
                        className="w-full rounded border border-slate-300 px-2 py-1 text-sm"
                      />
                    )}
                  </td>
                  <td className="px-2 py-1.5">
                    <input
                      aria-label={`Количество строка ${idx + 1}`}
                      value={row.quantity}
                      onChange={(e) => updateLine(idx, { quantity: e.target.value })}
                      className="w-full rounded border border-slate-300 px-2 py-1 text-sm"
                    />
                  </td>
                  <td className="px-2 py-1.5">
                    <input
                      aria-label={`Цена строка ${idx + 1}`}
                      value={row.price_kopeks}
                      onChange={(e) => updateLine(idx, { price_kopeks: e.target.value })}
                      className="w-full rounded border border-slate-300 px-2 py-1 text-sm"
                    />
                  </td>
                  <td className="px-2 py-1.5 text-center">
                    <button
                      type="button"
                      aria-label={`Удалить строку ${idx + 1}`}
                      onClick={() => removeLine(idx)}
                      className="text-slate-400 hover:text-red-600"
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="mt-2 flex items-center justify-between">
          <button
            type="button"
            onClick={addLine}
            className="inline-flex items-center gap-1 text-xs font-medium text-slate-700 hover:text-slate-900"
          >
            <Plus className="h-3.5 w-3.5" />
            Добавить строку
          </button>
          <span className="text-xs text-slate-500">
            Поддерживается вставка из Excel / Google Sheets (Ctrl+V).
          </span>
        </div>
        {error && <p className="mt-2 text-sm text-red-600">{error}</p>}
      </div>

      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
          <h3 className="text-sm font-semibold text-slate-700">Проведённые документы</h3>
          <div className="flex items-center gap-2">
            <input
              aria-label="Фильтр документов"
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              placeholder="Поиск по номеру/типу..."
              className="rounded-lg border border-slate-300 px-2.5 py-1 text-sm"
            />
            <select
              aria-label="Шаблон печати PDF"
              value={printTemplate}
              onChange={(e) => setPrintTemplate(e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1 text-sm"
            >
              <option value="upd">УПД</option>
              <option value="torg12">ТОРГ-12</option>
              <option value="invoice">Счёт</option>
              <option value="act">Акт</option>
              <option value="picking_list">Лист сборки</option>
            </select>
          </div>
        </div>
        <div className="divide-y divide-slate-100 text-sm">
          {filteredDocs.map((d) => (
            <div key={d.id} className="flex items-center justify-between py-2">
              <div>
                <span className="font-medium text-slate-900">{d.doc_number}</span>
                <span className="ml-2 rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-600">
                  {d.doc_type}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <span className="font-mono text-slate-800">{formatMinorMoney(d.sum_minor)}</span>
                <button
                  type="button"
                  onClick={() =>
                    void client
                      .updateDocumentApplicable(d.id, !d.applicable)
                      .then(onCreated)
                      .catch((err: unknown) =>
                        setError(err instanceof Error ? err.message : String(err)),
                      )
                  }
                  className={`rounded-lg border px-2.5 py-1 text-xs font-medium ${
                    d.applicable
                      ? "border-emerald-300 bg-emerald-50 text-emerald-800 hover:bg-emerald-100"
                      : "border-amber-300 bg-amber-50 text-amber-800 hover:bg-amber-100"
                  }`}
                >
                  {d.applicable ? "Распровести" : "Провести"}
                </button>
                <button
                  type="button"
                  onClick={() => void client.openPrintPdf(d.id, printTemplate)}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  <Printer className="h-3.5 w-3.5" />
                  PDF ({printTemplate.toUpperCase()})
                </button>
                {d.applicable && (
                  <button
                    type="button"
                    onClick={() =>
                      void client
                        .downloadUpd503Xml(d.id)
                        .catch((err: unknown) =>
                          setError(err instanceof Error ? err.message : String(err)),
                        )
                    }
                    className="rounded-lg border border-indigo-300 bg-indigo-50 px-2.5 py-1 text-xs font-medium text-indigo-800 hover:bg-indigo-100"
                  >
                    УПД 5.03 (XML)
                  </button>
                )}
                {onOpenDetail && (
                  <button
                    type="button"
                    onClick={() => onOpenDetail(d.id)}
                    className="rounded-lg border border-slate-300 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    Открыть
                  </button>
                )}
                <button
                  type="button"
                  aria-label={`Удалить документ ${d.doc_number}`}
                  onClick={() => void client.trashDocument(d.id).then(onCreated)}
                  className="rounded-lg border border-slate-200 p-1 text-slate-500 hover:text-red-600"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          ))}
        </div>
        {hasNextPage && onLoadMore && (
          <div className="border-t border-slate-200 p-3 text-center">
            <button
              type="button"
              disabled={isFetchingNextPage}
              onClick={onLoadMore}
              className="rounded-lg border border-slate-300 bg-white px-4 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              {isFetchingNextPage ? "Загрузка..." : "Загрузить ещё"}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
