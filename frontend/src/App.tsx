import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import {
  QueryClient,
  QueryClientProvider,
  useInfiniteQuery,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  createHashHistory,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
  useNavigate,
  useRouterState,
} from "@tanstack/react-router";
import {
  Activity,
  BarChart3,
  Boxes,
  Building2,
  ExternalLink,
  Factory,
  FileSpreadsheet,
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
  type BridgeStatusRecord,
  type Counterparty,
  type Organization,
  type StockBalance,
  type Warehouse,
} from "./api/client";
import { CatalogScreen } from "./components/CatalogScreen";
import { DocumentsScreen } from "./components/DocumentsScreen";
import { LabelEditor } from "./components/LabelEditor";

const FinanceScreen = lazy(() =>
  import("./features/finance/FinanceScreen").then((m) => ({ default: m.FinanceScreen })),
);
const MrpScreen = lazy(() =>
  import("./features/mrp/MrpScreen").then((m) => ({ default: m.MrpScreen })),
);
const RetailScreen = lazy(() =>
  import("./features/retail/RetailScreen").then((m) => ({ default: m.RetailScreen })),
);
const IntegrationsScreen = lazy(() =>
  import("./features/integrations/IntegrationsScreen").then((m) => ({
    default: m.IntegrationsScreen,
  })),
);
const IamScreen = lazy(() =>
  import("./features/iam/IamScreen").then((m) => ({ default: m.IamScreen })),
);
const RefsScreen = lazy(() =>
  import("./features/refs/RefsScreen").then((m) => ({ default: m.RefsScreen })),
);
const ReportsScreen = lazy(() =>
  import("./features/reports/ReportsScreen").then((m) => ({ default: m.ReportsScreen })),
);
const ProductDetailScreen = lazy(() =>
  import("./features/catalog/ProductDetailScreen").then((m) => ({
    default: m.ProductDetailScreen,
  })),
);
const DocumentDetailScreen = lazy(() =>
  import("./features/documents/DocumentDetailScreen").then((m) => ({
    default: m.DocumentDetailScreen,
  })),
);

const TOKEN_STORAGE_KEY = "bormosklad_access_token";

interface AppShellContextValue {
  client: ApiClient;
  warehouses: Warehouse[];
  selectedWh: string;
  organizations: Organization[];
  counterparties: Counterparty[];
  balances: StockBalance[];
  refreshStatic: () => void;
  refreshBalances: () => void;
}

// Simple module-level bridge so TanStack Router route elements access current auth shell state cleanly.
let _activeShell: AppShellContextValue | null = null;

function useShell(): AppShellContextValue {
  if (!_activeShell) {
    throw new Error("AppShell context unavailable");
  }
  return _activeShell;
}

function LazyFallback() {
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-6 text-sm text-slate-500">
      Загрузка модуля...
    </div>
  );
}

function CatalogRouteView() {
  const shell = useShell();
  const navigate = useNavigate();
  const catalogQuery = useInfiniteQuery({
    queryKey: ["catalog", "assortment-page"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => shell.client.listAssortmentPage(50, pageParam),
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
  const items = useMemo(
    () =>
      (catalogQuery.data?.pages ?? []).flatMap((p) => (Array.isArray(p?.items) ? p.items : [])),
    [catalogQuery.data],
  );
  return (
    <CatalogScreen
      client={shell.client}
      items={items}
      balances={shell.balances}
      hasNextPage={catalogQuery.hasNextPage}
      isFetchingNextPage={catalogQuery.isFetchingNextPage}
      onLoadMore={() => void catalogQuery.fetchNextPage()}
      onOpenDetail={(id) => void navigate({ to: "/catalog/$id", params: { id } })}
      onCreated={() => {
        void catalogQuery.refetch();
        shell.refreshStatic();
      }}
    />
  );
}

function ProductDetailRouteView() {
  const shell = useShell();
  const navigate = useNavigate();
  const { id } = productDetailRoute.useParams();
  return (
    <Suspense fallback={<LazyFallback />}>
      <ProductDetailScreen
        client={shell.client}
        productId={id}
        onBack={() => void navigate({ to: "/catalog" })}
      />
    </Suspense>
  );
}

function DocumentsRouteView() {
  const shell = useShell();
  const navigate = useNavigate();
  const docsQuery = useInfiniteQuery({
    queryKey: ["documents", "page"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => shell.client.listDocumentsPage(undefined, 50, pageParam),
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
  const assortmentQuery = useQuery({
    queryKey: ["catalog", "all-for-docs"],
    queryFn: () => shell.client.listAssortment(200),
  });
  const documents = useMemo(
    () => (docsQuery.data?.pages ?? []).flatMap((p) => (Array.isArray(p?.items) ? p.items : [])),
    [docsQuery.data],
  );
  return (
    <DocumentsScreen
      client={shell.client}
      documents={documents}
      organizations={shell.organizations}
      counterparties={shell.counterparties}
      warehouses={shell.warehouses}
      selectedWarehouseId={shell.selectedWh}
      assortment={assortmentQuery.data ?? []}
      hasNextPage={docsQuery.hasNextPage}
      isFetchingNextPage={docsQuery.isFetchingNextPage}
      onLoadMore={() => void docsQuery.fetchNextPage()}
      onOpenDetail={(id) => void navigate({ to: "/documents/$id", params: { id } })}
      onCreated={() => {
        void docsQuery.refetch();
        shell.refreshStatic();
        shell.refreshBalances();
      }}
    />
  );
}

function DocumentDetailRouteView() {
  const shell = useShell();
  const navigate = useNavigate();
  const { id } = documentDetailRoute.useParams();
  return (
    <Suspense fallback={<LazyFallback />}>
      <DocumentDetailScreen
        client={shell.client}
        documentId={id}
        onBack={() => void navigate({ to: "/documents" })}
      />
    </Suspense>
  );
}

function ReportsRouteView() {
  const shell = useShell();
  return (
    <Suspense fallback={<LazyFallback />}>
      <ReportsScreen client={shell.client} />
    </Suspense>
  );
}

function FinanceRouteView() {
  const shell = useShell();
  return (
    <Suspense fallback={<LazyFallback />}>
      <FinanceScreen
        client={shell.client}
        organizations={shell.organizations}
        counterparties={shell.counterparties}
      />
    </Suspense>
  );
}

function MrpRouteView() {
  const shell = useShell();
  return (
    <Suspense fallback={<LazyFallback />}>
      <MrpScreen
        client={shell.client}
        warehouses={shell.warehouses}
        organizations={shell.organizations}
      />
    </Suspense>
  );
}

function RetailRouteView() {
  const shell = useShell();
  return (
    <Suspense fallback={<LazyFallback />}>
      <RetailScreen
        client={shell.client}
        warehouses={shell.warehouses}
        organizations={shell.organizations}
      />
    </Suspense>
  );
}

function IntegrationsRouteView() {
  const shell = useShell();
  return (
    <Suspense fallback={<LazyFallback />}>
      <IntegrationsScreen client={shell.client} />
    </Suspense>
  );
}

function IamRouteView() {
  const shell = useShell();
  return (
    <Suspense fallback={<LazyFallback />}>
      <IamScreen client={shell.client} />
    </Suspense>
  );
}

function RefsRouteView() {
  const shell = useShell();
  return (
    <Suspense fallback={<LazyFallback />}>
      <RefsScreen
        client={shell.client}
        warehouses={shell.warehouses}
        organizations={shell.organizations}
        counterparties={shell.counterparties}
        onCreated={shell.refreshStatic}
      />
    </Suspense>
  );
}

function LabelsRouteView() {
  const shell = useShell();
  return <LabelEditor client={shell.client} />;
}

const rootRoute = createRootRoute({
  component: () => <Outlet />,
});

const indexRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  component: CatalogRouteView,
});

const catalogRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/catalog",
  component: CatalogRouteView,
});

const productDetailRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/catalog/$id",
  component: ProductDetailRouteView,
});

const documentsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/documents",
  component: DocumentsRouteView,
});

const documentDetailRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/documents/$id",
  component: DocumentDetailRouteView,
});

const reportsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/reports",
  component: ReportsRouteView,
});

const financeRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/finance",
  component: FinanceRouteView,
});

const mrpRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/mrp",
  component: MrpRouteView,
});

const retailRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/retail",
  component: RetailRouteView,
});

const integrationsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/integrations",
  component: IntegrationsRouteView,
});

const iamRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/iam",
  component: IamRouteView,
});

const labelsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/labels",
  component: LabelsRouteView,
});

const refsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/refs",
  component: RefsRouteView,
});

const routeTree = rootRoute.addChildren([
  indexRoute,
  catalogRoute,
  productDetailRoute,
  documentsRoute,
  documentDetailRoute,
  reportsRoute,
  financeRoute,
  mrpRoute,
  retailRoute,
  integrationsRoute,
  iamRoute,
  labelsRoute,
  refsRoute,
]);

export function createAppRouter(initialPath?: string) {
  if (typeof window === "undefined" || initialPath !== undefined) {
    return createRouter({
      routeTree,
      history: createMemoryHistory({ initialEntries: [initialPath ?? "/catalog"] }),
    });
  }
  return createRouter({ routeTree, history: createHashHistory() });
}

function LiveNavBar({
  warehouses,
  selectedWh,
  onSelectWh,
  bridgeStatsUrl,
  sseLive,
  onLogout,
  router,
}: {
  warehouses: Warehouse[];
  selectedWh: string;
  onSelectWh: (id: string) => void;
  bridgeStatsUrl: string | null;
  sseLive: boolean;
  onLogout: () => void;
  router: ReturnType<typeof createAppRouter>;
}) {
  const pathname = useRouterState({ router, select: (s) => s.location.pathname });
  const navItems: Array<{ to: string; label: string; icon: ReactNode }> = [
    { to: "/catalog", label: "Каталог", icon: <Boxes className="h-4 w-4" /> },
    { to: "/documents", label: "Документы", icon: <FileText className="h-4 w-4" /> },
    { to: "/reports", label: "Отчёты", icon: <FileSpreadsheet className="h-4 w-4" /> },
    { to: "/finance", label: "Деньги", icon: <Landmark className="h-4 w-4" /> },
    { to: "/mrp", label: "Производство", icon: <Factory className="h-4 w-4" /> },
    { to: "/retail", label: "Розница", icon: <Store className="h-4 w-4" /> },
    { to: "/integrations", label: "Интеграции", icon: <Webhook className="h-4 w-4" /> },
    { to: "/iam", label: "Доступ", icon: <Shield className="h-4 w-4" /> },
    { to: "/labels", label: "Этикетки", icon: <Tag className="h-4 w-4" /> },
    { to: "/refs", label: "Справочники", icon: <Building2 className="h-4 w-4" /> },
  ];
  return (
    <header className="sticky top-0 z-10 border-b border-slate-200 bg-white">
      <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-6 py-3">
        <div className="flex flex-wrap items-center gap-4">
          <span className="text-lg font-bold tracking-tight text-slate-900">BormoSklad</span>
          <nav className="flex flex-wrap gap-1" aria-label="Основная навигация">
            {navItems.map((item) => {
              const active =
                pathname === item.to ||
                (item.to === "/catalog" && pathname === "/") ||
                pathname.startsWith(`${item.to}/`);
              return (
                <button
                  key={item.to}
                  type="button"
                  onClick={() => void router.navigate({ to: item.to })}
                  className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-sm font-medium ${
                    active ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100"
                  }`}
                >
                  {item.icon}
                  {item.label}
                </button>
              );
            })}
          </nav>
        </div>
        <div className="flex items-center gap-3">
          <span
            title={sseLive ? "Живой канал событий SSE подключён" : "SSE ожидает подключения"}
            className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ${
              sseLive ? "bg-emerald-50 text-emerald-700" : "bg-slate-100 text-slate-500"
            }`}
          >
            <Activity className="h-3 w-3" />
            {sseLive ? "Live" : "Offline"}
          </span>
          {bridgeStatsUrl && (
            <a
              href={bridgeStatsUrl}
              target="_blank"
              rel="noopener noreferrer"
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
              onChange={(e) => onSelectWh(e.target.value)}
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
            onClick={onLogout}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50"
          >
            <LogOut className="h-3.5 w-3.5" />
            Выйти
          </button>
        </div>
      </div>
    </header>
  );
}

function AuthenticatedApp({
  client,
  onLogout,
  initialPath,
}: {
  client: ApiClient;
  onLogout: () => void;
  initialPath?: string;
}) {
  const queryClient = useQueryClient();
  const [selectedWh, setSelectedWh] = useState<string>("");
  const [warehouses, setWarehouses] = useState<Warehouse[]>([]);
  const [organizations, setOrganizations] = useState<Organization[]>([]);
  const [counterparties, setCounterparties] = useState<Counterparty[]>([]);
  const [balances, setBalances] = useState<StockBalance[]>([]);
  const [bridgeStatsUrl, setBridgeStatsUrl] = useState<string | null>(null);
  const [sseLive, setSseLive] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const router = useMemo(() => createAppRouter(initialPath), [initialPath]);

  const refreshStatic = useCallback(async () => {
    try {
      const [whs, orgs, cps] = await Promise.all([
        client.listWarehouses(),
        client.listOrganizations(),
        client.listCounterparties(),
      ]);
      setWarehouses(whs);
      setOrganizations(orgs);
      setCounterparties(cps);
      setLoadError(null);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
    }
  }, [client]);

  const refreshBalances = useCallback(async () => {
    try {
      const bals = await client.listBalances(selectedWh || undefined);
      setBalances(bals);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
    }
  }, [client, selectedWh]);

  useEffect(() => {
    void refreshStatic();
  }, [refreshStatic]);

  useEffect(() => {
    void refreshBalances();
  }, [refreshBalances]);

  useEffect(() => {
    const onBridgeChange = (ev: Event) => {
      const detail = (ev as CustomEvent<BridgeStatusRecord | null>).detail;
      setBridgeStatsUrl(detail?.connected && detail.peer_base_url ? detail.peer_base_url : null);
    };
    window.addEventListener("bormosklad:bridge-status-changed", onBridgeChange);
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
      window.removeEventListener("bormosklad:bridge-status-changed", onBridgeChange);
    };
  }, [client]);

  // Live SSE background task indicator via single-use ticket.
  useEffect(() => {
    if (typeof EventSource === "undefined") return;
    let cancelled = false;
    let es: EventSource | null = null;
    void client
      .issueSseTicket()
      .then(({ ticket }) => {
        if (cancelled) return;
        es = new EventSource(`/api/v2/events/stream?ticket=${encodeURIComponent(ticket)}`);
        es.onopen = () => setSseLive(true);
        es.onerror = () => setSseLive(false);
        es.addEventListener("update", () => {
          void queryClient.invalidateQueries({ queryKey: ["reports"] });
        });
      })
      .catch(() => {
        if (!cancelled) setSseLive(false);
      });
    return () => {
      cancelled = true;
      es?.close();
    };
  }, [client, queryClient]);

  _activeShell = {
    client,
    warehouses,
    selectedWh,
    organizations,
    counterparties,
    balances,
    refreshStatic: () => void refreshStatic(),
    refreshBalances: () => void refreshBalances(),
  };

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <LiveNavBar
        warehouses={warehouses}
        selectedWh={selectedWh}
        onSelectWh={setSelectedWh}
        bridgeStatsUrl={bridgeStatsUrl}
        sseLive={sseLive}
        onLogout={onLogout}
        router={router}
      />
      <main className="mx-auto max-w-7xl p-6">
        {loadError && (
          <div className="mb-4 rounded-lg border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-700">
            {loadError}
          </div>
        )}
        <RouterProvider router={router} />
      </main>
    </div>
  );
}

export function App({ initialPath }: { initialPath?: string } = {}) {
  const [tenantId, setTenantId] = useState("");
  const [login, setLogin] = useState("admin");
  const [password, setPassword] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [token, setToken] = useState<string | null>(() =>
    typeof window !== "undefined" ? window.sessionStorage.getItem(TOKEN_STORAGE_KEY) : null,
  );

  const queryClient = useMemo(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            retry: 1,
            refetchOnWindowFocus: false,
          },
        },
      }),
    [],
  );

  const handleLogout = useCallback(() => {
    window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    queryClient.clear();
    setToken(null);
  }, [queryClient]);

  const client = useMemo(
    () => (token ? new ApiClient(token, handleLogout) : null),
    [token, handleLogout],
  );

  if (!client) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 p-6">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setAuthError(null);
            void ApiClient.issueToken(tenantId.trim(), login.trim(), password)
              .then((accessToken) => {
                window.sessionStorage.setItem(TOKEN_STORAGE_KEY, accessToken);
                setToken(accessToken);
                setPassword("");
              })
              .catch((err: unknown) =>
                setAuthError(err instanceof Error ? err.message : String(err)),
              );
          }}
          className="w-full max-w-md space-y-4 rounded-2xl border border-slate-200 bg-white p-6 shadow-sm"
        >
          <h1 className="text-xl font-bold text-slate-900">BormoSklad</h1>
          <p className="text-sm text-slate-500">Вход в рабочее пространство склада</p>
          {authError && (
            <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
              {authError}
            </div>
          )}
          <label className="block text-sm">
            <span className="text-slate-600">Tenant UUID</span>
            <input
              required
              value={tenantId}
              onChange={(e) => setTenantId(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              placeholder="019..."
            />
          </label>
          <label className="block text-sm">
            <span className="text-slate-600">Логин сотрудника</span>
            <input
              required
              value={login}
              onChange={(e) => setLogin(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </label>
          <label className="block text-sm">
            <span className="text-slate-600">Пароль</span>
            <input
              required
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </label>
          <button
            type="submit"
            className="w-full rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
          >
            Войти
          </button>
        </form>
      </div>
    );
  }

  return (
    <QueryClientProvider client={queryClient}>
      <AuthenticatedApp client={client} onLogout={handleLogout} initialPath={initialPath} />
    </QueryClientProvider>
  );
}
