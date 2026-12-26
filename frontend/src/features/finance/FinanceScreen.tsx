import { useCallback, useEffect, useState } from "react";
import type { ApiClient, Counterparty, Organization, PaymentArticleRecord, PaymentRecord } from "../../api/client";
import { formatMinorMoney } from "../../api/client";
import { parseMinorMoney } from "../../utils/money";
import { ErrorAlert } from "../shared/ErrorAlert";

export function FinanceScreen({
  client,
  organizations,
  counterparties,
}: {
  client: ApiClient;
  organizations: Organization[];
  counterparties: Counterparty[];
}) {
  const [payments, setPayments] = useState<PaymentRecord[]>([]);
  const [articles, setArticles] = useState<PaymentArticleRecord[]>([]);
  const [pnl, setPnl] = useState<Record<string, number> | null>(null);
  const [cashflow, setCashflow] = useState<Record<string, number> | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [artName, setArtName] = useState("");
  const [artKind, setArtKind] = useState<"INCOME" | "EXPENSE" | "BOTH">("EXPENSE");

  const [docType, setDocType] = useState<"paymentin" | "paymentout" | "cashin" | "cashout">(
    "paymentin",
  );
  const [docNumber, setDocNumber] = useState("PAY-001");
  const [orgId, setOrgId] = useState(organizations[0]?.id ?? "");
  const [cpId, setCpId] = useState("");
  const [articleId, setArticleId] = useState("");
  const [amountRub, setAmountRub] = useState("1000.00");
  const [bankText, setBankText] = useState("");
  const [bankImportMsg, setBankImportMsg] = useState<string | null>(null);
  const [bankExportPreview, setBankExportPreview] = useState<string | null>(null);

  const effectiveOrgId = orgId || organizations[0]?.id || "";

  const loadAll = useCallback(async () => {
    try {
      const [p, a, pl, cf] = await Promise.all([
        client.listPayments(),
        client.listPaymentArticles(),
        client.getPnlReport(),
        client.getCashflowReport(),
      ]);
      setPayments(p);
      setArticles(a);
      setPnl(pl);
      setCashflow(cf);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [client]);

  useEffect(() => {
    let cancelled = false;
    void Promise.all([
      client.listPayments(),
      client.listPaymentArticles(),
      client.getPnlReport(),
      client.getCashflowReport(),
    ])
      .then(([p, a, pl, cf]) => {
        if (cancelled) return;
        setPayments(p);
        setArticles(a);
        setPnl(pl);
        setCashflow(cf);
        setError(null);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [client]);

  const handleCreateArticle = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!artName.trim()) return;
    try {
      await client.createPaymentArticle({ name: artName.trim(), kind: artKind });
      setArtName("");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleCreatePayment = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!effectiveOrgId) {
      setError("Сначала создайте организацию.");
      return;
    }
    let amountMinor: number;
    try {
      amountMinor = parseMinorMoney(amountRub);
    } catch {
      setError("Введите корректную сумму платежа > 0.");
      return;
    }
    if (amountMinor <= 0) {
      setError("Введите корректную сумму платежа > 0.");
      return;
    }
    try {
      await client.createPayment({
        doc_type: docType,
        doc_number: docNumber.trim() || "PAY-001",
        organization_id: effectiveOrgId,
        counterparty_id: cpId || undefined,
        article_id: articleId || undefined,
        amount_minor: amountMinor,
        applicable: true,
      });
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="space-y-4">
      <ErrorAlert message={error} />
      <div className="grid gap-4 md:grid-cols-2">
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-slate-700">ОПиУ (P&amp;L)</h3>
          <p className="mt-2 text-sm">Выручка: {formatMinorMoney(pnl?.revenue_minor)}</p>
          <p className="text-sm">Расходы: {formatMinorMoney(pnl?.expenses_minor)}</p>
          {pnl?.gross_profit_minor !== undefined && (
            <p className="text-sm font-semibold">
              Валовая прибыль: {formatMinorMoney(pnl.gross_profit_minor)}
            </p>
          )}
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-slate-700">ДДС (Cashflow)</h3>
          <p className="mt-2 text-sm">Приход: {formatMinorMoney(cashflow?.inflow_minor)}</p>
          <p className="text-sm">Расход: {formatMinorMoney(cashflow?.outflow_minor)}</p>
        </div>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <form
          onSubmit={(e) => void handleCreateArticle(e)}
          className="space-y-2 rounded-xl border border-slate-200 bg-white p-4"
        >
          <h3 className="text-sm font-semibold text-slate-700">
            Создать статью ДДС ({articles.length})
          </h3>
          <div className="flex flex-wrap gap-2">
            <input
              aria-label="Название статьи ДДС"
              value={artName}
              onChange={(e) => setArtName(e.target.value)}
              placeholder="Аренда / Выручка"
              className="flex-1 rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm"
            />
            <select
              aria-label="Тип статьи ДДС"
              value={artKind}
              onChange={(e) => setArtKind(e.target.value as "INCOME" | "EXPENSE" | "BOTH")}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm"
            >
              <option value="EXPENSE">Расход</option>
              <option value="INCOME">Доход</option>
              <option value="BOTH">Оба</option>
            </select>
            <button
              type="submit"
              className="rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
            >
              Создать статью
            </button>
          </div>
        </form>

        <form
          onSubmit={(e) => void handleCreatePayment(e)}
          className="space-y-2 rounded-xl border border-slate-200 bg-white p-4"
        >
          <h3 className="text-sm font-semibold text-slate-700">Новый платёж</h3>
          <div className="grid grid-cols-2 gap-2 text-sm">
            <select
              aria-label="Тип платежа"
              value={docType}
              onChange={(e) =>
                setDocType(
                  e.target.value as "paymentin" | "paymentout" | "cashin" | "cashout",
                )
              }
              className="rounded-lg border border-slate-300 px-2 py-1.5"
            >
              <option value="paymentin">Входящий платёж</option>
              <option value="paymentout">Исходящий платёж</option>
              <option value="cashin">Приходный ордер</option>
              <option value="cashout">Расходный ордер</option>
            </select>
            <input
              aria-label="Номер платежа"
              value={docNumber}
              onChange={(e) => setDocNumber(e.target.value)}
              placeholder="Номер"
              className="rounded-lg border border-slate-300 px-2 py-1.5"
            />
            <select
              aria-label="Организация платежа"
              value={effectiveOrgId}
              onChange={(e) => setOrgId(e.target.value)}
              className="rounded-lg border border-slate-300 px-2 py-1.5"
            >
              {organizations.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.name}
                </option>
              ))}
            </select>
            <input
              aria-label="Сумма в рублях"
              value={amountRub}
              onChange={(e) => setAmountRub(e.target.value)}
              placeholder="Сумма (руб.)"
              className="rounded-lg border border-slate-300 px-2 py-1.5"
            />
            <select
              aria-label="Контрагент платежа"
              value={cpId}
              onChange={(e) => setCpId(e.target.value)}
              className="rounded-lg border border-slate-300 px-2 py-1.5"
            >
              <option value="">Без контрагента</option>
              {counterparties.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>
            <select
              aria-label="Статья платежа"
              value={articleId}
              onChange={(e) => setArticleId(e.target.value)}
              className="rounded-lg border border-slate-300 px-2 py-1.5"
            >
              <option value="">Без статьи</option>
              {articles.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}
                </option>
              ))}
            </select>
          </div>
          <button
            type="submit"
            className="rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
          >
            Провести платёж
          </button>
        </form>
      </div>

      <div className="rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-700">Платежи ({payments.length})</h3>
        <div className="divide-y divide-slate-100 text-sm">
          {payments.map((p) => (
            <div key={p.id} className="flex justify-between py-2">
              <span>
                {p.doc_number} ({p.doc_type})
              </span>
              <span className="font-mono">{formatMinorMoney(p.amount_minor)}</span>
            </div>
          ))}
        </div>
      </div>

      <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="text-sm font-semibold text-slate-700">
          Банковская выписка (1СClientBankExchange)
        </h3>
        <textarea
          aria-label="Текст выписки 1CClientBankExchange"
          rows={4}
          value={bankText}
          onChange={(e) => setBankText(e.target.value)}
          placeholder="Вставьте содержимое kl_to_1c.txt (1CClientBankExchange v1.02/1.03)..."
          className="w-full rounded-lg border border-slate-300 p-2 font-mono text-xs"
        />
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => {
              if (!bankText.trim()) return;
              void client
                .importBankStatement(bankText, effectiveOrgId || undefined)
                .then((res) => {
                  setBankImportMsg(
                    `Импортировано платежей: ${res.imported_count} (пропущено дублей: ${res.skipped_duplicates})`,
                  );
                  return loadAll();
                })
                .catch((err: unknown) =>
                  setError(err instanceof Error ? err.message : String(err)),
                );
            }}
            className="rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
          >
            Импортировать выписку
          </button>
          <button
            type="button"
            onClick={() =>
              void client
                .exportBankStatement("utf-8")
                .then((txt) => setBankExportPreview(txt))
                .catch((err: unknown) =>
                  setError(err instanceof Error ? err.message : String(err)),
                )
            }
            className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            Экспорт платёжных поручений
          </button>
        </div>
        {bankImportMsg && (
          <p className="text-xs font-medium text-emerald-700">{bankImportMsg}</p>
        )}
        {bankExportPreview && (
          <pre className="max-h-40 overflow-auto rounded-lg bg-slate-950 p-2 text-xs text-slate-100">
            {bankExportPreview}
          </pre>
        )}
      </div>
    </div>
  );
}

