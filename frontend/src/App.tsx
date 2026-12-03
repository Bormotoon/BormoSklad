import { useCallback, useEffect, useMemo, useState } from "react";
import { Boxes, FileText, LogOut, Tag, Warehouse as WarehouseIcon } from "lucide-react";
import {
  ApiClient,
  type AssortmentItem,
  type DocumentRecord,
  type Organization,
  type StockBalance,
  type Warehouse,
} from "./api/client";
import { CatalogScreen } from "./components/CatalogScreen";
import { DocumentsScreen } from "./components/DocumentsScreen";
import { LabelEditor } from "./components/LabelEditor";

export function App() {
  const [tenantId, setTenantId] = useState("");
  const [login, setLogin] = useState("admin");
  const [password, setPassword] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [tab, setTab] = useState<"catalog" | "docs" | "labels">("catalog");
  const [warehouses, setWarehouses] = useState<Warehouse[]>([]);
  const [selectedWh, setSelectedWh] = useState<string>("");
  const [organizations, setOrganizations] = useState<Organization[]>([]);
  const [assortment, setAssortment] = useState<AssortmentItem[]>([]);
  const [balances, setBalances] = useState<StockBalance[]>([]);
  const [documents, setDocuments] = useState<DocumentRecord[]>([]);

  const client = useMemo(() => (token ? new ApiClient(token) : null), [token]);

  const refresh = useCallback(async () => {
    if (!client) return;
    const [whs, orgs, items, bals, docs] = await Promise.all([
      client.listWarehouses(),
      client.listOrganizations(),
      client.listAssortment(),
      client.listBalances(selectedWh || undefined),
      client.listDocuments(),
    ]);
    setWarehouses(whs);
    setOrganizations(orgs);
    setAssortment(items);
    setBalances(bals);
    setDocuments(docs);
  }, [client, selectedWh]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const handleLogin = async () => {
    setAuthError(null);
    try {
      const t = await ApiClient.issueToken(tenantId.trim(), login.trim(), password);
      setToken(t);
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : String(err));
    }
  };

  if (!token || !client) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 p-4">
        <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
          <h1 className="text-xl font-bold text-slate-900">BormoSklad</h1>
          <p className="mt-1 text-sm text-slate-500">Вход в учётную систему</p>
          <div className="mt-4 space-y-3">
            <input
              value={tenantId}
              onChange={(e) => setTenantId(e.target.value)}
              placeholder="Tenant UUID (0195...)"
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
            <input
              value={login}
              onChange={(e) => setLogin(e.target.value)}
              placeholder="Логин сотрудника"
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Пароль"
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>
          {authError && <p className="mt-3 text-sm text-red-600">{authError}</p>}
          <button
            type="button"
            onClick={handleLogin}
            className="mt-4 w-full rounded-lg bg-slate-900 py-2 text-sm font-medium text-white hover:bg-slate-800"
          >
            Войти
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-slate-50">
      <header className="border-b border-slate-200 bg-white px-6 py-3">
        <div className="mx-auto flex max-w-6xl items-center justify-between">
          <div className="flex items-center gap-6">
            <span className="text-lg font-bold text-slate-900">BormoSklad</span>
            <nav className="flex gap-2">
              <button
                type="button"
                onClick={() => setTab("catalog")}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium ${
                  tab === "catalog" ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100"
                }`}
              >
                <Boxes className="h-4 w-4" /> Товары и остатки
              </button>
              <button
                type="button"
                onClick={() => setTab("docs")}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium ${
                  tab === "docs" ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100"
                }`}
              >
                <FileText className="h-4 w-4" /> Документы
              </button>
              <button
                type="button"
                onClick={() => setTab("labels")}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium ${
                  tab === "labels" ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100"
                }`}
              >
                <Tag className="h-4 w-4" /> Этикетки
              </button>
            </nav>
          </div>
          <div className="flex items-center gap-3 text-sm">
            <WarehouseIcon className="h-4 w-4 text-slate-500" />
            <select
              value={selectedWh}
              onChange={(e) => setSelectedWh(e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1 text-sm"
            >
              <option value="">Все склады</option>
              {warehouses.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.name}
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={() => setToken(null)}
              title="Выйти"
              className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900"
            >
              <LogOut className="h-4 w-4" />
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-6xl p-6">
        {tab === "catalog" ? (
          <CatalogScreen items={assortment} balances={balances} />
        ) : tab === "docs" ? (
          <DocumentsScreen
            client={client}
            documents={documents}
            organizations={organizations}
            warehouses={warehouses}
            selectedWarehouseId={selectedWh}
            assortment={assortment}
            onCreated={() => void refresh()}
          />
        ) : (
          <LabelEditor client={client} />
        )}
      </main>
    </div>
  );
}
