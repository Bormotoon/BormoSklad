import { useState } from "react";

export function PosApp() {
  const [barcode, setBarcode] = useState("");
  const [pendingSync, setPendingSync] = useState(0);

  return (
    <div style={{ fontFamily: "system-ui", padding: 24 }}>
      <h1>BormoSklad POS / TSD (SQLite WAL Offline Mode)</h1>
      <p>Очередь синхронизации: {pendingSync} чеков</p>
      <input
        value={barcode}
        onChange={(e) => setBarcode(e.target.value)}
        placeholder="Сканируйте штрихкод или DataMatrix..."
      />
      <button type="button" onClick={() => setPendingSync((c) => c + 1)}>
        Пробить чек (офлайн)
      </button>
    </div>
  );
}
