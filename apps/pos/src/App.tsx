import { useCallback, useEffect, useState } from "react";

interface CartLine {
  assortment_id: string;
  name: string;
  price_minor: number;
  qty: number;
  discount_bps: number;
  datamatrix?: string;
}

interface LocalCatalogItem {
  assortment_id: string;
  name: string;
  barcode: string;
  price_minor: number;
  tracking_type: string;
}

interface ClaimedOfflineReceipt {
  sync_id: string;
  shift_id: string;
  receipt_type: string;
  payload_json: string;
  total_minor: number;
  synced: boolean;
}

interface MarkingValidationResult {
  code: string;
  source: string;
  valid: boolean;
  req_id: string;
}

type PaymentMethod = "cash" | "card" | "sbp";

interface TauriInternals {
  invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T>;
}

function getTauriInvoke(): TauriInternals["invoke"] | null {
  const win = window as unknown as { __TAURI_INTERNALS__?: TauriInternals };
  return win.__TAURI_INTERNALS__?.invoke ?? null;
}

const WAL_STORAGE_KEY = "bormosklad_pos_wal_queue";

function readBrowserQueue(): ClaimedOfflineReceipt[] {
  try {
    const raw = window.localStorage.getItem(WAL_STORAGE_KEY);
    return raw ? (JSON.parse(raw) as ClaimedOfflineReceipt[]) : [];
  } catch {
    return [];
  }
}

function writeBrowserQueue(items: ClaimedOfflineReceipt[]): void {
  window.localStorage.setItem(WAL_STORAGE_KEY, JSON.stringify(items));
}

const posBridge = {
  async scanBarcode(barcode: string): Promise<LocalCatalogItem | null> {
    const invoke = getTauriInvoke();
    if (invoke) {
      return invoke<LocalCatalogItem | null>("pos_scan_barcode", { barcode });
    }
    return null;
  },

  async validateMarking(datamatrix: string): Promise<MarkingValidationResult> {
    const invoke = getTauriInvoke();
    if (invoke) {
      return invoke<MarkingValidationResult>("pos_validate_marking", {
        datamatrix,
        gisMtUrl: null,
        gisMtToken: null,
        localModuleUrl: null,
      });
    }
    const valid = datamatrix.startsWith("01") && datamatrix.includes("21");
    return {
      code: datamatrix,
      source: "LOCAL_MODULE_FALLBACK",
      valid,
      req_id: `web-${datamatrix.length}`,
    };
  },

  async enqueueReceipt(
    syncId: string,
    shiftId: string,
    receiptType: "SELL" | "RETURN",
    payloadJson: string,
    totalMinor: number,
  ): Promise<boolean> {
    const invoke = getTauriInvoke();
    if (invoke) {
      return invoke<boolean>("pos_enqueue_receipt", {
        receipt: { sync_id: syncId, shift_id: shiftId, total_minor: totalMinor, synced: false },
        receiptType,
        payloadJson,
      });
    }
    const queue = readBrowserQueue();
    if (queue.some((q) => q.sync_id === syncId)) return false;
    queue.push({
      sync_id: syncId,
      shift_id: shiftId,
      receipt_type: receiptType,
      payload_json: payloadJson,
      total_minor: totalMinor,
      synced: false,
    });
    writeBrowserQueue(queue);
    return true;
  },

  async pendingCount(): Promise<number> {
    const invoke = getTauriInvoke();
    if (invoke) {
      return invoke<number>("pos_pending_count");
    }
    return readBrowserQueue().filter((q) => !q.synced).length;
  },

  async claimPending(): Promise<ClaimedOfflineReceipt[]> {
    const invoke = getTauriInvoke();
    if (invoke) {
      return invoke<ClaimedOfflineReceipt[]>("pos_claim_pending");
    }
    return readBrowserQueue().filter((q) => !q.synced);
  },

  async ackSynced(syncIds: string[]): Promise<void> {
    const invoke = getTauriInvoke();
    if (invoke) {
      await invoke<void>("pos_ack_synced", { syncIds });
      return;
    }
    const set = new Set(syncIds);
    const updated = readBrowserQueue().map((q) =>
      set.has(q.sync_id) ? { ...q, synced: true } : q,
    );
    writeBrowserQueue(updated);
  },

  async nackFailed(syncIds: string[]): Promise<void> {
    const invoke = getTauriInvoke();
    if (invoke) {
      await invoke<void>("pos_nack_failed", { syncIds });
    }
  },

  async encodeReceiptDetailed(
    storeName: string,
    docNumber: string,
    totalMinor: number,
    lines: Array<{ name: string; qty: string; price_minor: number; vat_rate: number }>,
  ): Promise<number[]> {
    const invoke = getTauriInvoke();
    if (invoke) {
      return invoke<number[]>("pos_encode_receipt_detailed", {
        storeName,
        docNumber,
        totalMinor,
        lines,
        qrPayload: null,
      });
    }
    return [];
  },
};

export function App() {
  const [shiftOpen, setShiftOpen] = useState(true);
  const [shiftId] = useState(() =>
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : "00000000-0000-7000-8000-000000000001",
  );
  const [orgId, setOrgId] = useState("");
  const [warehouseId, setWarehouseId] = useState("");
  const [token, setToken] = useState("");
  const [cart, setCart] = useState<CartLine[]>([]);
  const [barcode, setBarcode] = useState("");
  const [paymentMethod, setPaymentMethod] = useState<PaymentMethod>("card");
  const [loyaltyCard, setLoyaltyCard] = useState("");
  const [loyaltyDiscountBps, setLoyaltyDiscountBps] = useState(0);
  const [pendingSyncCount, setPendingSyncCount] = useState(0);
  const [statusMsg, setStatusMsg] = useState("Касса готова к работе");
  const [syncing, setSyncing] = useState(false);

  const refreshPending = useCallback(async () => {
    const count = await posBridge.pendingCount();
    setPendingSyncCount(count);
  }, []);

  useEffect(() => {
    void posBridge.pendingCount().then(setPendingSyncCount);
  }, []);

  const addSampleItem = async () => {
    const code = barcode.trim();
    if (!code) return;
    let datamatrix: string | undefined;
    if (code.startsWith("01") && code.length > 16) {
      const check = await posBridge.validateMarking(code);
      if (!check.valid) {
        setStatusMsg(`Код маркировки отклонён (${check.source})`);
        return;
      }
      datamatrix = code;
    }
    const found = await posBridge.scanBarcode(code);
    setCart((prev) => [
      ...prev,
      {
        assortment_id: found?.assortment_id ?? code,
        name: found?.name ?? `Товар ${code}`,
        price_minor: found?.price_minor ?? 150_0000,
        qty: 1,
        discount_bps: 0,
        datamatrix,
      },
    ]);
    setBarcode("");
  };

  const rawTotalMinor = cart.reduce((acc, ln) => {
    const net = Math.round((ln.price_minor * ln.qty * (10_000 - ln.discount_bps)) / 10_000);
    return acc + net;
  }, 0);
  const totalMinor = Math.round((rawTotalMinor * (10_000 - loyaltyDiscountBps)) / 10_000);

  const checkout = async (receiptType: "SELL" | "RETURN") => {
    if (!shiftOpen || cart.length === 0) return;
    const syncId =
      typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
        ? crypto.randomUUID()
        : `${Date.now()}-${Math.random()}`;
    const docNumber = `POS-${Date.now()}`;
    const payload = {
      retail_shift_id: shiftId,
      organization_id: orgId || shiftId,
      warehouse_id: warehouseId || shiftId,
      doc_number: docNumber,
      sync_id: syncId,
      payment_method: paymentMethod,
      lines: cart.map((ln) => ({
        assortment_id: ln.assortment_id,
        quantity: String(ln.qty),
        price_minor: ln.price_minor,
        datamatrix: ln.datamatrix ?? null,
      })),
    };
    await posBridge.enqueueReceipt(
      syncId,
      shiftId,
      receiptType,
      JSON.stringify(payload),
      totalMinor,
    );
    await posBridge.encodeReceiptDetailed(
      "BormoSklad POS",
      docNumber,
      totalMinor,
      cart.map((ln) => ({
        name: ln.name,
        qty: String(ln.qty),
        price_minor: ln.price_minor,
        vat_rate: 20,
      })),
    );
    setCart([]);
    await refreshPending();
    setStatusMsg(
      `Чек (${receiptType}, ${paymentMethod}) на ${(totalMinor / 10_000).toFixed(2)} ₽ сохранён в SQLite WAL (sync_id=${syncId.slice(0, 8)})`,
    );
  };

  const syncWithServer = useCallback(async () => {
    if (syncing) return;
    setSyncing(true);
    try {
      const pending = await posBridge.claimPending();
      if (pending.length === 0) {
        setStatusMsg("Очередь WAL пуста — всё синхронизировано");
        return;
      }
      const acked: string[] = [];
      const failed: string[] = [];
      for (const item of pending) {
        const endpoint =
          item.receipt_type === "RETURN"
            ? "/api/posap/1.0/entity/retailsalesreturn"
            : "/api/posap/1.0/entity/retaildemand";
        try {
          const res = await fetch(endpoint, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              ...(token ? { Authorization: `Bearer ${token}` } : {}),
            },
            body: item.payload_json,
          });
          if (res.ok) {
            acked.push(item.sync_id);
          } else {
            failed.push(item.sync_id);
          }
        } catch {
          failed.push(item.sync_id);
        }
      }
      if (acked.length > 0) await posBridge.ackSynced(acked);
      if (failed.length > 0) await posBridge.nackFailed(failed);
      await refreshPending();
      setStatusMsg(`Синхронизация: отправлено ${acked.length}, ошибок ${failed.length}`);
    } finally {
      setSyncing(false);
    }
  }, [syncing, token, refreshPending]);

  useEffect(() => {
    const id = window.setInterval(() => {
      if (pendingSyncCount > 0 && token) {
        void syncWithServer();
      }
    }, 15_000);
    return () => window.clearInterval(id);
  }, [pendingSyncCount, token, syncWithServer]);

  return (
    <div style={{ fontFamily: "system-ui, sans-serif", padding: 20, maxWidth: 960, margin: "0 auto" }}>
      <header style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <h1>BormoSklad POS</h1>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <span>Офлайн-очередь WAL: {pendingSyncCount}</span>
          <button type="button" disabled={syncing} onClick={() => void syncWithServer()}>
            {syncing ? "Синхронизация..." : "Синхронизировать с сервером"}
          </button>
          <button type="button" onClick={() => setShiftOpen((s) => !s)}>
            {shiftOpen ? "Закрыть смену" : "Открыть смену"}
          </button>
        </div>
      </header>
      <p>{statusMsg}</p>
      <div style={{ display: "flex", gap: 8, marginBottom: 8 }}>
        <input
          aria-label="Bearer токен кассы"
          value={token}
          onChange={(e) => setToken(e.target.value)}
          placeholder="Bearer токен (для /api/posap/1.0/)"
          style={{ flex: 1, padding: 6 }}
        />
        <input
          aria-label="UUID организации"
          value={orgId}
          onChange={(e) => setOrgId(e.target.value)}
          placeholder="Organization UUID"
          style={{ width: 180, padding: 6 }}
        />
        <input
          aria-label="UUID склада"
          value={warehouseId}
          onChange={(e) => setWarehouseId(e.target.value)}
          placeholder="Warehouse UUID"
          style={{ width: 180, padding: 6 }}
        />
      </div>
      <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
        <input
          aria-label="Штрихкод или DataMatrix"
          value={barcode}
          onChange={(e) => setBarcode(e.target.value)}
          placeholder="Сканируйте штрихкод / DataMatrix..."
          style={{ flex: 1, padding: 8 }}
        />
        <button type="button" onClick={() => void addSampleItem()}>
          Добавить
        </button>
      </div>
      <div style={{ display: "flex", gap: 8, marginBottom: 12, alignItems: "center" }}>
        <input
          aria-label="Карта лояльности покупателя"
          value={loyaltyCard}
          onChange={(e) => {
            const val = e.target.value;
            setLoyaltyCard(val);
            if (val.trim().toUpperCase().startsWith("VIP")) {
              setLoyaltyDiscountBps(1000);
            } else if (val.trim().length >= 4) {
              setLoyaltyDiscountBps(500);
            } else {
              setLoyaltyDiscountBps(0);
            }
          }}
          placeholder="Карта лояльности (VIP -> 10%, обычная -> 5%)..."
          style={{ flex: 1, padding: 6 }}
        />
        <select
          aria-label="Скидка лояльности"
          value={loyaltyDiscountBps}
          onChange={(e) => setLoyaltyDiscountBps(Number.parseInt(e.target.value, 10))}
        >
          <option value={0}>Без скидки (0%)</option>
          <option value={500}>Накопительная 5%</option>
          <option value={1000}>VIP / Бонусная 10%</option>
        </select>
      </div>
      <ul>
        {cart.map((ln, idx) => (
          <li key={`${ln.assortment_id}-${idx}`}>
            {ln.name} × {ln.qty} — {(ln.price_minor / 10_000).toFixed(2)} ₽
          </li>
        ))}
      </ul>
      <div style={{ display: "flex", gap: 10, alignItems: "center", marginTop: 16 }}>
        <strong>Итого: {(totalMinor / 10_000).toFixed(2)} ₽</strong>
        <select
          aria-label="Способ оплаты"
          value={paymentMethod}
          onChange={(e) => setPaymentMethod(e.target.value as PaymentMethod)}
        >
          <option value="cash">Наличные</option>
          <option value="card">Карта</option>
          <option value="sbp">СБП</option>
        </select>
        <button type="button" disabled={!shiftOpen || cart.length === 0} onClick={() => void checkout("SELL")}>
          Пробить чек
        </button>
        <button type="button" disabled={!shiftOpen || cart.length === 0} onClick={() => void checkout("RETURN")}>
          Возврат
        </button>
      </div>
    </div>
  );
}
