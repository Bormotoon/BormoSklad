export interface Warehouse {
  id: string;
  tenant_id: string;
  name: string;
  code: string | null;
  address_storage: boolean;
  archived: boolean;
}

export interface Organization {
  id: string;
  tenant_id: string;
  name: string;
  inn: string | null;
}

export interface Counterparty {
  id: string;
  tenant_id: string;
  name: string;
  inn: string | null;
  phone: string | null;
}

export interface AssortmentItem {
  id: string;
  tenant_id: string;
  kind: "product" | "variant" | "bundle" | "service" | "consignment";
  name: string;
  code: string | null;
  article: string | null;
  buy_price_minor?: number | null;
  archived: boolean;
}

export interface StockBalance {
  warehouse_id: string;
  assortment_id: string;
  stock_qty: string;
  reserve_qty: string;
  intransit_qty: string;
  available_qty: string;
  total_cost_minor?: number | null;
}

export interface DocumentLine {
  id?: string;
  assortment_id: string;
  quantity: string;
  price_minor: number;
  discount_bps: number;
  vat_rate: number;
  computed_cost_minor?: number | null;
}

export interface DocumentRecord {
  id: string;
  doc_type: string;
  doc_number: string;
  moment: string;
  applicable: boolean;
  organization_id: string;
  counterparty_id?: string | null;
  warehouse_id: string | null;
  sum_minor: number;
  positions: DocumentLine[];
}

export interface PaymentRecord {
  id: string;
  payment_type: string;
  direction: number;
  amount_minor: number;
  moment: string;
  counterparty_id: string | null;
}

export interface BomRecord {
  id: string;
  name: string;
  output_assortment_id: string;
  output_quantity: string;
}

export interface ProductionOrderRecord {
  id: string;
  doc_number: string;
  bom_id: string;
  quantity: string;
  status: string;
}

export interface RetailStoreRecord {
  id: string;
  name: string;
  warehouse_id: string;
  organization_id: string;
}

export interface WebhookRecord {
  id: string;
  entity_type: string;
  action: string;
  url: string;
  enabled: boolean;
}

export interface EmployeeRecord {
  id: string;
  name: string;
  login: string | null;
  archived: boolean;
}

export interface AuditEventRecord {
  id: string;
  entity_type: string;
  entity_id: string;
  action: string;
  created_at: string;
}

export function formatMinorMoney(minor: number | null | undefined): string {
  if (minor === null || minor === undefined || Number.isNaN(minor)) {
    return "—";
  }
  const sign = minor < 0 ? "-" : "";
  const abs = Math.abs(minor);
  const whole = Math.trunc(abs / 10_000);
  const frac = Math.trunc((abs % 10_000) / 100)
    .toString()
    .padStart(2, "0");
  return `${sign}${whole.toLocaleString("ru-RU")}.${frac} ₽`;
}

export function parseDecimalToMicros(raw: string): bigint {
  const s = raw.trim().replace(",", ".");
  if (!s) return 0n;
  if (/[eE]/.test(s)) {
    const num = Number(s);
    if (!Number.isFinite(num)) return 0n;
    return BigInt(Math.round(num * 1_000_000));
  }
  const neg = s.startsWith("-");
  const clean = neg || s.startsWith("+") ? s.slice(1) : s;
  const [intPart = "0", fracPart = ""] = clean.split(".");
  if (!/^\d*$/.test(intPart) || !/^\d*$/.test(fracPart)) {
    return 0n;
  }
  const padded = `${fracPart}000000`.slice(0, 6);
  const val = BigInt(intPart || "0") * 1_000_000n + BigInt(padded);
  return neg ? -val : val;
}

export class ApiClient {
  private token: string;
  private onUnauthorized?: () => void;

  constructor(token: string, onUnauthorized?: () => void) {
    this.token = token;
    this.onUnauthorized = onUnauthorized;
  }

  private async request<T>(path: string, init?: RequestInit): Promise<T> {
    const res = await fetch(`/api/v2${path}`, {
      ...init,
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${this.token}`,
        ...init?.headers,
      },
    });
    if (res.status === 401 || res.status === 403) {
      if (res.status === 401) {
        this.onUnauthorized?.();
      }
    }
    if (!res.ok) {
      const text = await res.text();
      throw new Error(`API ${res.status}: ${text}`);
    }
    if (res.status === 204) {
      return undefined as T;
    }
    return (await res.json()) as T;
  }

  static async issueToken(tenantId: string, login: string, password: string): Promise<string> {
    const res = await fetch("/api/v2/iam/tokens", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tenant_id: tenantId, login, password }),
    });
    if (!res.ok) {
      const errText = await res.text();
      throw new Error(`Ошибка входа (${res.status}): ${errText}`);
    }
    const data = (await res.json()) as { access_token: string };
    return data.access_token;
  }

  listWarehouses(): Promise<Warehouse[]> {
    return this.request("/catalog/warehouses");
  }

  createWarehouse(payload: { name: string; code?: string }): Promise<Warehouse> {
    return this.request("/catalog/warehouses", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  listOrganizations(): Promise<Organization[]> {
    return this.request("/catalog/organizations");
  }

  createOrganization(payload: { name: string; inn?: string }): Promise<Organization> {
    return this.request("/catalog/organizations", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  async listCounterparties(): Promise<Counterparty[]> {
    const page = await this.request<{ items: Counterparty[] } | Counterparty[]>(
      "/catalog/counterparties",
    );
    return Array.isArray(page) ? page : page.items;
  }

  createCounterparty(payload: { name: string; inn?: string; phone?: string }): Promise<Counterparty> {
    return this.request("/catalog/counterparties", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  async listAssortment(limit = 200): Promise<AssortmentItem[]> {
    const all: AssortmentItem[] = [];
    let cursor: string | null = null;
    for (let i = 0; i < 50; i++) {
      const params = new URLSearchParams({ limit: String(limit) });
      if (cursor) params.set("cursor", cursor);
      const page = await this.request<{ items: AssortmentItem[]; next_cursor?: string | null }>(
        `/catalog/assortment?${params.toString()}`,
      );
      all.push(...page.items);
      if (!page.next_cursor) break;
      cursor = page.next_cursor;
    }
    return all;
  }

  createAssortment(payload: {
    name: string;
    kind: AssortmentItem["kind"];
    code?: string;
    article?: string;
  }): Promise<AssortmentItem> {
    return this.request("/catalog/assortment", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  listBalances(warehouseId?: string): Promise<StockBalance[]> {
    const params = new URLSearchParams();
    if (warehouseId) params.set("warehouse_id", warehouseId);
    const qs = params.toString();
    return this.request(`/inventory/balances${qs ? `?${qs}` : ""}`);
  }

  async listDocuments(docType?: string): Promise<DocumentRecord[]> {
    const all: DocumentRecord[] = [];
    let cursor: string | null = null;
    for (let i = 0; i < 50; i++) {
      const params = new URLSearchParams({ limit: "200" });
      if (docType) params.set("doc_type", docType);
      if (cursor) params.set("cursor", cursor);
      const page = await this.request<{ items: DocumentRecord[]; next_cursor?: string | null }>(
        `/documents?${params.toString()}`,
      );
      all.push(...page.items);
      if (!page.next_cursor) break;
      cursor = page.next_cursor;
    }
    return all;
  }

  createDocument(
    payload: {
      doc_type: string;
      doc_number: string;
      applicable: boolean;
      organization_id: string;
      counterparty_id?: string;
      warehouse_id: string;
      positions: DocumentLine[];
    },
    idempotencyKey?: string,
  ): Promise<DocumentRecord> {
    return this.request("/documents", {
      method: "POST",
      headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : undefined,
      body: JSON.stringify(payload),
    });
  }

  trashDocument(documentId: string): Promise<void> {
    return this.request(`/documents/${encodeURIComponent(documentId)}/trash`, { method: "POST" });
  }

  async openPrintPdf(documentId: string, template = "upd"): Promise<void> {
    const params = new URLSearchParams({ template });
    const res = await fetch(
      `/api/v2/documents/${encodeURIComponent(documentId)}/print?${params.toString()}`,
      { headers: { Authorization: `Bearer ${this.token}` } },
    );
    if (!res.ok) {
      throw new Error(`Ошибка печати PDF: ${res.status}`);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    window.open(url, "_blank", "noopener,noreferrer");
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  }

  async generateThermalLabel(
    payload: {
      lang: "zpl" | "tspl";
      title: string;
      barcode_data: string;
      price_text: string;
      barcode_type?: "datamatrix" | "gs1_128" | "ean13" | "price_tag";
      dpi: 203 | 300;
      width_mm: number;
      height_mm: number;
    },
    signal?: AbortSignal,
  ): Promise<string> {
    const res = await fetch("/api/v2/integrations/printing/labels", {
      method: "POST",
      signal,
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${this.token}`,
      },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      throw new Error(`Label generation failed: ${res.status}`);
    }
    return res.text();
  }

  listPayments(): Promise<PaymentRecord[]> {
    return this.request("/finance/payments");
  }

  getPnlReport(): Promise<Record<string, number>> {
    return this.request("/finance/pnl");
  }

  getCashflowReport(): Promise<Record<string, number>> {
    return this.request("/finance/cashflow");
  }

  listBoms(): Promise<BomRecord[]> {
    return this.request("/mrp/boms");
  }

  listProductionOrders(): Promise<ProductionOrderRecord[]> {
    return this.request("/mrp/production-orders");
  }

  listRetailStores(): Promise<RetailStoreRecord[]> {
    return this.request("/retail/stores");
  }

  listWebhooks(): Promise<WebhookRecord[]> {
    return this.request("/integrations/webhooks");
  }

  replayDlq(dlqId: string): Promise<{ delivery_id: string }> {
    return this.request(`/integrations/dlq/${encodeURIComponent(dlqId)}/replay`, {
      method: "POST",
    });
  }

  listEmployees(): Promise<EmployeeRecord[]> {
    return this.request("/iam/employees");
  }

  listAuditEvents(): Promise<AuditEventRecord[]> {
    return this.request("/iam/audit-events");
  }
}
