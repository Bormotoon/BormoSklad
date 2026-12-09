import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { ApiClient, formatMinorMoney, parseDecimalToMicros } from "./api/client";
import { initVendorWidget } from "./sdk/vendorWidgetSdk";
import { App } from "./App";
import { LabelEditor } from "./components/LabelEditor";
import { RefsScreen } from "./components/ErpModules";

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
      expect(window.location.hash).toBe("#/retail");
    } finally {
      window.sessionStorage.removeItem("bormosklad_access_token");
      window.location.hash = "";
      vi.unstubAllGlobals();
    }
  });
});
