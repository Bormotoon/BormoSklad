import { useCallback, useEffect, useState } from "react";
import type { ApiClient, Counterparty, Organization, Warehouse } from "../../api/client";
import { ErrorAlert } from "../shared/ErrorAlert";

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
