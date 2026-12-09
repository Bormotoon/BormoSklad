import { useState } from "react";

interface CartLine {
  assortment_id: string;
  name: string;
  price_minor: number;
  qty: number;
  discount_bps: number;
}

type PaymentMethod = "cash" | "card" | "sbp";

export function App() {
  const [shiftOpen, setShiftOpen] = useState(true);
  const [cart, setCart] = useState<CartLine[]>([]);
  const [barcode, setBarcode] = useState("");
  const [paymentMethod, setPaymentMethod] = useState<PaymentMethod>("card");
  const [pendingSyncCount, setPendingSyncCount] = useState(0);
  const [statusMsg, setStatusMsg] = useState("Касса готова к работе");

  const addSampleItem = () => {
    if (!barcode.trim()) return;
    setCart((prev) => [
      ...prev,
      {
        assortment_id: barcode.trim(),
        name: `Товар ${barcode.trim()}`,
        price_minor: 150_0000,
        qty: 1,
        discount_bps: 0,
      },
    ]);
    setBarcode("");
  };

  const totalMinor = cart.reduce((acc, ln) => {
    const net = Math.round((ln.price_minor * ln.qty * (10_000 - ln.discount_bps)) / 10_000);
    return acc + net;
  }, 0);

  const checkout = (receiptType: "SELL" | "RETURN") => {
    if (!shiftOpen || cart.length === 0) return;
    setPendingSyncCount((c) => c + 1);
    setCart([]);
    setStatusMsg(
      `Чек (${receiptType}, ${paymentMethod}) на ${(totalMinor / 10_000).toFixed(2)} ₽ поставлен в WAL-очередь`,
    );
  };

  return (
    <div style={{ fontFamily: "system-ui, sans-serif", padding: 20, maxWidth: 960, margin: "0 auto" }}>
      <header style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h1>BormoSklad POS</h1>
        <div>
          <span>Офлайн-очередь: {pendingSyncCount} </span>
          <button type="button" onClick={() => setShiftOpen((s) => !s)}>
            {shiftOpen ? "Закрыть смену" : "Открыть смену"}
          </button>
        </div>
      </header>
      <p>{statusMsg}</p>
      <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
        <input
          aria-label="Штрихкод или DataMatrix"
          value={barcode}
          onChange={(e) => setBarcode(e.target.value)}
          placeholder="Сканируйте штрихкод / DataMatrix..."
          style={{ flex: 1, padding: 8 }}
        />
        <button type="button" onClick={addSampleItem}>
          Добавить
        </button>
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
        <button type="button" disabled={!shiftOpen || cart.length === 0} onClick={() => checkout("SELL")}>
          Пробить чек
        </button>
        <button type="button" disabled={!shiftOpen || cart.length === 0} onClick={() => checkout("RETURN")}>
          Возврат
        </button>
      </div>
    </div>
  );
}
