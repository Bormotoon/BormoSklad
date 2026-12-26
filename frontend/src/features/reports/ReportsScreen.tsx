import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import type { ApiClient } from "../../api/client";
import { formatMinorMoney } from "../../api/client";
import { ErrorAlert } from "../shared/ErrorAlert";

type ReportTab = "balances" | "profit" | "turnover" | "settlements" | "abc";

export function ReportsScreen({ client }: { client: ApiClient }) {
  const [tab, setTab] = useState<ReportTab>("balances");

  const balancesQuery = useQuery({
    queryKey: ["reports", "balances"],
    queryFn: () => client.getStockBalances(),
    enabled: tab === "balances",
  });

  const profitQuery = useQuery({
    queryKey: ["reports", "profit"],
    queryFn: () => client.getProfitabilityReport(),
    enabled: tab === "profit",
  });

  const turnoverQuery = useQuery({
    queryKey: ["reports", "turnover"],
    queryFn: () => client.getTurnoverReport(),
    enabled: tab === "turnover",
  });

  const settlementsQuery = useQuery({
    queryKey: ["reports", "settlements"],
    queryFn: () => client.getSettlementsReport(),
    enabled: tab === "settlements",
  });

  const abcQuery = useQuery({
    queryKey: ["reports", "abc"],
    queryFn: () => client.getAbcXyzReport(),
    enabled: tab === "abc",
  });

  const activeErr =
    balancesQuery.error ||
    profitQuery.error ||
    turnoverQuery.error ||
    settlementsQuery.error ||
    abcQuery.error;

  const tabs: Array<{ id: ReportTab; label: string }> = [
    { id: "balances", label: "Остатки" },
    { id: "profit", label: "Прибыльность" },
    { id: "turnover", label: "Обороты" },
    { id: "settlements", label: "Взаиморасчёты" },
    { id: "abc", label: "ABC-XYZ" },
  ];

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-xl font-semibold text-slate-900">Отчёты и аналитика</h2>
        <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="Разделы отчётов">
          {tabs.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={tab === t.id}
              onClick={() => setTab(t.id)}
              className={`rounded-lg px-3 py-1.5 text-sm font-medium ${
                tab === t.id
                  ? "bg-slate-900 text-white"
                  : "border border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>
      </div>

      <ErrorAlert message={activeErr instanceof Error ? activeErr.message : null} />

      <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
        {tab === "balances" && (
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-200 bg-slate-50 text-xs uppercase text-slate-500">
              <tr>
                <th className="px-4 py-2">Товар</th>
                <th className="px-4 py-2 text-right">Остаток</th>
                <th className="px-4 py-2 text-right">Резерв</th>
                <th className="px-4 py-2 text-right">В пути</th>
                <th className="px-4 py-2 text-right">Доступно</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {(balancesQuery.data ?? []).map((row, idx) => (
                <tr key={`${row.warehouse_id}-${row.assortment_id}-${idx}`}>
                  <td className="px-4 py-2 font-medium text-slate-900">
                    {row.assortment_name ?? row.assortment_id}
                  </td>
                  <td className="px-4 py-2 text-right tabular-nums">{row.stock_qty}</td>
                  <td className="px-4 py-2 text-right tabular-nums">{row.reserve_qty}</td>
                  <td className="px-4 py-2 text-right tabular-nums">{row.intransit_qty}</td>
                  <td className="px-4 py-2 text-right font-semibold tabular-nums">
                    {row.available_qty}
                  </td>
                </tr>
              ))}
              {!balancesQuery.isLoading && (balancesQuery.data ?? []).length === 0 && (
                <tr>
                  <td colSpan={5} className="px-4 py-6 text-center text-slate-500">
                    Нет данных по остаткам
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        )}

        {tab === "profit" && (
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-200 bg-slate-50 text-xs uppercase text-slate-500">
              <tr>
                <th className="px-4 py-2">Позиция</th>
                <th className="px-4 py-2 text-right">Выручка</th>
                <th className="px-4 py-2 text-right">Себестоимость</th>
                <th className="px-4 py-2 text-right">Прибыль</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {(profitQuery.data ?? []).map((row, idx) => (
                <tr key={`${row.group_id ?? "none"}-${idx}`}>
                  <td className="px-4 py-2 font-medium">{row.group_name}</td>
                  <td className="px-4 py-2 text-right tabular-nums">
                    {formatMinorMoney(row.revenue_minor)}
                  </td>
                  <td className="px-4 py-2 text-right tabular-nums">
                    {row.cogs_minor != null ? formatMinorMoney(row.cogs_minor) : "—"}
                  </td>
                  <td className="px-4 py-2 text-right font-semibold tabular-nums">
                    {row.profit_minor != null ? formatMinorMoney(row.profit_minor) : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        {tab === "turnover" && (
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-200 bg-slate-50 text-xs uppercase text-slate-500">
              <tr>
                <th className="px-4 py-2">Товар</th>
                <th className="px-4 py-2 text-right">Приход</th>
                <th className="px-4 py-2 text-right">Расход</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {(turnoverQuery.data ?? []).map((row, idx) => (
                <tr key={`${row.assortment_id}-${idx}`}>
                  <td className="px-4 py-2 font-medium">{row.assortment_name}</td>
                  <td className="px-4 py-2 text-right tabular-nums">{row.inward_qty}</td>
                  <td className="px-4 py-2 text-right tabular-nums">{row.outward_qty}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        {tab === "settlements" && (
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-200 bg-slate-50 text-xs uppercase text-slate-500">
              <tr>
                <th className="px-4 py-2">Контрагент</th>
                <th className="px-4 py-2 text-right">Отгрузки</th>
                <th className="px-4 py-2 text-right">Приёмки</th>
                <th className="px-4 py-2 text-right">Баланс</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {(settlementsQuery.data ?? []).map((row) => (
                <tr key={row.counterparty_id}>
                  <td className="px-4 py-2 font-medium">{row.counterparty_name}</td>
                  <td className="px-4 py-2 text-right tabular-nums">
                    {formatMinorMoney(row.demands_minor)}
                  </td>
                  <td className="px-4 py-2 text-right tabular-nums">
                    {formatMinorMoney(row.supplies_minor)}
                  </td>
                  <td className="px-4 py-2 text-right font-semibold tabular-nums">
                    {formatMinorMoney(row.balance_minor)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        {tab === "abc" && (
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-200 bg-slate-50 text-xs uppercase text-slate-500">
              <tr>
                <th className="px-4 py-2">Товар</th>
                <th className="px-4 py-2 text-center">ABC</th>
                <th className="px-4 py-2 text-center">XYZ</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {(abcQuery.data ?? []).map((row, idx) => (
                <tr key={`${row.assortment_id ?? idx}`}>
                  <td className="px-4 py-2 font-medium">{row.assortment_name ?? row.assortment_id}</td>
                  <td className="px-4 py-2 text-center font-semibold">{row.abc_class ?? "—"}</td>
                  <td className="px-4 py-2 text-center font-semibold">{row.xyz_class ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}
