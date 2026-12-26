import { useCallback, useEffect, useState } from "react";
import type { ApiClient, Organization, RetailShiftRecord, RetailStoreRecord, Warehouse } from "../../api/client";
import { ErrorAlert } from "../shared/ErrorAlert";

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

