import { useCallback, useEffect, useMemo, useState } from "react";
import {
  BarChart3,
  Boxes,
  Building2,
  ExternalLink,
  Factory,
  FileText,
  Landmark,
  LogOut,
  Shield,
  Store,
  Tag,
  Warehouse as WarehouseIcon,
  Webhook,
} from "lucide-react";
import {
  ApiClient,
  type AssortmentItem,
  type BridgeStatusRecord,
  type Counterparty,
  type DocumentRecord,
  type Organization,
  type StockBalance,
  type Warehouse,
} from "./api/client";
import { CatalogScreen } from "./components/CatalogScreen";
import { DocumentsScreen } from "./components/DocumentsScreen";
import { LabelEditor } from "./components/LabelEditor";
import {
  FinanceScreen,
  IamScreen,
  IntegrationsScreen,
  MrpScreen,
  RefsScreen,
  RetailScreen,
} from "./components/ErpModules";

type RoutePath =
  | "catalog"
  | "docs"
  | "labels"
  | "refs"
  | "finance"
  | "mrp"
  | "retail"
  | "integrations"
  | "iam";

const TOKEN_STORAGE_KEY = "bormosklad_access_token";

const VALID_TABS: readonly RoutePath[] = [
  "catalog",
  "docs",
  "labels",
  "refs",
  "finance",
  "mrp",
  "retail",
  "integrations",
  "iam",
];

function readTabFromHash(): RoutePath {
  if (typeof window === "undefined") return "catalog";
  const raw = window.location.hash.replace(/^#\/?/, "");
  return (VALID_TABS as readonly string[]).includes(raw) ? (raw as RoutePath) : "catalog";
}

export function App() {
  const [tenantId, setTenantId] = useState("");
  const [login, setLogin] = useState("admin");
  const [password, setPassword] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [token, setToken] = useState<string | null>(() =>
    typeof window !== "undefined" ? window.sessionStorage.getItem(TOKEN_STORAGE_KEY) : null,
  );
  const [tab, setTab] = useState<RoutePath>(() => readTabFromHash());
  const [warehouses, setWarehouses] = useState<Warehouse[]>([]);
  const [selectedWh, setSelectedWh] = useState<string>("");
  const [organizations, setOrganizations] = useState<Organization[]>([]);
  const [counterparties, setCounterparties] = useState<Counterparty[]>([]);
  const [assortment, setAssortment] = useState<AssortmentItem[]>([]);
  const [balances, setBalances] = useState<StockBalance[]>([]);
  const [documents, setDocuments] = useState<DocumentRecord[]>([]);
  const [bridgeStatsUrl, setBridgeStatsUrl] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const handleLogout = useCallback(() => {
    window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    setToken(null);
  }, []);

  const client = useMemo(
    () => (token ? new ApiClient(token, handleLogout) : null),
    [token, handleLogout],
  );

  const navigateTab = useCallback((next: RoutePath) => {
    setTab(next);
    if (typeof window !== "undefined") {
      const targetHash = `#/${next}`;
      if (window.location.hash !== targetHash) {
        window.location.hash = targetHash;
      }
    }
  }, []);

  useEffect(() => {
    const onHashChange = () => setTab(readTabFromHash());
    const onBridgeChange = (ev: Event) => {
      const detail = (ev as CustomEvent<BridgeStatusRecord | null>).detail;
      setBridgeStatsUrl(detail?.connected && detail.peer_base_url ? detail.peer_base_url : null);
    };
    window.addEventListener("hashchange", onHashChange);
    window.addEventListener("bormosklad:bridge-status-changed", onBridgeChange);
    return () => {
      window.removeEventListener("hashchange", onHashChange);
      window.removeEventListener("bormosklad:bridge-status-changed", onBridgeChange);
    };
  }, []);

  useEffect(() => {
    if (!client) {
      setBridgeStatsUrl(null);
      return;
    }
    let cancelled = false;
    void client
      .getBridgeStatus()
      .then((st) => {
        if (!cancelled) {
          setBridgeStatsUrl(st.connected && st.peer_base_url ? st.peer_base_url : null);
        }
      })
      .catch(() => {
        if (!cancelled) setBridgeStatsUrl(null);
      });
    return () => {
      cancelled = true;
    };
  }, [client]);

  const refreshStatic = useCallback(async () => {
    if (!client) return;
    try {
      const [whs, orgs, cps, items, docs] = await Promise.all([
        client.listWarehouses(),
        client.listOrganizations(),
        client.listCounterparties(),
        client.listAssortment(),
        client.listDocuments(),
      ]);
      setWarehouses(whs);
      setOrganizations(orgs);
      setCounterparties(cps);
      setAssortment(items);
      setDocuments(docs);
      setLoadError(null);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
    }
  }, [client]);

  const refreshBalances = useCallback(async () => {
    if (!client) return;
    try {
      const bals = await client.listBalances(selectedWh || undefined);
      setBalances(bals);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
    }
  }, [client, selectedWh]);

  useEffect(() => {
    if (!client) return;
    let cancelled = false;
    void Promise.all([
      client.listWarehouses(),
      client.listOrganizations(),
      client.listCounterparties(),
      client.listAssortment(),
      client.listDocuments(),
    ])
      .then(([whs, orgs, cps, items, docs]) => {
        if (cancelled) return;
        setWarehouses(whs);
        setOrganizations(orgs);
        setCounterparties(cps);
        setAssortment(items);
        setDocuments(docs);
        setLoadError(null);
      })
      .catch((err: unknown) => {
        if (!cancelled) setLoadError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [client]);

  useEffect(() => {
    if (!client) return;
    let cancelled = false;
    void client
      .listBalances(selectedWh || undefined)
      .then((bals) => {
        if (!cancelled) setBalances(bals);
      })
      .catch((err: unknown) => {
        if (!cancelled) setLoadError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [client, selectedWh]);

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError(null);
    try {
      const t = await ApiClient.issueToken(tenantId.trim(), login.trim(), password);
      window.sessionStorage.setItem(TOKEN_STORAGE_KEY, t);
      setToken(t);
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : String(err));
    }
  };

  if (!token || !client) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 p-4">
        <form
          onSubmit={(e) => void handleLogin(e)}
          className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-6 shadow-sm"
        >
          <h1 className="text-xl font-bold text-slate-900">BormoSklad</h1>
          <p className="mt-1 text-sm text-slate-500">Вход в учётную систему</p>
          <div className="mt-4 space-y-3">
            <input
              aria-label="Tenant UUID"
              value={tenantId}
              onChange={(e) => setTenantId(e.target.value)}
              placeholder="Tenant UUID (0195...)"
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
            <input
              aria-label="Логин сотрудника"
              value={login}
              onChange={(e) => setLogin(e.target.value)}
              placeholder="Логин сотрудника"
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
            <input
              aria-label="Пароль"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Пароль"
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>
          {authError && <p className="mt-3 text-sm text-red-600">{authError}</p>}
          <button
            type="submit"
            className="mt-4 w-full rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
          >
            Войти
          </button>
        </form>
      </div>
    );
  }

  const navItems: Array<{ id: RoutePath; label: string; icon: React.ReactNode }> = [
    { id: "catalog", label: "Каталог", icon: <Boxes className="h-4 w-4" /> },
    { id: "docs", label: "Документы", icon: <FileText className="h-4 w-4" /> },
    { id: "labels", label: "Этикетки", icon: <Tag className="h-4 w-4" /> },
    { id: "refs", label: "Справочники", icon: <Building2 className="h-4 w-4" /> },
    { id: "finance", label: "Финансы", icon: <Landmark className="h-4 w-4" /> },
    { id: "mrp", label: "Производство", icon: <Factory className="h-4 w-4" /> },
    { id: "retail", label: "Розница", icon: <Store className="h-4 w-4" /> },
    { id: "integrations", label: "Интеграции", icon: <Webhook className="h-4 w-4" /> },
    { id: "iam", label: "Доступ", icon: <Shield className="h-4 w-4" /> },
  ];

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <header className="border-b border-slate-200 bg-white px-6 py-3">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-4">
            <span className="text-lg font-bold tracking-tight">BormoSklad</span>
            <nav aria-label="Основная навигация" className="flex flex-wrap gap-1 text-sm">
              {navItems.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => navigateTab(item.id)}
                  className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 font-medium ${
                    tab === item.id
                      ? "bg-slate-900 text-white"
                      : "text-slate-600 hover:bg-slate-100"
                  }`}
                >
                  {item.icon}
                  {item.label}
                </button>
              ))}
            </nav>
          </div>
          <div className="flex items-center gap-3">
            {bridgeStatsUrl && (
              <a
                href={bridgeStatsUrl}
                target="_blank"
                rel="noopener noreferrer"
                title="Открыть BormoStats в новой вкладке"
                className="inline-flex items-center gap-1.5 rounded-lg border border-blue-200 bg-blue-50 px-2.5 py-1 text-xs font-medium text-blue-700 hover:bg-blue-100"
              >
                <BarChart3 className="h-3.5 w-3.5" />
                Открыть статистику
                <ExternalLink className="h-3 w-3" />
              </a>
            )}
            <div className="flex items-center gap-1.5 text-sm">
              <WarehouseIcon className="h-4 w-4 text-slate-500" />
              <select
                aria-label="Фильтр по складу"
                value={selectedWh}
                onChange={(e) => setSelectedWh(e.target.value)}
                className="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-sm"
              >
                <option value="">Все склады</option>
                {warehouses.map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.name}
                  </option>
                ))}
              </select>
            </div>
            <button
              type="button"
              onClick={handleLogout}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50"
            >
              <LogOut className="h-3.5 w-3.5" />
              Выйти
            </button>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-7xl p-6">
        {loadError && (
          <div className="mb-4 rounded-lg border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-700">
            {loadError}
          </div>
        )}
        {tab === "catalog" && (
          <CatalogScreen
            client={client}
            items={assortment}
            balances={balances}
            onCreated={() => void refreshStatic()}
          />
        )}
        {tab === "docs" && (
          <DocumentsScreen
            client={client}
            documents={documents}
            organizations={organizations}
            counterparties={counterparties}
            warehouses={warehouses}
            selectedWarehouseId={selectedWh}
            assortment={assortment}
            onCreated={() => {
              void refreshStatic();
              void refreshBalances();
            }}
          />
        )}
        {tab === "labels" && <LabelEditor client={client} />}
        {tab === "refs" && (
          <RefsScreen
            client={client}
            warehouses={warehouses}
            organizations={organizations}
            counterparties={counterparties}
            onCreated={() => void refreshStatic()}
          />
        )}
        {tab === "finance" && (
          <FinanceScreen
            client={client}
            organizations={organizations}
            counterparties={counterparties}
          />
        )}
        {tab === "mrp" && (
          <MrpScreen
            client={client}
            warehouses={warehouses}
            organizations={organizations}
          />
        )}
        {tab === "retail" && (
          <RetailScreen
            client={client}
            warehouses={warehouses}
            organizations={organizations}
          />
        )}
        {tab === "integrations" && <IntegrationsScreen client={client} />}
        {tab === "iam" && <IamScreen client={client} />}
      </main>
    </div>
  );
}
