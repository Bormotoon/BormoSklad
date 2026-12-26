import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { ApiClient, formatMinorMoney, parseDecimalToMicros } from "./api/client";
import { initVendorWidget } from "./sdk/vendorWidgetSdk";
import { App } from "./App";
import { LabelEditor } from "./components/LabelEditor";
import { FinanceScreen, IntegrationsScreen, RefsScreen } from "./components/ErpModules";
import { DocumentsScreen } from "./components/DocumentsScreen";

describe("BormoSklad Frontend", () => {
  it("parses scientific notation and comma decimals without crashing", () => {
    expect(parseDecimalToMicros("1e-6")).toBe(1n);
    expect(parseDecimalToMicros("12,50")).toBe(12_500_000n);
    expect(parseDecimalToMicros("bad")).toBe(0n);
    expect(formatMinorMoney(1234500)).toContain("123.45");
  });

  it("enforces parentOrigin on vendorWidgetSdk postMessage", () => {
    const onCtx = vi.fn();
    const cleanup = initVendorWidget(onCtx, "https://trusted.example");
    expect(() => initVendorWidget(onCtx, "*")).toThrow();
    expect(() => initVendorWidget(onCtx, "")).toThrow();
    window.dispatchEvent(
      new MessageEvent("message", {
        origin: "https://evil.example",
        data: { name: "Open", extensionPoint: "demand" },
      }),
    );
    expect(onCtx).not.toHaveBeenCalled();
    window.dispatchEvent(
      new MessageEvent("message", {
        origin: "https://trusted.example",
        data: { name: "Open", extensionPoint: "demand" },
      }),
    );
    expect(onCtx).toHaveBeenCalledTimes(1);
    cleanup();
  });

  it("renders login form with accessible labels", () => {
    render(<App />);
    expect(screen.getByLabelText("Tenant UUID")).toBeInTheDocument();
    expect(screen.getByLabelText("Логин сотрудника")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Войти" })).toBeInTheDocument();
  });

  it("uses after_id pagination and exact backend URLs for DLQ and audit", async () => {
    const urls: string[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      urls.push(url);
      if (url.includes("/catalog/assortment") || url.includes("/documents")) {
        const isPage2 = url.includes("after_id=cur-1");
        return new Response(
          JSON.stringify({
            items: [{ id: isPage2 ? "id-2" : "id-1", name: "Item" }],
            next_cursor: isPage2 ? null : "cur-1",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    try {
      const api = new ApiClient("test-token");
      const items = await api.listAssortment(200);
      expect(items).toHaveLength(2);
      const docs = await api.listDocuments();
      expect(docs).toHaveLength(2);
      await api.replayDlq("dlq-123");
      await api.listAuditEvents();
      expect(urls).toContain("/api/v2/catalog/assortment?limit=200&after_id=cur-1");
      expect(urls).toContain("/api/v2/documents?limit=200&after_id=cur-1");
      expect(urls).toContain("/api/v2/integrations/webhooks/dlq/dlq-123/replay");
      expect(urls).toContain("/api/v2/iam/audit");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("renders LabelEditor millimeter preview canvas", () => {
    const api = new ApiClient("test-token");
    render(<LabelEditor client={api} />);
    expect(screen.getByTestId("label-preview-canvas")).toBeInTheDocument();
    expect(screen.getByText(/Превью этикетки \(58 × 40 мм\)/)).toBeInTheDocument();
  });

  it("submits new organization from RefsScreen", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ id: "org-1", name: "ООО Тест" }), {
        status: 201,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const onCreated = vi.fn();
    try {
      const api = new ApiClient("test-token");
      render(
        <RefsScreen
          client={api}
          warehouses={[]}
          organizations={[]}
          counterparties={[]}
          onCreated={onCreated}
        />,
      );
      fireEvent.change(screen.getByLabelText("Название организации"), {
        target: { value: "ООО Тест" },
      });
      fireEvent.submit(screen.getByLabelText("Название организации").closest("form")!);
      await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("syncs active tab with window.location.hash", async () => {
    window.sessionStorage.setItem("bormosklad_access_token", "tok");
    window.location.hash = "#/finance";
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    try {
      render(<App />);
      expect(await screen.findByText(/ОПиУ/)).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Розница" }));
      await waitFor(() => {
        expect(window.location.hash).toBe("#/retail");
      });
    } finally {
      window.sessionStorage.removeItem("bormosklad_access_token");
      window.location.hash = "";
      vi.unstubAllGlobals();
    }
  });

  it("supports all 13 document types and target_wh_id for move in DocumentsScreen", async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => {
      return new Response(JSON.stringify({ id: "doc-1", doc_number: "MOV-1", doc_type: "move" }), {
        status: 201,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    const onCreated = vi.fn();
    try {
      const api = new ApiClient("test-token");
      render(
        <DocumentsScreen
          client={api}
          documents={[]}
          organizations={[{ id: "org-1", tenant_id: "t-1", name: "Org 1", inn: null }]}
          warehouses={[
            { id: "wh-1", tenant_id: "t-1", name: "Main WH", code: "WH1", address_storage: false, archived: false },
            { id: "wh-2", tenant_id: "t-1", name: "Reserve WH", code: "WH2", address_storage: false, archived: false },
          ]}
          selectedWarehouseId="wh-1"
          assortment={[
            {
              id: "item-1",
              tenant_id: "t-1",
              kind: "product",
              name: "Coffee",
              code: "C1",
              article: null,
              buy_price_minor: 0,
              archived: false,
            },
          ]}
          onCreated={onCreated}
        />,
      );
      const typeSelect = screen.getByLabelText("Тип документа") as HTMLSelectElement;
      const optionValues = Array.from(typeSelect.options).map((o) => o.value);
      expect(optionValues).toEqual(
        expect.arrayContaining([
          "supply",
          "demand",
          "customerorder",
          "purchaseorder",
          "salesreturn",
          "purchasereturn",
          "move",
          "enter",
          "loss",
          "inventory",
          "processing",
          "retaildemand",
          "retailsalesreturn",
        ]),
      );

      fireEvent.change(typeSelect, { target: { value: "move" } });
      const targetSelect = screen.getByLabelText("Целевой склад");
      fireEvent.change(targetSelect, { target: { value: "wh-2" } });
      fireEvent.click(screen.getByRole("button", { name: "Провести" }));

      await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
      const body = JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body ?? "{}"));
      expect(body.doc_type).toBe("move");
      expect(body.target_wh_id).toBe("wh-2");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("imports 1CClientBankExchange statement from FinanceScreen", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/finance/bank-exchange/import")) {
        return new Response(
          JSON.stringify({
            parsed_count: 1,
            imported_count: 1,
            skipped_duplicates: 0,
            created_counterparties: 1,
            payment_ids: ["pay-1"],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/finance/pnl") || url.includes("/finance/cashflow")) {
        return new Response(JSON.stringify({}), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    try {
      const api = new ApiClient("test-token");
      render(
        <FinanceScreen
          client={api}
          organizations={[{ id: "org-1", tenant_id: "t-1", name: "Org", inn: "7700000000" }]}
          counterparties={[]}
        />,
      );
      const textarea = screen.getByLabelText("Текст выписки 1CClientBankExchange");
      fireEvent.change(textarea, { target: { value: "1CClientBankExchange\nВерсияФормата=1.03" } });
      fireEvent.click(screen.getByRole("button", { name: "Импортировать выписку" }));

      await waitFor(() =>
        expect(screen.getByText(/Импортировано платежей: 1/)).toBeInTheDocument(),
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("evaluates Min-Max reorder rules and renders ABC/XYZ matrix in RefsScreen", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/reporting/abc-xyz")) {
        return new Response(
          JSON.stringify([
            {
              assortment_id: "sku-1",
              assortment_name: "Кофе Арабика",
              revenue_minor: 1000000,
              revenue_share_pct: "85.00",
              abc_class: "A",
              xyz_class: "X",
              avg_daily_sales: "2.5000",
              days_until_stockout: "4.0",
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/inventory/reorder-rules/evaluate")) {
        return new Response(
          JSON.stringify([
            {
              rule_id: "r-1",
              warehouse_id: "wh-1",
              assortment_id: "sku-1",
              available_qty: "2",
              order_qty: "24",
              route: "BUY",
              created_draft_id: "po-1",
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    try {
      const api = new ApiClient("test-token");
      render(
        <RefsScreen
          client={api}
          warehouses={[{ id: "wh-1", tenant_id: "t-1", name: "Main", code: "M", address_storage: false, archived: false }]}
          organizations={[]}
          counterparties={[]}
          onCreated={vi.fn()}
        />,
      );
      await waitFor(() => expect(screen.getByText("Кофе Арабика")).toBeInTheDocument());
      expect(screen.getByText("AX")).toBeInTheDocument();

      fireEvent.click(
        screen.getByRole("button", { name: "Рассчитать автозаказ и создать черновики" }),
      );
      await waitFor(() =>
        expect(screen.getByText(/К заказу позиций: 1 \(заказ: 24 шт\.\)/)).toBeInTheDocument(),
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("downloads UPD 5.03 XML for applicable documents in DocumentsScreen", async () => {
    const fetchMock = vi.fn(async () =>
      new Response("<Файл ВерсФорм='5.03'/>", {
        status: 200,
        headers: { "Content-Type": "application/xml" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const createObjectUrlMock = vi.fn(() => "blob:mock-url");
    const revokeObjectUrlMock = vi.fn();
    vi.stubGlobal("URL", {
      createObjectURL: createObjectUrlMock,
      revokeObjectURL: revokeObjectUrlMock,
    });
    try {
      const api = new ApiClient("test-token");
      render(
        <DocumentsScreen
          client={api}
          documents={[
            {
              id: "doc-upd-1",
              doc_type: "demand",
              doc_number: "DEM-503",
              moment: "2026-12-10T12:00:00Z",
              applicable: true,
              organization_id: "org-1",
              counterparty_id: null,
              warehouse_id: "wh-1",
              sum_minor: 500000,
              positions: [],
            },
          ]}
          organizations={[{ id: "org-1", tenant_id: "t-1", name: "Org", inn: null }]}
          counterparties={[]}
          warehouses={[{ id: "wh-1", tenant_id: "t-1", name: "Main", code: "M", address_storage: false, archived: false }]}
          selectedWarehouseId="wh-1"
          assortment={[]}
          onCreated={vi.fn()}
        />,
      );
      fireEvent.click(screen.getByRole("button", { name: "УПД 5.03 (XML)" }));
      await waitFor(() =>
        expect(fetchMock).toHaveBeenCalledWith(
          "/api/v2/documents/doc-upd-1/edo/upd503",
          expect.any(Object),
        ),
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("renders BormoStats 1-Click Bridge card and handles connect/toggle/disconnect", async () => {
    let connected = false;
    let syncCogs = true;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/integrations/bridge/connect")) {
        connected = true;
        return new Response(
          JSON.stringify({
            connected: true,
            status: "ACTIVE",
            peer_base_url: "http://bormostats:8001",
            peer_organization_id: "default",
            auto_discovered_peer_url: "http://bormostats:8001",
            sync_options: {
              sync_cogs: syncCogs,
              sync_fbo_stocks: true,
              sync_realization: true,
              sync_opex_expenses: true,
              sync_supply_planning: true,
              sync_pim_catalog: true,
            },
            linked_skus_count: 12,
            fbo_mirror_warehouses_count: 2,
            last_synced_at: null,
            last_error: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/integrations/bridge/options") && init?.method === "PUT") {
        const parsed = JSON.parse(String(init.body)) as { sync_cogs: boolean };
        syncCogs = parsed.sync_cogs;
        return new Response(
          JSON.stringify({
            connected: true,
            status: "ACTIVE",
            peer_base_url: "http://bormostats:8001",
            peer_organization_id: "default",
            auto_discovered_peer_url: "http://bormostats:8001",
            sync_options: {
              sync_cogs: syncCogs,
              sync_fbo_stocks: true,
              sync_realization: true,
              sync_opex_expenses: true,
              sync_supply_planning: true,
              sync_pim_catalog: true,
            },
            linked_skus_count: 12,
            fbo_mirror_warehouses_count: 2,
            last_synced_at: null,
            last_error: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/integrations/bridge/disconnect")) {
        connected = false;
        return new Response(
          JSON.stringify({
            connected: false,
            status: "DISCONNECTED",
            peer_base_url: "http://bormostats:8001",
            peer_organization_id: "default",
            auto_discovered_peer_url: "http://bormostats:8001",
            sync_options: {
              sync_cogs: syncCogs,
              sync_fbo_stocks: true,
              sync_realization: true,
              sync_opex_expenses: true,
              sync_supply_planning: true,
              sync_pim_catalog: true,
            },
            linked_skus_count: 12,
            fbo_mirror_warehouses_count: 2,
            last_synced_at: null,
            last_error: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/integrations/bridge/status")) {
        return new Response(
          JSON.stringify({
            connected,
            status: connected ? "ACTIVE" : "DISCONNECTED",
            peer_base_url: connected ? "http://bormostats:8001" : null,
            peer_organization_id: connected ? "default" : null,
            auto_discovered_peer_url: "http://bormostats:8001",
            sync_options: {
              sync_cogs: syncCogs,
              sync_fbo_stocks: true,
              sync_realization: true,
              sync_opex_expenses: true,
              sync_supply_planning: true,
              sync_pim_catalog: true,
            },
            linked_skus_count: 12,
            fbo_mirror_warehouses_count: 2,
            last_synced_at: null,
            last_error: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    try {
      const api = new ApiClient("test-token");
      render(<IntegrationsScreen client={api} />);
      await waitFor(() =>
        expect(screen.getByText(/Интеграция с BormoStats/i)).toBeInTheDocument(),
      );

      fireEvent.click(
        screen.getByRole("button", { name: /Включить интеграцию с BormoStats в 1 клик/i }),
      );
      await waitFor(() => expect(screen.getByText("Активно")).toBeInTheDocument());

      const cogsCheckbox = screen.getByLabelText("Себестоимость FIFO/AVCO") as HTMLInputElement;
      expect(cogsCheckbox.checked).toBe(true);
      fireEvent.click(cogsCheckbox);
      await waitFor(() => expect(cogsCheckbox.checked).toBe(false));

      fireEvent.click(
        screen.getByRole("button", { name: /Отключить интеграцию \(без потери данных\)/i }),
      );
      await waitFor(() => expect(screen.getByText("Не подключено")).toBeInTheDocument());
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
