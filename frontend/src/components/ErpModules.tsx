import { useCallback, useEffect, useState } from "react";
import type {
  ApiClient,
  AuditEventRecord,
  BomRecord,
  BridgeStatusRecord,
  BridgeSyncOptions,
  Counterparty,
  EmployeeRecord,
  Organization,
  PaymentArticleRecord,
  PaymentRecord,
  ProductionOrderRecord,
  RetailShiftRecord,
  RetailStoreRecord,
  RoleRecord,
  Warehouse,
  WebhookRecord,
} from "../api/client";
import { formatMinorMoney } from "../api/client";

function ErrorAlert({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <div
      role="alert"
      className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700"
    >
      {message}
    </div>
  );
}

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
    const rub = Number(amountRub.replace(",", "."));
    if (!Number.isFinite(rub) || rub <= 0) {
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
        amount_minor: Math.round(rub * 10_000),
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

export function MrpScreen({
  client,
  warehouses,
  organizations,
}: {
  client: ApiClient;
  warehouses: Warehouse[];
  organizations: Organization[];
}) {
  const [boms, setBoms] = useState<BomRecord[]>([]);
  const [orders, setOrders] = useState<ProductionOrderRecord[]>([]);
  const [error, setError] = useState<string | null>(null);

  const [planName, setPlanName] = useState("");
  const [planCode, setPlanCode] = useState("");

  const [selectedPlanId, setSelectedPlanId] = useState("");
  const [whId, setWhId] = useState(warehouses[0]?.id ?? "");
  const [orgId, setOrgId] = useState(organizations[0]?.id ?? "");
  const [volume, setVolume] = useState("1");

  const effectivePlanId = selectedPlanId || boms[0]?.id || "";
  const effectiveWhId = whId || warehouses[0]?.id || "";
  const effectiveOrgId = orgId || organizations[0]?.id || "";

  const loadAll = useCallback(async () => {
    try {
      const [b, o] = await Promise.all([client.listBoms(), client.listProductionOrders()]);
      setBoms(b);
      setOrders(o);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [client]);

  useEffect(() => {
    let cancelled = false;
    void Promise.all([client.listBoms(), client.listProductionOrders()])
      .then(([b, o]) => {
        if (cancelled) return;
        setBoms(b);
        setOrders(o);
        setError(null);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [client]);

  const handleCreatePlan = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!planName.trim()) return;
    try {
      await client.createProcessingPlan({
        name: planName.trim(),
        code: planCode.trim() || undefined,
      });
      setPlanName("");
      setPlanCode("");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleCreateTask = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!effectivePlanId || !effectiveWhId || !effectiveOrgId) {
      setError("Выберите техкарту, склад и организацию.");
      return;
    }
    try {
      await client.createProductionTask({
        plan_id: effectivePlanId,
        warehouse_id: effectiveWhId,
        target_wh_id: effectiveWhId,
        organization_id: effectiveOrgId,
        volume: volume.trim() || "1",
      });
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleExecuteTask = async (taskId: string) => {
    try {
      await client.executeProductionTask(taskId);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="space-y-4">
      <ErrorAlert message={error} />
      <div className="grid gap-4 md:grid-cols-2">
        <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-slate-700">Техкарты ({boms.length})</h3>
          <form onSubmit={(e) => void handleCreatePlan(e)} className="flex flex-wrap gap-2">
            <input
              aria-label="Название техкарты"
              value={planName}
              onChange={(e) => setPlanName(e.target.value)}
              placeholder="Название техкарты"
              className="flex-1 rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm"
            />
            <input
              aria-label="Код техкарты"
              value={planCode}
              onChange={(e) => setPlanCode(e.target.value)}
              placeholder="Код"
              className="w-24 rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm"
            />
            <button
              type="submit"
              className="rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
            >
              Создать техкарту
            </button>
          </form>
          <div>
            {boms.map((b) => (
              <div key={b.id} className="border-t border-slate-100 py-2 text-sm">
                {b.name} {b.code ? `(${b.code})` : ""}
              </div>
            ))}
          </div>
        </div>

        <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-slate-700">
            Производственные задания ({orders.length})
          </h3>
          <form onSubmit={(e) => void handleCreateTask(e)} className="grid grid-cols-2 gap-2 text-sm">
            <select
              aria-label="Техкарта задания"
              value={effectivePlanId}
              onChange={(e) => setSelectedPlanId(e.target.value)}
              className="rounded-lg border border-slate-300 px-2 py-1.5"
            >
              {boms.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name}
                </option>
              ))}
            </select>
            <input
              aria-label="Объём выпуска"
              value={volume}
              onChange={(e) => setVolume(e.target.value)}
              placeholder="Объём"
              className="rounded-lg border border-slate-300 px-2 py-1.5"
            />
            <select
              aria-label="Склад задания"
              value={effectiveWhId}
              onChange={(e) => setWhId(e.target.value)}
              className="rounded-lg border border-slate-300 px-2 py-1.5"
            >
              {warehouses.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.name}
                </option>
              ))}
            </select>
            <select
              aria-label="Организация задания"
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
            <button
              type="submit"
              className="col-span-2 rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
            >
              Создать задание
            </button>
          </form>
          <div>
            {orders.map((o) => (
              <div
                key={o.id}
                className="flex items-center justify-between border-t border-slate-100 py-2 text-sm"
              >
                <span>
                  Объём: {o.volume}
                </span>
                <div className="flex items-center gap-2">
                  <span className="rounded bg-slate-100 px-2 py-0.5 text-xs">{o.status}</span>
                  {o.status === "PLANNED" && (
                    <button
                      type="button"
                      onClick={() => void handleExecuteTask(o.id)}
                      className="rounded-lg border border-slate-300 px-2 py-0.5 text-xs font-medium hover:bg-slate-50"
                    >
                      Выполнить
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

export function RetailScreen({
  client,
  warehouses,
  organizations,
}: {
  client: ApiClient;
  warehouses: Warehouse[];
  organizations: Organization[];
}) {
  const [stores, setStores] = useState<RetailStoreRecord[]>([]);
  const [shifts, setShifts] = useState<RetailShiftRecord[]>([]);
  const [error, setError] = useState<string | null>(null);

  const [storeName, setStoreName] = useState("");
  const [whId, setWhId] = useState(warehouses[0]?.id ?? "");
  const [orgId, setOrgId] = useState(organizations[0]?.id ?? "");
  const [shiftStoreId, setShiftStoreId] = useState("");

  const effectiveWhId = whId || warehouses[0]?.id || "";
  const effectiveOrgId = orgId || organizations[0]?.id || "";
  const effectiveShiftStoreId = shiftStoreId || stores[0]?.id || "";

  const loadAll = useCallback(async () => {
    try {
      const [st, sh] = await Promise.all([client.listRetailStores(), client.listRetailShifts()]);
      setStores(st);
      setShifts(sh);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [client]);

  useEffect(() => {
    let cancelled = false;
    void Promise.all([client.listRetailStores(), client.listRetailShifts()])
      .then(([st, sh]) => {
        if (cancelled) return;
        setStores(st);
        setShifts(sh);
        setError(null);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [client]);

  const handleCreateStore = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!storeName.trim() || !effectiveWhId || !effectiveOrgId) return;
    try {
      await client.createRetailStore({
        name: storeName.trim(),
        warehouse_id: effectiveWhId,
        organization_id: effectiveOrgId,
      });
      setStoreName("");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleOpenShift = async () => {
    if (!effectiveShiftStoreId) {
      setError("Сначала создайте точку продаж.");
      return;
    }
    try {
      await client.openRetailShift({
        retail_store_id: effectiveShiftStoreId,
        opening_cash_minor: 0,
      });
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleCloseShift = async (shiftId: string) => {
    try {
      await client.closeRetailShift(shiftId, 0);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="space-y-4">
      <ErrorAlert message={error} />
      <div className="grid gap-4 md:grid-cols-2">
        <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-slate-700">
            Точки продаж ({stores.length})
          </h3>
          <form onSubmit={(e) => void handleCreateStore(e)} className="grid grid-cols-2 gap-2 text-sm">
            <input
              aria-label="Название точки продаж"
              value={storeName}
              onChange={(e) => setStoreName(e.target.value)}
              placeholder="Касса №1"
              className="col-span-2 rounded-lg border border-slate-300 px-2.5 py-1.5"
            />
            <select
              aria-label="Склад точки продаж"
              value={effectiveWhId}
              onChange={(e) => setWhId(e.target.value)}
              className="rounded-lg border border-slate-300 px-2 py-1.5"
            >
              {warehouses.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.name}
                </option>
              ))}
            </select>
            <select
              aria-label="Организация точки продаж"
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
            <button
              type="submit"
              className="col-span-2 rounded-lg bg-slate-900 px-3 py-1.5 font-medium text-white hover:bg-slate-800"
            >
              Создать точку продаж
            </button>
          </form>
          <div>
            {stores.map((s) => (
              <div key={s.id} className="border-t border-slate-100 py-2 text-sm">
                {s.name}
              </div>
            ))}
          </div>
        </div>

        <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-slate-700">
            Кассовые смены ({shifts.length})
          </h3>
          <div className="flex gap-2 text-sm">
            <select
              aria-label="Точка продаж для смены"
              value={effectiveShiftStoreId}
              onChange={(e) => setShiftStoreId(e.target.value)}
              className="flex-1 rounded-lg border border-slate-300 px-2 py-1.5"
            >
              {stores.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={() => void handleOpenShift()}
              className="rounded-lg bg-slate-900 px-3 py-1.5 font-medium text-white hover:bg-slate-800"
            >
              Открыть смену
            </button>
          </div>
          <div>
            {shifts.map((sh) => (
              <div
                key={sh.id}
                className="flex items-center justify-between border-t border-slate-100 py-2 text-sm"
              >
                <span>
                  {sh.status} — {new Date(sh.opened_at).toLocaleString("ru-RU")}
                </span>
                {sh.status === "OPEN" && (
                  <button
                    type="button"
                    onClick={() => void handleCloseShift(sh.id)}
                    className="rounded-lg border border-slate-300 px-2 py-0.5 text-xs hover:bg-slate-50"
                  >
                    Закрыть смену
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

export function IntegrationsScreen({ client }: { client: ApiClient }) {
  const [webhooks, setWebhooks] = useState<WebhookRecord[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [cmlPreview, setCmlPreview] = useState<string | null>(null);

  const [entityType, setEntityType] = useState("demand");
  const [action, setAction] = useState<"CREATE" | "UPDATE" | "DELETE">("CREATE");
  const [url, setUrl] = useState("");
  const [dlqId, setDlqId] = useState("");
  const [dlqStatus, setDlqStatus] = useState<string | null>(null);
  const [updXml, setUpdXml] = useState("");
  const [updImportStatus, setUpdImportStatus] = useState<string | null>(null);
  const [fbsShipments, setFbsShipments] = useState<
    Array<{ id: string; channel_id: string; external_supply_id: string; name: string; status: string }>
  >([]);
  const [fbsChannelId, setFbsChannelId] = useState("");
  const [fbsSupplyId, setFbsSupplyId] = useState("");
  const [fbsName, setFbsName] = useState("");
  const [sgtinOrderId, setSgtinOrderId] = useState("");
  const [sgtinCode, setSgtinCode] = useState("");
  const [fbsStickerZpl, setFbsStickerZpl] = useState<string | null>(null);

  const [bridgeStatus, setBridgeStatus] = useState<BridgeStatusRecord | null>(null);
  const [bridgePeerUrl, setBridgePeerUrl] = useState("");
  const [bridgePairingInput, setBridgePairingInput] = useState("");
  const [generatedPairingCode, setGeneratedPairingCode] = useState<string | null>(null);
  const [bridgeMessage, setBridgeMessage] = useState<string | null>(null);
  const [bridgeBusy, setBridgeBusy] = useState(false);

  const loadAll = useCallback(async () => {
    try {
      const [list, fbs, bStatus] = await Promise.all([
        client.listWebhooks(),
        client.listFbsShipments(),
        client.getBridgeStatus().catch(() => null),
      ]);
      setWebhooks(list);
      setFbsShipments(fbs);
      if (bStatus) {
        setBridgeStatus(bStatus);
        if (bStatus.auto_discovered_peer_url) {
          setBridgePeerUrl((prev) => prev || bStatus.auto_discovered_peer_url || "");
        }
      }
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [client]);

  useEffect(() => {
    let cancelled = false;
    void Promise.all([
      client.listWebhooks(),
      client.listFbsShipments(),
      client.getBridgeStatus().catch(() => null),
    ])
      .then(([list, fbs, bStatus]) => {
        if (cancelled) return;
        setWebhooks(list);
        setFbsShipments(fbs);
        if (bStatus) {
          setBridgeStatus(bStatus);
          if (bStatus.auto_discovered_peer_url) {
            setBridgePeerUrl((prev) => prev || bStatus.auto_discovered_peer_url || "");
          }
        }
        setError(null);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [client]);

  const handleConnectBridge = async () => {
    setBridgeBusy(true);
    setBridgeMessage(null);
    try {
      const next = await client.connectBridge({
        peer_base_url: bridgePeerUrl.trim() || bridgeStatus?.auto_discovered_peer_url || undefined,
        pairing_code: bridgePairingInput.trim() || undefined,
      });
      setBridgeStatus(next);
      window.dispatchEvent(new CustomEvent("bormosklad:bridge-status-changed", { detail: next }));
      setBridgeMessage("Интеграция с BormoStats подключена");
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBridgeBusy(false);
    }
  };

  const handleGeneratePairingCode = async () => {
    setBridgeBusy(true);
    try {
      const res = await client.generateBridgePairingCode();
      setGeneratedPairingCode(res.pairing_code);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBridgeBusy(false);
    }
  };

  const handleToggleBridgeOption = async (key: keyof BridgeSyncOptions) => {
    if (!bridgeStatus) return;
    const updated: BridgeSyncOptions = {
      ...bridgeStatus.sync_options,
      [key]: !bridgeStatus.sync_options[key],
    };
    try {
      const next = await client.updateBridgeOptions(updated);
      setBridgeStatus(next);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleSyncBridgeNow = async () => {
    setBridgeBusy(true);
    setBridgeMessage(null);
    try {
      const summary = await client.syncBridgeNow();
      setBridgeMessage(
        `Синхронизировано: SKU ${summary.linked_skus}, COGS ${summary.cogs_items}, OPEX ${summary.opex_items}`,
      );
      const next = await client.getBridgeStatus().catch(() => null);
      if (next) setBridgeStatus(next);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBridgeBusy(false);
    }
  };

  const handleDisconnectBridge = async () => {
    setBridgeBusy(true);
    setBridgeMessage(null);
    try {
      const next = await client.disconnectBridge();
      setBridgeStatus(next);
      window.dispatchEvent(new CustomEvent("bormosklad:bridge-status-changed", { detail: next }));
      setBridgeMessage("Интеграция отключена (все данные сохранены)");
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBridgeBusy(false);
    }
  };

  const handleCreateWebhook = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!url.trim()) return;
    try {
      await client.createWebhook({ entity_type: entityType, action, url: url.trim() });
      setUrl("");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleReplayDlq = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!dlqId.trim()) return;
    setDlqStatus(null);
    try {
      const res = await client.replayDlq(dlqId.trim());
      setDlqStatus(`Переотправлено: ${res.delivery_id}`);
      setDlqId("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleExportCml = async () => {
    try {
      const res = await client.exportCommerceMl();
      setCmlPreview(res.import_xml);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="space-y-4">
      <ErrorAlert message={error} />

      <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-base font-semibold text-slate-900">
              Интеграция с BormoStats (Аналитика и Репрайсер)
            </h3>
            <p className="text-xs text-slate-500">
              Двусторонний мост BormoBridge v1: себестоимость FIFO/AVCO, FBO-остатки, реализация и OPEX
            </p>
          </div>
          {bridgeStatus?.connected ? (
            <span className="rounded-full bg-emerald-100 px-2.5 py-0.5 text-xs font-medium text-emerald-800">
              Активно
            </span>
          ) : (
            <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-600">
              Не подключено
            </span>
          )}
        </div>

        {bridgeMessage && <p className="text-xs font-medium text-emerald-700">{bridgeMessage}</p>}

        {!bridgeStatus?.connected ? (
          <div className="space-y-2 text-sm">
            <div className="flex flex-wrap gap-2">
              <input
                aria-label="URL сервера BormoStats"
                value={bridgePeerUrl}
                onChange={(e) => setBridgePeerUrl(e.target.value)}
                placeholder={bridgeStatus?.auto_discovered_peer_url || "http://bormostats:8001"}
                className="min-w-56 flex-1 rounded-lg border border-slate-300 px-2.5 py-1.5"
              />
              <input
                aria-label="Код привязки BormoStats"
                value={bridgePairingInput}
                onChange={(e) => setBridgePairingInput(e.target.value)}
                placeholder="Код привязки (опционально)"
                className="w-56 rounded-lg border border-slate-300 px-2.5 py-1.5"
              />
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                disabled={bridgeBusy}
                onClick={() => void handleConnectBridge()}
                className="rounded-lg bg-slate-900 px-3 py-1.5 font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                ⚡ Включить интеграцию с BormoStats в 1 клик
              </button>
              <button
                type="button"
                disabled={bridgeBusy}
                onClick={() => void handleGeneratePairingCode()}
                className="rounded-lg border border-slate-300 px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
              >
                Сгенерировать код привязки
              </button>
            </div>
            {generatedPairingCode && (
              <p className="rounded bg-slate-50 p-2 font-mono text-xs text-slate-800">
                Код привязки: {generatedPairingCode}
              </p>
            )}
          </div>
        ) : (
          <div className="space-y-3 text-sm">
            <div className="flex flex-wrap items-center gap-4 text-xs text-slate-600">
              <span>
                Сервер: <strong className="text-slate-900">{bridgeStatus.peer_base_url}</strong>
              </span>
              <span>
                Организация: <strong className="text-slate-900">{bridgeStatus.peer_organization_id}</strong>
              </span>
              <span>
                Связанных SKU: <strong className="text-slate-900">{bridgeStatus.linked_skus_count}</strong>
              </span>
              <span>
                FBO-складов: <strong className="text-slate-900">{bridgeStatus.fbo_mirror_warehouses_count}</strong>
              </span>
              {bridgeStatus.peer_base_url && (
                <a
                  href={bridgeStatus.peer_base_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="font-medium text-blue-600 hover:underline"
                >
                  Открыть статистику ↗
                </a>
              )}
            </div>

            <div className="grid gap-2 sm:grid-cols-2 md:grid-cols-3">
              {(
                [
                  ["sync_cogs", "Себестоимость FIFO/AVCO"],
                  ["sync_fbo_stocks", "Зеркало остатков FBO"],
                  ["sync_realization", "Отчёты реализации"],
                  ["sync_opex_expenses", "OPEX расходы в P&L"],
                  ["sync_supply_planning", "Черновики пополнения"],
                  ["sync_pim_catalog", "Обогащение каталога PIM"],
                ] as const
              ).map(([optKey, label]) => (
                <label key={optKey} className="flex items-center gap-2 text-xs text-slate-700">
                  <input
                    type="checkbox"
                    checked={bridgeStatus.sync_options[optKey]}
                    onChange={() => void handleToggleBridgeOption(optKey)}
                  />
                  <span>{label}</span>
                </label>
              ))}
            </div>

            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                disabled={bridgeBusy}
                onClick={() => void handleSyncBridgeNow()}
                className="rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                Синхронизировать сейчас
              </button>
              <button
                type="button"
                disabled={bridgeBusy}
                onClick={() => void handleDisconnectBridge()}
                className="rounded-lg border border-rose-300 px-3 py-1.5 text-sm font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50"
              >
                Отключить интеграцию (без потери данных)
              </button>
            </div>
          </div>
        )}
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <form
          onSubmit={(e) => void handleCreateWebhook(e)}
          className="space-y-2 rounded-xl border border-slate-200 bg-white p-4"
        >
          <h3 className="text-sm font-semibold text-slate-700">Зарегистрировать вебхук</h3>
          <div className="flex flex-wrap gap-2 text-sm">
            <input
              aria-label="Сущность вебхука"
              value={entityType}
              onChange={(e) => setEntityType(e.target.value)}
              className="w-28 rounded-lg border border-slate-300 px-2 py-1.5"
            />
            <select
              aria-label="Событие вебхука"
              value={action}
              onChange={(e) => setAction(e.target.value as "CREATE" | "UPDATE" | "DELETE")}
              className="rounded-lg border border-slate-300 px-2 py-1.5"
            >
              <option value="CREATE">CREATE</option>
              <option value="UPDATE">UPDATE</option>
              <option value="DELETE">DELETE</option>
            </select>
            <input
              aria-label="URL вебхука"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://example.com/hook"
              className="flex-1 rounded-lg border border-slate-300 px-2 py-1.5"
            />
            <button
              type="submit"
              className="rounded-lg bg-slate-900 px-3 py-1.5 font-medium text-white hover:bg-slate-800"
            >
              Добавить
            </button>
          </div>
        </form>

        <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-slate-700">DLQ и CommerceML</h3>
          <form onSubmit={(e) => void handleReplayDlq(e)} className="flex gap-2 text-sm">
            <input
              aria-label="UUID записи DLQ"
              value={dlqId}
              onChange={(e) => setDlqId(e.target.value)}
              placeholder="DLQ UUID"
              className="flex-1 rounded-lg border border-slate-300 px-2 py-1.5"
            />
            <button
              type="submit"
              className="rounded-lg border border-slate-300 px-3 py-1.5 font-medium hover:bg-slate-50"
            >
              Повторить DLQ
            </button>
          </form>
          {dlqStatus && <p className="text-xs text-emerald-700">{dlqStatus}</p>}
          <button
            type="button"
            onClick={() => void handleExportCml()}
            className="rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
          >
            Экспорт CommerceML
          </button>
        </div>
      </div>

      {cmlPreview && (
        <pre className="max-h-48 overflow-auto rounded-xl border border-slate-200 bg-slate-950 p-3 text-xs text-slate-100">
          {cmlPreview}
        </pre>
      )}

      <div className="rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-700">
          Вебхуки ({webhooks.length})
        </h3>
        {webhooks.map((w) => (
          <div key={w.id} className="flex justify-between border-t border-slate-100 py-2 text-sm">
            <span>
              {w.entity_type}:{w.action}
            </span>
            <span className="font-mono text-xs text-slate-500">{w.url}</span>
          </div>
        ))}
      </div>

      <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="text-sm font-semibold text-slate-700">
          Импорт входящего УПД 5.03 XML (ON_NSCHFDOPPR)
        </h3>
        <textarea
          aria-label="XML УПД 5.03"
          rows={3}
          value={updXml}
          onChange={(e) => setUpdXml(e.target.value)}
          placeholder="Вставьте XML УПД 5.03..."
          className="w-full rounded-lg border border-slate-300 p-2 font-mono text-xs"
        />
        <button
          type="button"
          onClick={() => {
            if (!updXml.trim()) return;
            void client
              .importUpd503Xml(updXml)
              .then((res) =>
                setUpdImportStatus(
                  `Создана приёмка № ${res.doc_number} (${res.lines_count} поз.)`,
                ),
              )
              .catch((err: unknown) =>
                setError(err instanceof Error ? err.message : String(err)),
              );
          }}
          className="rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
        >
          Импортировать УПД 5.03
        </button>
        {updImportStatus && (
          <p className="text-xs font-medium text-emerald-700">{updImportStatus}</p>
        )}
      </div>

      <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="text-sm font-semibold text-slate-700">
          FBS-поставки маркетплейсов ({fbsShipments.length})
        </h3>
        <div className="flex flex-wrap gap-2">
          <input
            aria-label="UUID канала маркетплейса"
            value={fbsChannelId}
            onChange={(e) => setFbsChannelId(e.target.value)}
            placeholder="Channel UUID"
            className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
          />
          <input
            aria-label="Внешний ID поставки FBS"
            value={fbsSupplyId}
            onChange={(e) => setFbsSupplyId(e.target.value)}
            placeholder="WB-GI-123"
            className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
          />
          <input
            aria-label="Название поставки FBS"
            value={fbsName}
            onChange={(e) => setFbsName(e.target.value)}
            placeholder="Поставка FBS"
            className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
          />
          <button
            type="button"
            onClick={() => {
              if (!fbsChannelId.trim() || !fbsSupplyId.trim() || !fbsName.trim()) return;
              void client
                .createFbsShipment({
                  channel_id: fbsChannelId.trim(),
                  external_supply_id: fbsSupplyId.trim(),
                  name: fbsName.trim(),
                })
                .then(() => loadAll())
                .catch((err: unknown) =>
                  setError(err instanceof Error ? err.message : String(err)),
                );
            }}
            className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white"
          >
            Создать поставку FBS
          </button>
        </div>
        <div className="flex flex-wrap gap-2">
          <input
            aria-label="UUID заказа для SGTIN"
            value={sgtinOrderId}
            onChange={(e) => setSgtinOrderId(e.target.value)}
            placeholder="Order UUID для SGTIN"
            className="rounded-lg border border-slate-300 px-2.5 py-1 text-xs"
          />
          <input
            aria-label="Код маркировки SGTIN"
            value={sgtinCode}
            onChange={(e) => setSgtinCode(e.target.value)}
            placeholder="010460000000000121..."
            className="flex-1 rounded-lg border border-slate-300 px-2.5 py-1 text-xs"
          />
        </div>
        {fbsShipments.map((s) => (
          <div
            key={s.id}
            className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 py-1.5 text-xs"
          >
            <span>
              {s.name} ({s.external_supply_id})
            </span>
            <div className="flex items-center gap-2">
              <span className="rounded bg-slate-100 px-2 py-0.5 font-mono">{s.status}</span>
              <button
                type="button"
                onClick={() => {
                  if (!sgtinOrderId.trim() || !sgtinCode.trim()) return;
                  void client
                    .bindFbsSgtin(s.id, sgtinOrderId.trim(), [sgtinCode.trim()])
                    .then(() => {
                      setSgtinCode("");
                      return loadAll();
                    })
                    .catch((err: unknown) =>
                      setError(err instanceof Error ? err.message : String(err)),
                    );
                }}
                className="rounded border border-slate-300 px-2 py-0.5 text-xs hover:bg-slate-50"
              >
                Привязать SGTIN
              </button>
              <button
                type="button"
                onClick={() =>
                  void client
                    .getFbsStickerZpl(s.id)
                    .then((zpl) => {
                      setFbsStickerZpl(zpl);
                      return loadAll();
                    })
                    .catch((err: unknown) =>
                      setError(err instanceof Error ? err.message : String(err)),
                    )
                }
                className="rounded border border-indigo-300 bg-indigo-50 px-2 py-0.5 text-xs text-indigo-800 hover:bg-indigo-100"
              >
                ZPL-стикер
              </button>
            </div>
          </div>
        ))}
        {fbsStickerZpl && (
          <pre className="max-h-36 overflow-auto rounded-lg bg-slate-950 p-2 text-xs text-slate-100">
            {fbsStickerZpl}
          </pre>
        )}
      </div>
    </div>
  );
}

export function IamScreen({ client }: { client: ApiClient }) {
  const [employees, setEmployees] = useState<EmployeeRecord[]>([]);
  const [roles, setRoles] = useState<RoleRecord[]>([]);
  const [events, setEvents] = useState<AuditEventRecord[]>([]);
  const [error, setError] = useState<string | null>(null);

  const [roleName, setRoleName] = useState("");
  const [roleCost, setRoleCost] = useState(false);

  const [empName, setEmpName] = useState("");
  const [empLogin, setEmpLogin] = useState("");
  const [empPassword, setEmpPassword] = useState("");

  const [closedDocType, setClosedDocType] = useState("*");
  const [closedUntil, setClosedUntil] = useState("2026-01-01T00:00:00Z");

  const loadAll = useCallback(async () => {
    try {
      const [e, r, a] = await Promise.all([
        client.listEmployees(),
        client.listRoles(),
        client.listAuditEvents(),
      ]);
      setEmployees(e);
      setRoles(r);
      setEvents(a);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [client]);

  useEffect(() => {
    let cancelled = false;
    void Promise.all([client.listEmployees(), client.listRoles(), client.listAuditEvents()])
      .then(([e, r, a]) => {
        if (cancelled) return;
        setEmployees(e);
        setRoles(r);
        setEvents(a);
        setError(null);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [client]);

  const handleCreateRole = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!roleName.trim()) return;
    try {
      await client.createRole({ name: roleName.trim(), can_view_cost: roleCost });
      setRoleName("");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleCreateEmployee = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!empName.trim() || !empLogin.trim()) return;
    try {
      await client.createEmployee({
        name: empName.trim(),
        login: empLogin.trim(),
        password: empPassword || undefined,
      });
      setEmpName("");
      setEmpLogin("");
      setEmpPassword("");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleClosedPeriod = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await client.setClosedPeriod({ doc_type: closedDocType, closed_until: closedUntil });
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="space-y-4">
      <ErrorAlert message={error} />
      <div className="grid gap-4 md:grid-cols-3">
        <form
          onSubmit={(e) => void handleCreateRole(e)}
          className="space-y-2 rounded-xl border border-slate-200 bg-white p-4 text-sm"
        >
          <h3 className="font-semibold text-slate-700">Роли ({roles.length})</h3>
          <input
            aria-label="Название роли"
            value={roleName}
            onChange={(e) => setRoleName(e.target.value)}
            placeholder="Менеджер"
            className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
          />
          <label className="flex items-center gap-2 text-xs text-slate-600">
            <input
              type="checkbox"
              checked={roleCost}
              onChange={(e) => setRoleCost(e.target.checked)}
            />
            Доступ к себестоимости
          </label>
          <button
            type="submit"
            className="rounded-lg bg-slate-900 px-3 py-1.5 font-medium text-white hover:bg-slate-800"
          >
            Создать роль
          </button>
        </form>

        <form
          onSubmit={(e) => void handleCreateEmployee(e)}
          className="space-y-2 rounded-xl border border-slate-200 bg-white p-4 text-sm"
        >
          <h3 className="font-semibold text-slate-700">Новый сотрудник</h3>
          <input
            aria-label="ФИО сотрудника"
            value={empName}
            onChange={(e) => setEmpName(e.target.value)}
            placeholder="ФИО"
            className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
          />
          <input
            aria-label="Логин нового сотрудника"
            value={empLogin}
            onChange={(e) => setEmpLogin(e.target.value)}
            placeholder="Логин"
            className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
          />
          <input
            aria-label="Пароль нового сотрудника"
            type="password"
            value={empPassword}
            onChange={(e) => setEmpPassword(e.target.value)}
            placeholder="Пароль"
            className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
          />
          <button
            type="submit"
            className="rounded-lg bg-slate-900 px-3 py-1.5 font-medium text-white hover:bg-slate-800"
          >
            Создать сотрудника
          </button>
        </form>

        <form
          onSubmit={(e) => void handleClosedPeriod(e)}
          className="space-y-2 rounded-xl border border-slate-200 bg-white p-4 text-sm"
        >
          <h3 className="font-semibold text-slate-700">Дата запрета редактирования</h3>
          <input
            aria-label="Тип документа для запрета"
            value={closedDocType}
            onChange={(e) => setClosedDocType(e.target.value)}
            placeholder="*"
            className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
          />
          <input
            aria-label="Дата запрета ISO"
            value={closedUntil}
            onChange={(e) => setClosedUntil(e.target.value)}
            className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
          />
          <button
            type="submit"
            className="rounded-lg bg-slate-900 px-3 py-1.5 font-medium text-white hover:bg-slate-800"
          >
            Установить дату запрета
          </button>
        </form>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="mb-2 text-sm font-semibold text-slate-700">
            Сотрудники ({employees.length})
          </h3>
          {employees.map((emp) => (
            <div key={emp.id} className="border-t border-slate-100 py-2 text-sm">
              {emp.name} ({emp.login ?? "без логина"})
            </div>
          ))}
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="mb-2 text-sm font-semibold text-slate-700">
            Журнал аудита ({events.length})
          </h3>
          {events.slice(0, 20).map((ev) => (
            <div key={ev.id} className="border-t border-slate-100 py-1.5 text-xs">
              <span className="font-semibold">{ev.action}</span> {ev.entity_type}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

export function RefsScreen({
  client,
  warehouses,
  organizations,
  counterparties,
  onCreated,
}: {
  client: ApiClient;
  warehouses: Warehouse[];
  organizations: Organization[];
  counterparties: Counterparty[];
  onCreated: () => void;
}) {
  const [orgName, setOrgName] = useState("");
  const [whName, setWhName] = useState("");
  const [cpName, setCpName] = useState("");
  const [slotWhId, setSlotWhId] = useState(warehouses[0]?.id ?? "");
  const [slotCode, setSlotCode] = useState("");
  const [error, setError] = useState<string | null>(null);

  const [currencies, setCurrencies] = useState<
    Array<{ id: string; code: string; name: string; rate: string; multiplicity: number }>
  >([]);
  const [currCode, setCurrCode] = useState("USD");
  const [currName, setCurrName] = useState("Доллар США");
  const [currRate, setCurrRate] = useState("92.50");

  const [discounts, setDiscounts] = useState<
    Array<{ id: string; name: string; discount_type: string; discount_bps: number; active: boolean }>
  >([]);
  const [discName, setDiscName] = useState("");
  const [discBps, setDiscBps] = useState("500");

  const [reorderRules, setReorderRules] = useState<
    Array<{
      id: string;
      warehouse_id: string;
      assortment_id: string;
      min_qty: string;
      max_qty: string;
      multiple_qty: string;
      route: string;
    }>
  >([]);
  const [reorderEval, setReorderEval] = useState<
    Array<{
      rule_id: string;
      assortment_id: string;
      available_qty: string;
      order_qty: string;
      created_draft_id: string | null;
    }>
  >([]);
  const [abcXyz, setAbcXyz] = useState<
    Array<{
      assortment_id: string;
      assortment_name: string;
      revenue_minor: number;
      revenue_share_pct: string;
      abc_class: "A" | "B" | "C";
      xyz_class: "X" | "Y" | "Z";
      avg_daily_sales: string;
      days_until_stockout: string | null;
    }>
  >([]);
  const [ruleAssortId, setRuleAssortId] = useState("");
  const [ruleMin, setRuleMin] = useState("10");
  const [ruleMax, setRuleMax] = useState("50");

  const effectiveSlotWh = slotWhId || warehouses[0]?.id || "";

  const loadRefsExtra = useCallback(async () => {
    try {
      const [curList, discList, rulesList, abcList] = await Promise.all([
        client.listCurrencies(),
        client.listDiscounts(),
        client.listReorderRules(),
        client.getAbcXyzReport(),
      ]);
      setCurrencies(Array.isArray(curList) ? curList : []);
      setDiscounts(Array.isArray(discList) ? discList : []);
      setReorderRules(Array.isArray(rulesList) ? rulesList : []);
      setAbcXyz(Array.isArray(abcList) ? abcList : []);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [client]);

  useEffect(() => {
    let cancelled = false;
    void Promise.all([
      client.listCurrencies(),
      client.listDiscounts(),
      client.listReorderRules(),
      client.getAbcXyzReport(),
    ])
      .then(([curList, discList, rulesList, abcList]) => {
        if (cancelled) return;
        setCurrencies(Array.isArray(curList) ? curList : []);
        setDiscounts(Array.isArray(discList) ? discList : []);
        setReorderRules(Array.isArray(rulesList) ? rulesList : []);
        setAbcXyz(Array.isArray(abcList) ? abcList : []);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [client]);

  const handleOrg = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!orgName.trim()) return;
    try {
      await client.createOrganization({ name: orgName.trim() });
      setOrgName("");
      onCreated();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleWh = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!whName.trim()) return;
    try {
      await client.createWarehouse({ name: whName.trim() });
      setWhName("");
      onCreated();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleCp = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!cpName.trim()) return;
    try {
      await client.createCounterparty({ name: cpName.trim() });
      setCpName("");
      onCreated();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleSlot = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!effectiveSlotWh || !slotCode.trim()) return;
    try {
      await client.createInventorySlot({
        warehouse_id: effectiveSlotWh,
        code: slotCode.trim(),
      });
      setSlotCode("");
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="space-y-4">
      <ErrorAlert message={error} />
      <div className="grid gap-4 md:grid-cols-3">
        <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-slate-700">
            Организации ({organizations.length})
          </h3>
          <form onSubmit={(e) => void handleOrg(e)} className="flex gap-2">
            <input
              aria-label="Название организации"
              value={orgName}
              onChange={(e) => setOrgName(e.target.value)}
              placeholder="ООО Ромашка"
              className="flex-1 rounded-lg border border-slate-300 px-2 py-1 text-sm"
            />
            <button
              type="submit"
              className="rounded-lg bg-slate-900 px-2.5 py-1 text-xs font-medium text-white"
            >
              +
            </button>
          </form>
          {organizations.map((o) => (
            <div key={o.id} className="border-t border-slate-100 py-1.5 text-sm">
              {o.name}
            </div>
          ))}
        </div>

        <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-slate-700">Склады ({warehouses.length})</h3>
          <form onSubmit={(e) => void handleWh(e)} className="flex gap-2">
            <input
              aria-label="Название склада"
              value={whName}
              onChange={(e) => setWhName(e.target.value)}
              placeholder="Основной склад"
              className="flex-1 rounded-lg border border-slate-300 px-2 py-1 text-sm"
            />
            <button
              type="submit"
              className="rounded-lg bg-slate-900 px-2.5 py-1 text-xs font-medium text-white"
            >
              +
            </button>
          </form>
          {warehouses.map((w) => (
            <div key={w.id} className="border-t border-slate-100 py-1.5 text-sm">
              {w.name}
            </div>
          ))}
          <form onSubmit={(e) => void handleSlot(e)} className="flex gap-1 pt-2 border-t border-slate-100">
            <select
              aria-label="Склад для ячейки"
              value={effectiveSlotWh}
              onChange={(e) => setSlotWhId(e.target.value)}
              className="w-28 rounded border border-slate-300 px-1.5 py-1 text-xs"
            >
              {warehouses.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.name}
                </option>
              ))}
            </select>
            <input
              aria-label="Код адресной ячейки"
              value={slotCode}
              onChange={(e) => setSlotCode(e.target.value)}
              placeholder="A-01-01"
              className="flex-1 rounded border border-slate-300 px-2 py-1 text-xs"
            />
            <button
              type="submit"
              className="rounded border border-slate-300 px-2 py-1 text-xs hover:bg-slate-50"
            >
              Ячейка
            </button>
          </form>
        </div>

        <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-slate-700">
            Контрагенты ({counterparties.length})
          </h3>
          <form onSubmit={(e) => void handleCp(e)} className="flex gap-2">
            <input
              aria-label="Название контрагента"
              value={cpName}
              onChange={(e) => setCpName(e.target.value)}
              placeholder="ИП Поставщик"
              className="flex-1 rounded-lg border border-slate-300 px-2 py-1 text-sm"
            />
            <button
              type="submit"
              className="rounded-lg bg-slate-900 px-2.5 py-1 text-xs font-medium text-white"
            >
              +
            </button>
          </form>
          {counterparties.map((c) => (
            <div key={c.id} className="border-t border-slate-100 py-1.5 text-sm">
              {c.name}
            </div>
          ))}
        </div>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-4">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-700">
              Валюты ({currencies.length})
            </h3>
            <button
              type="button"
              onClick={() =>
                void client
                  .syncCbrRates()
                  .then(() => loadRefsExtra())
                  .catch((err: unknown) =>
                    setError(err instanceof Error ? err.message : String(err)),
                  )
              }
              className="rounded border border-slate-300 px-2 py-1 text-xs font-medium hover:bg-slate-50"
            >
              Обновить курсы ЦБ РФ
            </button>
          </div>
          <div className="flex gap-2">
            <input
              aria-label="Код валюты"
              value={currCode}
              onChange={(e) => setCurrCode(e.target.value)}
              className="w-16 rounded border border-slate-300 px-2 py-1 text-xs"
            />
            <input
              aria-label="Название валюты"
              value={currName}
              onChange={(e) => setCurrName(e.target.value)}
              className="flex-1 rounded border border-slate-300 px-2 py-1 text-xs"
            />
            <input
              aria-label="Курс валюты"
              value={currRate}
              onChange={(e) => setCurrRate(e.target.value)}
              className="w-20 rounded border border-slate-300 px-2 py-1 text-xs"
            />
            <button
              type="button"
              onClick={() =>
                void client
                  .createCurrency({ code: currCode, name: currName, rate: currRate })
                  .then(() => loadRefsExtra())
                  .catch((err: unknown) =>
                    setError(err instanceof Error ? err.message : String(err)),
                  )
              }
              className="rounded bg-slate-900 px-2.5 py-1 text-xs text-white"
            >
              +
            </button>
          </div>
          {currencies.map((c) => (
            <div key={c.id} className="flex justify-between border-t border-slate-100 py-1 text-xs">
              <span>
                {c.code} — {c.name}
              </span>
              <span className="font-mono">{c.rate}</span>
            </div>
          ))}
        </div>

        <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-slate-700">
            Скидки и бонусные программы ({discounts.length})
          </h3>
          <div className="flex gap-2">
            <input
              aria-label="Название скидки"
              value={discName}
              onChange={(e) => setDiscName(e.target.value)}
              placeholder="Скидка VIP"
              className="flex-1 rounded border border-slate-300 px-2 py-1 text-xs"
            />
            <input
              aria-label="Скидка (bps)"
              value={discBps}
              onChange={(e) => setDiscBps(e.target.value)}
              className="w-20 rounded border border-slate-300 px-2 py-1 text-xs"
            />
            <button
              type="button"
              onClick={() => {
                if (!discName.trim()) return;
                void client
                  .createDiscount({
                    name: discName.trim(),
                    discount_type: "personal",
                    discount_bps: Number.parseInt(discBps || "0", 10),
                  })
                  .then(() => {
                    setDiscName("");
                    return loadRefsExtra();
                  })
                  .catch((err: unknown) =>
                    setError(err instanceof Error ? err.message : String(err)),
                  );
              }}
              className="rounded bg-slate-900 px-2.5 py-1 text-xs text-white"
            >
              +
            </button>
          </div>
          {discounts.map((d) => (
            <div key={d.id} className="flex justify-between border-t border-slate-100 py-1 text-xs">
              <span>
                {d.name} ({d.discount_type})
              </span>
              <span className="font-mono">{(d.discount_bps / 100).toFixed(2)}%</span>
            </div>
          ))}
        </div>
      </div>

      <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-slate-700">
            Правила автозаказа Min-Max ({reorderRules.length})
          </h3>
          <button
            type="button"
            onClick={() =>
              void client
                .evaluateReorderRules({
                  warehouse_id: effectiveSlotWh || undefined,
                  auto_create_drafts: true,
                })
                .then((res) => setReorderEval(res))
                .catch((err: unknown) =>
                  setError(err instanceof Error ? err.message : String(err)),
                )
            }
            className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
          >
            Рассчитать автозаказ и создать черновики
          </button>
        </div>
        <div className="flex flex-wrap gap-2">
          <input
            aria-label="UUID товара для Min-Max"
            value={ruleAssortId}
            onChange={(e) => setRuleAssortId(e.target.value)}
            placeholder="Assortment UUID"
            className="flex-1 rounded border border-slate-300 px-2 py-1 text-xs"
          />
          <input
            aria-label="Min остаток"
            value={ruleMin}
            onChange={(e) => setRuleMin(e.target.value)}
            className="w-20 rounded border border-slate-300 px-2 py-1 text-xs"
          />
          <input
            aria-label="Max остаток"
            value={ruleMax}
            onChange={(e) => setRuleMax(e.target.value)}
            className="w-20 rounded border border-slate-300 px-2 py-1 text-xs"
          />
          <button
            type="button"
            onClick={() => {
              if (!effectiveSlotWh || !ruleAssortId.trim()) return;
              void client
                .createReorderRule({
                  warehouse_id: effectiveSlotWh,
                  assortment_id: ruleAssortId.trim(),
                  min_qty: ruleMin,
                  max_qty: ruleMax,
                })
                .then(() => loadRefsExtra())
                .catch((err: unknown) =>
                  setError(err instanceof Error ? err.message : String(err)),
                );
            }}
            className="rounded border border-slate-300 px-2.5 py-1 text-xs font-medium hover:bg-slate-50"
          >
            Добавить правило
          </button>
        </div>
        {reorderEval.length > 0 && (
          <div className="rounded-lg bg-emerald-50 p-2 text-xs text-emerald-900">
            К заказу позиций: {reorderEval.length} (заказ:{" "}
            {reorderEval.map((r) => `${r.order_qty} шт.`).join(", ")})
          </div>
        )}
      </div>

      <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="text-sm font-semibold text-slate-700">
          ABC/XYZ-анализ и прогноз вымывания ({abcXyz.length})
        </h3>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-slate-200 text-slate-500">
                <th className="py-1.5">Товар</th>
                <th className="py-1.5">ABC/XYZ</th>
                <th className="py-1.5">Доля выручки</th>
                <th className="py-1.5">Сред./день</th>
                <th className="py-1.5">Дней до нуля</th>
              </tr>
            </thead>
            <tbody>
              {abcXyz.map((row) => (
                <tr key={row.assortment_id} className="border-b border-slate-100">
                  <td className="py-1.5 font-medium">{row.assortment_name}</td>
                  <td className="py-1.5 font-mono">
                    {row.abc_class}
                    {row.xyz_class}
                  </td>
                  <td className="py-1.5 font-mono">{row.revenue_share_pct}%</td>
                  <td className="py-1.5 font-mono">{row.avg_daily_sales}</td>
                  <td className="py-1.5 font-mono">{row.days_until_stockout ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
