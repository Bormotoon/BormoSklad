export interface Warehouse {
  id: string;
  tenant_id: string;
  name: string;
  code: string | null;
  address_storage: boolean;
  is_fbo_mirror?: boolean;
  archived: boolean;
}

export interface BridgeSyncOptions {
  sync_cogs: boolean;
  sync_fbo_stocks: boolean;
  delegate_fbs_stocks?: boolean;
  sync_realization: boolean;
  sync_opex_expenses: boolean;
  sync_supply_planning: boolean;
  sync_pim_catalog: boolean;
}

export interface BridgeStatusRecord {
  connected: boolean;
  status: "ACTIVE" | "PAUSED" | "DISCONNECTED";
  peer_base_url: string | null;
  peer_organization_id: string | null;
  auto_discovered_peer_url: string | null;
  sync_options: BridgeSyncOptions;
  linked_skus_count: number;
  fbo_mirror_warehouses_count: number;
  last_synced_at: string | null;
  last_error: string | null;
}

export interface BridgePairingCodeRecord {
  pairing_code: string;
  expires_at: string;
}

export interface BridgeSyncSummary {
  status: string;
  linked_skus: number;
  cogs_items: number;
  opex_items: number;
  pushed_to_peer: boolean;
  error: string | null;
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
  sale_prices?: Array<{ value_minor?: number; value?: number; currency?: string; price_type?: string }>;
  barcodes?: Array<{ type: string; value: string }>;
  tracking_type?: string;
  archived: boolean;
}

export interface StockBalance {
  warehouse_id: string;
  assortment_id: string;
  assortment_name?: string;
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
  overhead_minor?: number;
  vat_enabled?: boolean;
  positions: DocumentLine[];
}

export interface PaymentRecord {
  id: string;
  doc_type: "paymentin" | "paymentout" | "cashin" | "cashout";
  doc_number: string;
  direction: number;
  amount_minor: number;
  moment: string;
  counterparty_id: string | null;
  purpose: string | null;
}

export interface PaymentArticleRecord {
  id: string;
  name: string;
  kind: "INCOME" | "EXPENSE" | "BOTH";
}

export interface BomRecord {
  id: string;
  name: string;
  code: string | null;
  processing_overhead_minor?: number;
}

export interface ProductionOrderRecord {
  id: string;
  plan_id: string;
  warehouse_id: string;
  target_wh_id: string;
  organization_id: string;
  status: string;
  volume: string;
  created_at: string;
}

export interface RetailStoreRecord {
  id: string;
  name: string;
  warehouse_id: string;
  organization_id: string;
}

export interface RetailShiftRecord {
  id: string;
  retail_store_id: string;
  status: "OPEN" | "CLOSED";
  opened_at: string;
  closed_at: string | null;
  opening_cash_minor: number;
  closing_cash_minor: number | null;
}

export interface WarehouseSlotRecord {
  id: string;
  warehouse_id: string;
  code: string;
  zone: string | null;
}

export interface RoleRecord {
  id: string;
  name: string;
  can_view_cost: boolean;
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
      if (cursor) params.set("after_id", cursor);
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
      if (cursor) params.set("after_id", cursor);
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
      target_wh_id?: string;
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

  updateDocumentApplicable(documentId: string, applicable: boolean): Promise<DocumentRecord> {
    return this.request(`/documents/${encodeURIComponent(documentId)}`, {
      method: "PUT",
      body: JSON.stringify({ applicable }),
    });
  }

  createInventorySlot(payload: {
    warehouse_id: string;
    code: string;
    zone?: string;
  }): Promise<WarehouseSlotRecord> {
    return this.request("/inventory/slots", {
      method: "POST",
      body: JSON.stringify(payload),
    });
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

  createPayment(payload: {
    doc_type: "paymentin" | "paymentout" | "cashin" | "cashout";
    doc_number: string;
    organization_id: string;
    counterparty_id?: string;
    article_id?: string;
    amount_minor: number;
    purpose?: string;
    applicable?: boolean;
  }): Promise<PaymentRecord> {
    return this.request("/finance/payments", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  listPaymentArticles(): Promise<PaymentArticleRecord[]> {
    return this.request("/finance/articles");
  }

  createPaymentArticle(payload: {
    name: string;
    kind: "INCOME" | "EXPENSE" | "BOTH";
  }): Promise<PaymentArticleRecord> {
    return this.request("/finance/articles", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  getPnlReport(): Promise<Record<string, number>> {
    return this.request("/finance/pnl");
  }

  getCashflowReport(): Promise<Record<string, number>> {
    return this.request("/finance/cashflow");
  }

  listBoms(): Promise<BomRecord[]> {
    return this.request("/mrp/plans");
  }

  createProcessingPlan(payload: {
    name: string;
    code?: string;
    processing_overhead_minor?: number;
  }): Promise<BomRecord> {
    return this.request("/mrp/plans", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  listProductionOrders(): Promise<ProductionOrderRecord[]> {
    return this.request("/mrp/tasks");
  }

  createProductionTask(payload: {
    plan_id: string;
    warehouse_id: string;
    target_wh_id: string;
    organization_id: string;
    volume: string;
  }): Promise<ProductionOrderRecord> {
    return this.request("/mrp/tasks", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  executeProductionTask(taskId: string): Promise<ProductionOrderRecord> {
    return this.request(`/mrp/tasks/${encodeURIComponent(taskId)}/execute`, {
      method: "POST",
    });
  }

  listRetailStores(): Promise<RetailStoreRecord[]> {
    return this.request("/retail/stores");
  }

  createRetailStore(payload: {
    name: string;
    warehouse_id: string;
    organization_id: string;
  }): Promise<RetailStoreRecord> {
    return this.request("/retail/stores", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  listRetailShifts(): Promise<RetailShiftRecord[]> {
    return this.request("/retail/shifts");
  }

  openRetailShift(payload: {
    retail_store_id: string;
    opening_cash_minor: number;
  }): Promise<RetailShiftRecord> {
    return this.request("/retail/shifts", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  closeRetailShift(shiftId: string, closingCashMinor: number): Promise<RetailShiftRecord> {
    return this.request(`/retail/shifts/${encodeURIComponent(shiftId)}/close`, {
      method: "POST",
      body: JSON.stringify({ closing_cash_minor: closingCashMinor }),
    });
  }

  listWebhooks(): Promise<WebhookRecord[]> {
    return this.request("/integrations/webhooks");
  }

  createWebhook(payload: {
    entity_type: string;
    action: "CREATE" | "UPDATE" | "DELETE";
    url: string;
  }): Promise<WebhookRecord> {
    return this.request("/integrations/webhooks", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  exportCommerceMl(): Promise<{ import_xml: string; offers_xml: string }> {
    return this.request("/integrations/commerceml/export");
  }

  replayDlq(dlqId: string): Promise<{ delivery_id: string }> {
    return this.request(`/integrations/webhooks/dlq/${encodeURIComponent(dlqId)}/replay`, {
      method: "POST",
    });
  }

  listRoles(): Promise<RoleRecord[]> {
    return this.request("/iam/roles");
  }

  createRole(payload: { name: string; can_view_cost: boolean }): Promise<RoleRecord> {
    return this.request("/iam/roles", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  listEmployees(): Promise<EmployeeRecord[]> {
    return this.request("/iam/employees");
  }

  createEmployee(payload: {
    name: string;
    login: string;
    password?: string;
    role_id?: string;
    can_view_cost?: boolean;
  }): Promise<EmployeeRecord> {
    return this.request("/iam/employees", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  setClosedPeriod(payload: { doc_type: string; closed_until: string }): Promise<void> {
    return this.request("/iam/closed-periods", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  }

  listAuditEvents(): Promise<AuditEventRecord[]> {
    return this.request("/iam/audit");
  }

  importBankStatement(
    content: string,
    organizationId?: string,
  ): Promise<{
    parsed_count: number;
    imported_count: number;
    skipped_duplicates: number;
    created_counterparties: number;
    payment_ids: string[];
  }> {
    return this.request("/finance/bank-exchange/import", {
      method: "POST",
      body: JSON.stringify({ content, organization_id: organizationId ?? null }),
    });
  }

  async exportBankStatement(encoding = "utf-8"): Promise<string> {
    const res = await fetch(
      `/api/v2/finance/bank-exchange/export?encoding=${encodeURIComponent(encoding)}`,
      {
        headers: { Authorization: `Bearer ${this.token}` },
      },
    );
    if (!res.ok) {
      throw new Error(`API ${res.status}: ${await res.text()}`);
    }
    return res.text();
  }

  async downloadUpd503Xml(documentId: string): Promise<void> {
    const res = await fetch(`/api/v2/documents/${documentId}/edo/upd503`, {
      headers: { Authorization: `Bearer ${this.token}` },
    });
    if (!res.ok) {
      throw new Error(`API ${res.status}: ${await res.text()}`);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `ON_NSCHFDOPPR_${documentId}.xml`;
    a.click();
    URL.revokeObjectURL(url);
  }

  importUpd503Xml(
    xmlContent: string,
    organizationId?: string,
    warehouseId?: string,
  ): Promise<{ document_id: string; doc_number: string; lines_count: number }> {
    return this.request("/integrations/edo/upd503/import", {
      method: "POST",
      body: JSON.stringify({
        xml_content: xmlContent,
        organization_id: organizationId ?? null,
        warehouse_id: warehouseId ?? null,
      }),
    });
  }

  listReorderRules(warehouseId?: string): Promise<
    Array<{
      id: string;
      warehouse_id: string;
      assortment_id: string;
      min_qty: string;
      max_qty: string;
      multiple_qty: string;
      route: string;
      active: boolean;
    }>
  > {
    const qs = warehouseId ? `?warehouse_id=${encodeURIComponent(warehouseId)}` : "";
    return this.request(`/inventory/reorder-rules${qs}`);
  }

  createReorderRule(payload: {
    warehouse_id: string;
    assortment_id: string;
    min_qty: string;
    max_qty: string;
    multiple_qty?: string;
    route?: "BUY" | "MOVE" | "MANUFACTURE";
  }): Promise<{ id: string }> {
    return this.request("/inventory/reorder-rules", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  evaluateReorderRules(payload: {
    warehouse_id?: string;
    auto_create_drafts?: boolean;
  }): Promise<
    Array<{
      rule_id: string;
      warehouse_id: string;
      assortment_id: string;
      available_qty: string;
      order_qty: string;
      route: string;
      created_draft_id: string | null;
    }>
  > {
    return this.request("/inventory/reorder-rules/evaluate", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  getAbcXyzReport(): Promise<
    Array<{
      assortment_id: string;
      assortment_name: string;
      revenue_minor: number;
      revenue_share_pct: string;
      abc_class: "A" | "B" | "C";
      xyz_class: "X" | "Y" | "Z";
      avg_daily_sales: string;
      days_until_stockout: string | null;
    }>
  > {
    return this.request("/reporting/abc-xyz");
  }

  listCurrencies(): Promise<
    Array<{ id: string; code: string; name: string; rate: string; multiplicity: number }>
  > {
    return this.request("/catalog/currencies");
  }

  createCurrency(payload: {
    code: string;
    name: string;
    rate?: string;
    multiplicity?: number;
  }): Promise<{ id: string; code: string; name: string; rate: string }> {
    return this.request("/catalog/currencies", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  syncCbrRates(
    xmlContent?: string,
  ): Promise<Array<{ id: string; code: string; name: string; rate: string }>> {
    return this.request("/catalog/currencies/sync-cbr", {
      method: "POST",
      body: JSON.stringify(xmlContent ? { xml_content: xmlContent } : {}),
    });
  }

  listDiscounts(): Promise<
    Array<{ id: string; name: string; discount_type: string; discount_bps: number; active: boolean }>
  > {
    return this.request("/catalog/discounts");
  }

  createDiscount(payload: {
    name: string;
    discount_type: string;
    discount_bps: number;
  }): Promise<{ id: string; name: string }> {
    return this.request("/catalog/discounts", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  listFbsShipments(
    channelId?: string,
  ): Promise<Array<{ id: string; channel_id: string; external_supply_id: string; name: string; status: string }>> {
    const qs = channelId ? `?channel_id=${encodeURIComponent(channelId)}` : "";
    return this.request(`/integrations/marketplaces/fbs/shipments${qs}`);
  }

  createFbsShipment(payload: {
    channel_id: string;
    external_supply_id: string;
    name: string;
    order_doc_ids?: string[];
  }): Promise<{ id: string; name: string; status: string }> {
    return this.request("/integrations/marketplaces/fbs/shipments", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  bindFbsSgtin(
    shipmentId: string,
    orderDocId: string,
    sgtinCodes: string[],
  ): Promise<{ id: string; status: string }> {
    return this.request(`/integrations/marketplaces/fbs/shipments/${shipmentId}/sgtin`, {
      method: "POST",
      body: JSON.stringify({ order_doc_id: orderDocId, sgtin_codes: sgtinCodes }),
    });
  }

  async getFbsStickerZpl(shipmentId: string): Promise<string> {
    const res = await fetch(`/api/v2/integrations/marketplaces/fbs/shipments/${shipmentId}/stickers`, {
      headers: { Authorization: `Bearer ${this.token}` },
    });
    if (!res.ok) {
      throw new Error(`API ${res.status}: ${await res.text()}`);
    }
    return res.text();
  }

  getBridgeStatus(): Promise<BridgeStatusRecord> {
    return this.request("/integrations/bridge/status");
  }

  generateBridgePairingCode(): Promise<BridgePairingCodeRecord> {
    return this.request("/integrations/bridge/pairing-code", { method: "POST" });
  }

  connectBridge(payload: {
    peer_base_url?: string;
    pairing_code?: string;
    peer_organization_id?: string;
  }): Promise<BridgeStatusRecord> {
    return this.request("/integrations/bridge/connect", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  updateBridgeOptions(options: BridgeSyncOptions): Promise<BridgeStatusRecord> {
    return this.request("/integrations/bridge/options", {
      method: "PUT",
      body: JSON.stringify(options),
    });
  }

  syncBridgeNow(): Promise<BridgeSyncSummary> {
    return this.request("/integrations/bridge/sync-now", { method: "POST" });
  }

  pingBridge(): Promise<{ ok: boolean; latency_ms?: number; error?: string }> {
    return this.request("/integrations/bridge/ping", { method: "POST" });
  }

  disconnectBridge(): Promise<BridgeStatusRecord> {
    return this.request("/integrations/bridge/disconnect", { method: "POST" });
  }

  listAssortmentPage(
    limit = 50,
    afterId?: string | null,
  ): Promise<{ items: AssortmentItem[]; next_cursor?: string | null }> {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (afterId) qs.set("after_id", afterId);
    return this.request(`/catalog/assortment?${qs.toString()}`);
  }

  listDocumentsPage(
    docType?: string,
    limit = 50,
    afterId?: string | null,
  ): Promise<{ items: DocumentRecord[]; next_cursor?: string | null }> {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (docType) qs.set("doc_type", docType);
    if (afterId) qs.set("after_id", afterId);
    return this.request(`/documents?${qs.toString()}`);
  }

  getAssortmentItem(id: string): Promise<AssortmentItem> {
    return this.request(`/catalog/assortment/${id}`);
  }

  updateAssortmentItem(
    id: string,
    payload: Record<string, unknown>,
  ): Promise<AssortmentItem> {
    return this.request(`/catalog/assortment/${id}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  }

  getDocumentById(id: string): Promise<DocumentRecord> {
    return this.request(`/documents/${id}`);
  }

  getStockBalances(): Promise<StockBalance[]> {
    return this.request("/inventory/balances");
  }

  getProfitabilityReport(): Promise<
    Array<{
      group_id?: string | null;
      group_name: string;
      revenue_minor: number;
      cogs_minor?: number | null;
      profit_minor?: number | null;
    }>
  > {
    return this.request("/reporting/profitability");
  }

  getTurnoverReport(): Promise<
    Array<{
      assortment_id: string;
      assortment_name: string;
      inward_qty: string;
      outward_qty: string;
    }>
  > {
    return this.request("/reporting/turnover");
  }

  getSettlementsReport(): Promise<
    Array<{
      counterparty_id: string;
      counterparty_name: string;
      demands_minor: number;
      supplies_minor: number;
      balance_minor: number;
    }>
  > {
    return this.request("/reporting/settlements");
  }

  issueSseTicket(): Promise<{ ticket: string }> {
    return this.request("/events/ticket", { method: "POST" });
  }
}
