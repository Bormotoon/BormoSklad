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
  warehouse_id: string | null;
  sum_minor: number;
  positions: DocumentLine[];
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

export class ApiClient {
  private token: string;

  constructor(token: string) {
    this.token = token;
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
    if (!res.ok) {
      const text = await res.text();
      throw new Error(`API ${res.status}: ${text}`);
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

  listOrganizations(): Promise<Organization[]> {
    return this.request("/catalog/organizations");
  }

  async listAssortment(limit = 200): Promise<AssortmentItem[]> {
    const page = await this.request<{ items: AssortmentItem[] }>(
      `/catalog/assortment?limit=${limit}`,
    );
    return page.items;
  }

  listBalances(warehouseId?: string): Promise<StockBalance[]> {
    const q = warehouseId ? `?warehouse_id=${warehouseId}` : "";
    return this.request(`/inventory/balances${q}`);
  }

  async listDocuments(docType?: string): Promise<DocumentRecord[]> {
    const q = docType ? `?doc_type=${docType}` : "";
    const page = await this.request<{ items: DocumentRecord[] }>(`/documents${q}`);
    return page.items;
  }

  createDocument(payload: {
    doc_type: string;
    doc_number: string;
    applicable: boolean;
    organization_id: string;
    warehouse_id: string;
    positions: DocumentLine[];
  }): Promise<DocumentRecord> {
    return this.request("/documents", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  async openPrintPdf(documentId: string, template = "upd"): Promise<void> {
    const res = await fetch(`/api/v2/documents/${documentId}/print?template=${template}`, {
      headers: { Authorization: `Bearer ${this.token}` },
    });
    if (!res.ok) {
      throw new Error(`Ошибка печати PDF: ${res.status}`);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    window.open(url, "_blank", "noopener,noreferrer");
  }

  async generateThermalLabel(payload: {
    lang: "zpl" | "tspl";
    title: string;
    barcode_data: string;
    price_text: string;
    dpi: 203 | 300;
    width_mm: number;
    height_mm: number;
  }): Promise<string> {
    const res = await fetch("/api/v2/integrations/printing/labels", {
      method: "POST",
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
}
