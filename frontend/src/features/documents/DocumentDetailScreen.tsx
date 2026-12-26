import { useEffect, useState } from "react";
import type { ApiClient, DocumentRecord } from "../../api/client";
import { formatMinorMoney } from "../../api/client";
import { ErrorAlert } from "../shared/ErrorAlert";

export function DocumentDetailScreen({
  client,
  documentId,
  onBack,
}: {
  client: ApiClient;
  documentId: string;
  onBack: () => void;
}) {
  const [doc, setDoc] = useState<DocumentRecord | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    void client
      .getDocumentById(documentId)
      .then((loaded) => {
        if (active) setDoc(loaded);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      active = false;
    };
  }, [client, documentId]);

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={onBack}
            className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50"
          >
            ← Назад к документам
          </button>
          <h2 className="text-xl font-semibold text-slate-900">
            Документ {doc ? `${doc.doc_type} № ${doc.doc_number}` : documentId}
          </h2>
        </div>
        {doc && (
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() =>
                void client
                  .openPrintPdf(doc.id, "upd")
                  .catch((err: unknown) =>
                    setError(err instanceof Error ? err.message : String(err)),
                  )
              }
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              PDF (УПД)
            </button>
            <button
              type="button"
              onClick={() =>
                void client
                  .downloadUpd503Xml(doc.id)
                  .catch((err: unknown) =>
                    setError(err instanceof Error ? err.message : String(err)),
                  )
              }
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              УПД 5.03 XML
            </button>
          </div>
        )}
      </div>

      <ErrorAlert message={error} />

      {doc && (
        <div className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
          <div className="grid gap-3 text-sm md:grid-cols-4">
            <div>
              <span className="text-slate-500">Статус: </span>
              <strong>{doc.applicable ? "Проведён" : "Черновик"}</strong>
            </div>
            <div>
              <span className="text-slate-500">Сумма: </span>
              <strong className="tabular-nums">{formatMinorMoney(doc.sum_minor)}</strong>
            </div>
            <div>
              <span className="text-slate-500">Накладные: </span>
              <strong className="tabular-nums">{formatMinorMoney(doc.overhead_minor ?? 0)}</strong>
            </div>
            <div>
              <span className="text-slate-500">НДС: </span>
              <strong>{doc.vat_enabled ? "Включён" : "Без НДС"}</strong>
            </div>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-slate-200 bg-slate-50 text-xs uppercase text-slate-500">
                <tr>
                  <th className="px-3 py-2">#</th>
                  <th className="px-3 py-2">Товар UUID</th>
                  <th className="px-3 py-2 text-right">Кол-во</th>
                  <th className="px-3 py-2 text-right">Цена</th>
                  <th className="px-3 py-2 text-right">Скидка (bps)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {(doc.positions ?? []).map((ln, idx) => (
                  <tr key={ln.id ?? idx}>
                    <td className="px-3 py-2">{idx + 1}</td>
                    <td className="px-3 py-2 font-mono text-xs">{ln.assortment_id}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{ln.quantity}</td>
                    <td className="px-3 py-2 text-right tabular-nums">
                      {formatMinorMoney(ln.price_minor)}
                    </td>
                    <td className="px-3 py-2 text-right tabular-nums">{ln.discount_bps ?? 0}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}
