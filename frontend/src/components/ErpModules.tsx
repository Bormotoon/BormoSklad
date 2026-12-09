import { useEffect, useState } from "react";
import type {
  ApiClient,
  AuditEventRecord,
  BomRecord,
  Counterparty,
  EmployeeRecord,
  Organization,
  PaymentRecord,
  ProductionOrderRecord,
  RetailStoreRecord,
  Warehouse,
  WebhookRecord,
} from "../api/client";
import { formatMinorMoney } from "../api/client";

export function FinanceScreen({ client }: { client: ApiClient }) {
  const [payments, setPayments] = useState<PaymentRecord[]>([]);
  const [pnl, setPnl] = useState<Record<string, number> | null>(null);
  const [cashflow, setCashflow] = useState<Record<string, number> | null>(null);

  useEffect(() => {
    void Promise.all([
      client.listPayments().catch(() => []),
      client.getPnlReport().catch(() => null),
      client.getCashflowReport().catch(() => null),
    ]).then(([p, pl, cf]) => {
      setPayments(p);
      setPnl(pl);
      setCashflow(cf);
    });
  }, [client]);

  return (
    <div className="space-y-4">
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
      <div className="rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-700">Платежи ({payments.length})</h3>
        <div className="divide-y divide-slate-100 text-sm">
          {payments.map((p) => (
            <div key={p.id} className="flex justify-between py-2">
              <span>{p.payment_type}</span>
              <span className="font-mono">{formatMinorMoney(p.amount_minor)}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

export function MrpScreen({ client }: { client: ApiClient }) {
  const [boms, setBoms] = useState<BomRecord[]>([]);
  const [orders, setOrders] = useState<ProductionOrderRecord[]>([]);

  useEffect(() => {
    void Promise.all([
      client.listBoms().catch(() => []),
      client.listProductionOrders().catch(() => []),
    ]).then(([b, o]) => {
      setBoms(b);
      setOrders(o);
    });
  }, [client]);

  return (
    <div className="grid gap-4 md:grid-cols-2">
      <div className="rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-700">Техкарты ({boms.length})</h3>
        {boms.map((b) => (
          <div key={b.id} className="border-t border-slate-100 py-2 text-sm">
            {b.name} — выпуск {b.output_quantity}
          </div>
        ))}
      </div>
      <div className="rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-700">
          Производственные задания ({orders.length})
        </h3>
        {orders.map((o) => (
          <div key={o.id} className="flex justify-between border-t border-slate-100 py-2 text-sm">
            <span>{o.doc_number}</span>
            <span className="rounded bg-slate-100 px-2 py-0.5 text-xs">{o.status}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

export function RetailScreen({ client }: { client: ApiClient }) {
  const [stores, setStores] = useState<RetailStoreRecord[]>([]);
  useEffect(() => {
    void client.listRetailStores().then(setStores).catch(() => setStores([]));
  }, [client]);

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4">
      <h3 className="mb-2 text-sm font-semibold text-slate-700">
        Точки продаж ({stores.length})
      </h3>
      {stores.map((s) => (
        <div key={s.id} className="border-t border-slate-100 py-2 text-sm">
          {s.name}
        </div>
      ))}
    </div>
  );
}

export function IntegrationsScreen({ client }: { client: ApiClient }) {
  const [webhooks, setWebhooks] = useState<WebhookRecord[]>([]);
  useEffect(() => {
    void client.listWebhooks().then(setWebhooks).catch(() => setWebhooks([]));
  }, [client]);

  return (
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
  );
}

export function IamScreen({ client }: { client: ApiClient }) {
  const [employees, setEmployees] = useState<EmployeeRecord[]>([]);
  const [events, setEvents] = useState<AuditEventRecord[]>([]);

  useEffect(() => {
    void Promise.all([
      client.listEmployees().catch(() => []),
      client.listAuditEvents().catch(() => []),
    ]).then(([e, a]) => {
      setEmployees(e);
      setEvents(a);
    });
  }, [client]);

  return (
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
  );
}

export function RefsScreen({
  warehouses,
  organizations,
  counterparties,
}: {
  warehouses: Warehouse[];
  organizations: Organization[];
  counterparties: Counterparty[];
}) {
  return (
    <div className="grid gap-4 md:grid-cols-3">
      <div className="rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-700">
          Организации ({organizations.length})
        </h3>
        {organizations.map((o) => (
          <div key={o.id} className="border-t border-slate-100 py-1.5 text-sm">
            {o.name}
          </div>
        ))}
      </div>
      <div className="rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-700">
          Склады ({warehouses.length})
        </h3>
        {warehouses.map((w) => (
          <div key={w.id} className="border-t border-slate-100 py-1.5 text-sm">
            {w.name}
          </div>
        ))}
      </div>
      <div className="rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-700">
          Контрагенты ({counterparties.length})
        </h3>
        {counterparties.map((c) => (
          <div key={c.id} className="border-t border-slate-100 py-1.5 text-sm">
            {c.name}
          </div>
        ))}
      </div>
    </div>
  );
}
