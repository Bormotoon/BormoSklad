import { useCallback, useEffect, useState } from "react";
import type { ApiClient, BomRecord, Organization, ProductionOrderRecord, Warehouse } from "../../api/client";
import { ErrorAlert } from "../shared/ErrorAlert";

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

