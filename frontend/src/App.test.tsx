import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { formatMinorMoney, parseDecimalToMicros } from "./api/client";
import { initVendorWidget } from "./sdk/vendorWidgetSdk";
import { App } from "./App";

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
});
