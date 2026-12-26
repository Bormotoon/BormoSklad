import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";
import { formatMinorExact, parseMinorMoney, parseScaledQty } from "./utils/money";
import { createAppRouter } from "./App";
import { CatalogScreen } from "./components/CatalogScreen";
import { DocumentsScreen } from "./components/DocumentsScreen";
import { ProductDetailScreen } from "./features/catalog/ProductDetailScreen";
import { DocumentDetailScreen } from "./features/documents/DocumentDetailScreen";
import { ReportsScreen } from "./features/reports/ReportsScreen";
import type { ApiClient } from "./api/client";

function withQueryClient(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("F10 Web Frontend Refactor", () => {
  it("parses money and quantities with Zero-Float integer arithmetic", () => {
    expect(parseMinorMoney("123.45")).toBe(1_234_500);
    expect(parseMinorMoney("123,4567")).toBe(1_234_567);
    expect(parseMinorMoney("-0.01")).toBe(-100);
    expect(parseScaledQty("0.000001")).toBe(1n);
    expect(parseScaledQty("12.345678")).toBe(12_345_678n);
    expect(formatMinorExact(1_234_500)).toBe("123.45");
    expect(() => parseMinorMoney("12.3abc")).toThrow();
    expect(() => parseScaledQty("nope")).toThrow();
  });

  it("registers all required TanStack Router routes", () => {
    const router = createAppRouter("/catalog");
    const paths = Object.keys(router.routesByPath);
    for (const req of [
      "/catalog",
      "/catalog/$id",
      "/documents",
      "/documents/$id",
      "/reports",
      "/finance",
      "/mrp",
      "/retail",
      "/integrations",
      "/iam",
      "/labels",
      "/refs",
    ]) {
      expect(paths).toContain(req);
    }
  });

  it("renders cursor pagination button 'Загрузить ещё' in CatalogScreen and DocumentsScreen", () => {
    const loadMoreCat = vi.fn();
    render(
      <CatalogScreen
        items={[]}
        balances={[]}
        hasNextPage
        isFetchingNextPage={false}
        onLoadMore={loadMoreCat}
      />,
    );
    const catBtn = screen.getByRole("button", { name: "Загрузить ещё" });
    fireEvent.click(catBtn);
    expect(loadMoreCat).toHaveBeenCalledTimes(1);

    const loadMoreDocs = vi.fn();
    const fakeClient = {} as ApiClient;
    render(
      <DocumentsScreen
        client={fakeClient}
        documents={[]}
        organizations={[]}
        warehouses={[]}
        selectedWarehouseId=""
        assortment={[]}
        onCreated={vi.fn()}
        hasNextPage
        isFetchingNextPage={false}
        onLoadMore={loadMoreDocs}
      />,
    );
    const allBtns = screen.getAllByRole("button", { name: "Загрузить ещё" });
    fireEvent.click(allBtns[allBtns.length - 1]!);
    expect(loadMoreDocs).toHaveBeenCalledTimes(1);
  });

  it("loads and saves ProductDetailScreen with Zero-Float price parsing", async () => {
    const updateMock = vi.fn().mockResolvedValue({});
    const fakeClient = {
      getAssortmentItem: vi.fn().mockResolvedValue({
        id: "p-1",
        tenant_id: "t-1",
        kind: "product",
        name: "Кофе",
        code: "C-1",
        article: "ART-1",
        sale_prices: [{ value_minor: 1_234_500, currency: "RUB" }],
        barcodes: [{ type: "ean13", value: "4600000000012" }],
        tracking_type: "NONE",
        archived: false,
      }),
      updateAssortmentItem: updateMock,
    } as unknown as ApiClient;

    render(
      <ProductDetailScreen client={fakeClient} productId="p-1" onBack={vi.fn()} />,
    );
    await waitFor(() => {
      expect(screen.getByDisplayValue("Кофе")).toBeTruthy();
    });
    expect(screen.getByDisplayValue("123.45")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Цена продажи"), {
      target: { value: "250.50" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить изменения" }));
    await waitFor(() => {
      expect(updateMock).toHaveBeenCalledWith(
        "p-1",
        expect.objectContaining({
          sale_prices: [{ value_minor: 2_505_000, currency: "RUB" }],
        }),
      );
    });
  });

  it("renders DocumentDetailScreen with PDF and UPD 5.03 XML buttons calling client with auth", async () => {
    const openPdfMock = vi.fn().mockResolvedValue(undefined);
    const downloadXmlMock = vi.fn().mockResolvedValue(undefined);
    const fakeClient = {
      getDocumentById: vi.fn().mockResolvedValue({
        id: "doc-42",
        doc_type: "demand",
        doc_number: "DEM-42",
        moment: "2026-12-26T10:00:00Z",
        applicable: true,
        organization_id: "org-1",
        warehouse_id: "wh-1",
        sum_minor: 5_000_000,
        overhead_minor: 0,
        vat_enabled: true,
        positions: [
          {
            id: "ln-1",
            assortment_id: "sku-1",
            quantity: "2",
            price_minor: 2_500_000,
            discount_bps: 0,
          },
        ],
      }),
      openPrintPdf: openPdfMock,
      downloadUpd503Xml: downloadXmlMock,
    } as unknown as ApiClient;

    render(
      <DocumentDetailScreen client={fakeClient} documentId="doc-42" onBack={vi.fn()} />,
    );
    await waitFor(() => {
      expect(screen.getByText(/DEM-42/)).toBeTruthy();
    });
    fireEvent.click(screen.getByRole("button", { name: "PDF (УПД)" }));
    fireEvent.click(screen.getByRole("button", { name: "УПД 5.03 XML" }));
    expect(openPdfMock).toHaveBeenCalledWith("doc-42", "upd");
    expect(downloadXmlMock).toHaveBeenCalledWith("doc-42");
  });

  it("uses after_id query param in listAssortmentPage and listDocumentsPage", async () => {
    const { ApiClient: RealApiClient } = await import("./api/client");
    const urls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        urls.push(String(input));
        return new Response(JSON.stringify({ items: [], next_cursor: null }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );
    try {
      const api = new RealApiClient("tok-test");
      await api.listAssortmentPage(25, "cur-a");
      await api.listDocumentsPage("demand", 25, "cur-d");
      expect(urls[0]).toContain("after_id=cur-a");
      expect(urls[0]).not.toContain("cursor=");
      expect(urls[1]).toContain("after_id=cur-d");
      expect(urls[1]).not.toContain("cursor=");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("renders ReportsScreen tabs and loads stock balances via React Query", async () => {
    const fakeClient = {
      getStockBalances: vi.fn().mockResolvedValue([
        {
          warehouse_id: "wh-1",
          assortment_id: "sku-1",
          assortment_name: "Чай зелёный",
          stock_qty: "10.000000",
          reserve_qty: "2.000000",
          intransit_qty: "0.000000",
          available_qty: "8.000000",
        },
      ]),
      getProfitabilityReport: vi.fn().mockResolvedValue([]),
      getTurnoverReport: vi.fn().mockResolvedValue([]),
      getSettlementsReport: vi.fn().mockResolvedValue([]),
      getAbcXyzReport: vi.fn().mockResolvedValue([]),
    } as unknown as ApiClient;

    withQueryClient(<ReportsScreen client={fakeClient} />);
    await waitFor(() => {
      expect(screen.getByText("Чай зелёный")).toBeTruthy();
    });
    expect(screen.getByRole("tab", { name: "Прибыльность" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Обороты" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Взаиморасчёты" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "ABC-XYZ" })).toBeTruthy();
  });
});
