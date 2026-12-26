import { useCallback, useEffect, useState } from "react";
import type { ApiClient, AuditEventRecord, EmployeeRecord, RoleRecord } from "../../api/client";
import { ErrorAlert } from "../shared/ErrorAlert";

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

