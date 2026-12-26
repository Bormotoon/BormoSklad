import { useEffect, useState } from "react";
import type { ApiClient, AssortmentItem } from "../../api/client";
import { formatMinorExact, parseMinorMoney } from "../../utils/money";
import { ErrorAlert } from "../shared/ErrorAlert";

export function ProductDetailScreen({
  client,
  productId,
  onBack,
}: {
  client: ApiClient;
  productId: string;
  onBack: () => void;
}) {
  const [item, setItem] = useState<AssortmentItem | null>(null);
  const [name, setName] = useState("");
  const [article, setArticle] = useState("");
  const [priceText, setPriceText] = useState("0.00");
  const [barcodeText, setBarcodeText] = useState("");
  const [trackingType, setTrackingType] = useState("NONE");
  const [error, setError] = useState<string | null>(null);
  const [savedMsg, setSavedMsg] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    void client
      .getAssortmentItem(productId)
      .then((found) => {
        if (!active || !found) return;
        setItem(found);
        setName(found.name);
        setArticle(found.article ?? "");
        const firstPrice = found.sale_prices?.[0];
        const rawMinor =
          typeof firstPrice?.value_minor === "number"
            ? firstPrice.value_minor
            : typeof firstPrice?.value === "number"
              ? firstPrice.value
              : 0;
        setPriceText(formatMinorExact(rawMinor));
        setBarcodeText((found.barcodes ?? []).map((b) => b.value).join(", "));
        setTrackingType(found.tracking_type ?? "NONE");
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      active = false;
    };
  }, [client, productId]);

  const handleSave = async () => {
    setError(null);
    setSavedMsg(null);
    try {
      const priceMinor = parseMinorMoney(priceText);
      const barcodes = barcodeText
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean)
        .map((value) => ({ type: "ean13", value }));
      await client.updateAssortmentItem(productId, {
        name: name.trim(),
        article: article.trim() || null,
        sale_prices: [{ value_minor: priceMinor, currency: "RUB" }],
        barcodes,
        tracking_type: trackingType,
      });
      setSavedMsg("Карточка товара сохранена");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <section className="space-y-4">
      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={onBack}
          className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50"
        >
          ← Назад в каталог
        </button>
        <h2 className="text-xl font-semibold text-slate-900">
          Карточка товара {item ? `— ${item.name}` : ""}
        </h2>
      </div>
      <ErrorAlert message={error} />
      {savedMsg && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
          {savedMsg}
        </div>
      )}
      <div className="grid gap-4 rounded-xl border border-slate-200 bg-white p-5 md:grid-cols-2">
        <label className="block text-sm">
          <span className="text-slate-600">Наименование</span>
          <input
            aria-label="Наименование товара"
            value={name}
            onChange={(e) => setName(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
          />
        </label>
        <label className="block text-sm">
          <span className="text-slate-600">Артикул</span>
          <input
            aria-label="Артикул"
            value={article}
            onChange={(e) => setArticle(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
          />
        </label>
        <label className="block text-sm">
          <span className="text-slate-600">Цена продажи (₽)</span>
          <input
            aria-label="Цена продажи"
            value={priceText}
            onChange={(e) => setPriceText(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 tabular-nums"
          />
        </label>
        <label className="block text-sm">
          <span className="text-slate-600">Тип учёта</span>
          <select
            aria-label="Тип учёта"
            value={trackingType}
            onChange={(e) => setTrackingType(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
          >
            <option value="NONE">Обычный</option>
            <option value="LOT">Партионный (FEFO)</option>
            <option value="SERIAL">Серийный</option>
            <option value="MARKING">Маркировка (Честный ЗНАК)</option>
          </select>
        </label>
        <label className="block text-sm md:col-span-2">
          <span className="text-slate-600">Штрихкоды (через запятую)</span>
          <input
            aria-label="Штрихкоды"
            value={barcodeText}
            onChange={(e) => setBarcodeText(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs"
          />
        </label>
        <div className="md:col-span-2">
          <button
            type="button"
            onClick={() => void handleSave()}
            className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
          >
            Сохранить изменения
          </button>
        </div>
      </div>
    </section>
  );
}
