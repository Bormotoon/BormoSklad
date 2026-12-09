import { useEffect, useState } from "react";
import { Copy, Download, Tag } from "lucide-react";
import type { ApiClient } from "../api/client";

function clampMm(v: number): number {
  if (!Number.isFinite(v)) return 40;
  return Math.max(10, Math.min(200, Math.round(v)));
}

export function LabelEditor({ client }: { client: ApiClient }) {
  const [title, setTitle] = useState("Кофе зерновой 1кг");
  const [barcode, setBarcode] = useState("010460000000000121abc");
  const [price, setPrice] = useState("1 250.00 ₽");
  const [lang, setLang] = useState<"zpl" | "tspl">("zpl");
  const [barcodeType, setBarcodeType] = useState<
    "datamatrix" | "gs1_128" | "ean13" | "price_tag"
  >("datamatrix");
  const [dpi, setDpi] = useState<203 | 300>(203);
  const [widthMm, setWidthMm] = useState(58);
  const [heightMm, setHeightMm] = useState(40);
  const [commands, setCommands] = useState("");
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void client
        .generateThermalLabel(
          {
            lang,
            title,
            barcode_data: barcode,
            price_text: price,
            barcode_type: barcodeType,
            dpi,
            width_mm: clampMm(widthMm),
            height_mm: clampMm(heightMm),
          },
          controller.signal,
        )
        .then((out) => setCommands(out))
        .catch((err: unknown) => {
          if (err instanceof DOMException && err.name === "AbortError") return;
          setCommands("Ошибка генерации этикетки на сервере");
        });
    }, 250);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [client, lang, title, barcode, price, barcodeType, dpi, widthMm, heightMm]);

  const handleCopy = async () => {
    if (!commands) return;
    await navigator.clipboard?.writeText(commands);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  const handleDownload = () => {
    const blob = new Blob([commands], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `label.${lang}`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  return (
    <div className="grid gap-6 md:grid-cols-2">
      <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <div className="flex items-center gap-2">
          <Tag className="h-5 w-5 text-slate-700" />
          <h2 className="text-base font-semibold">Редактор термоэтикеток (ZPL / TSPL)</h2>
        </div>
        <div className="grid grid-cols-2 gap-3 text-sm">
          <label className="block">
            <span className="text-slate-600">Язык</span>
            <select
              value={lang}
              onChange={(e) => setLang(e.target.value as "zpl" | "tspl")}
              className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
            >
              <option value="zpl">ZPL II (Zebra)</option>
              <option value="tspl">TSPL (TSC / Godex)</option>
            </select>
          </label>
          <label className="block">
            <span className="text-slate-600">Штрихкод</span>
            <select
              value={barcodeType}
              onChange={(e) =>
                setBarcodeType(
                  e.target.value as "datamatrix" | "gs1_128" | "ean13" | "price_tag",
                )
              }
              className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
            >
              <option value="datamatrix">GS1 DataMatrix</option>
              <option value="gs1_128">GS1-128</option>
              <option value="ean13">EAN-13</option>
              <option value="price_tag">Ценник</option>
            </select>
          </label>
          <label className="block">
            <span className="text-slate-600">DPI</span>
            <select
              value={dpi}
              onChange={(e) => setDpi(Number(e.target.value) as 203 | 300)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
            >
              <option value={203}>203 DPI</option>
              <option value={300}>300 DPI</option>
            </select>
          </label>
          <div className="grid grid-cols-2 gap-2">
            <label className="block">
              <span className="text-slate-600">Ширина</span>
              <input
                type="number"
                min={10}
                max={200}
                value={widthMm}
                onChange={(e) => setWidthMm(clampMm(Number(e.target.value)))}
                className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-1.5"
              />
            </label>
            <label className="block">
              <span className="text-slate-600">Высота</span>
              <input
                type="number"
                min={10}
                max={200}
                value={heightMm}
                onChange={(e) => setHeightMm(clampMm(Number(e.target.value)))}
                className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-1.5"
              />
            </label>
          </div>
        </div>
        <label className="block text-sm">
          <span className="text-slate-600">Наименование</span>
          <input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
          />
        </label>
        <label className="block text-sm">
          <span className="text-slate-600">Код маркировки / Штрихкод</span>
          <input
            value={barcode}
            onChange={(e) => setBarcode(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-mono"
          />
        </label>
        <label className="block text-sm">
          <span className="text-slate-600">Цена</span>
          <input
            value={price}
            onChange={(e) => setPrice(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
          />
        </label>
      </div>

      <div className="space-y-4">
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="mb-2 flex items-center justify-between text-xs text-slate-500">
            <span className="font-semibold uppercase tracking-wider">
              Превью этикетки ({widthMm} × {heightMm} мм)
            </span>
            <span>{dpi} DPI</span>
          </div>
          <div className="flex items-center justify-center overflow-auto rounded-lg border border-dashed border-slate-300 bg-slate-50 p-4">
            <div
              data-testid="label-preview-canvas"
              style={{
                width: `${Math.min(340, widthMm * 4)}px`,
                height: `${Math.min(260, heightMm * 4)}px`,
                backgroundImage:
                  "linear-gradient(to right, rgba(148,163,184,0.22) 1px, transparent 1px), linear-gradient(to bottom, rgba(148,163,184,0.22) 1px, transparent 1px)",
                backgroundSize: "16px 16px",
              }}
              className="flex flex-col justify-between rounded border border-slate-400 bg-white p-3 text-slate-900 shadow-inner"
            >
              <div className="truncate text-xs font-bold">{title || "Без названия"}</div>
              <div className="flex items-center justify-between gap-2">
                {barcodeType !== "price_tag" ? (
                  <div className="flex h-12 w-12 shrink-0 items-center justify-center border border-slate-800 bg-slate-900 text-[9px] font-mono text-white">
                    {barcodeType === "datamatrix" ? "DM" : barcodeType.toUpperCase()}
                  </div>
                ) : (
                  <div className="text-[10px] text-slate-400">ЦЕННИК</div>
                )}
                <div className="text-right font-mono text-sm font-bold">{price || "0.00 ₽"}</div>
              </div>
              <div className="truncate font-mono text-[10px] text-slate-600">{barcode}</div>
            </div>
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-slate-950 p-4 text-slate-100 shadow-sm">
          <div className="mb-2 flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Команды принтера ({lang.toUpperCase()})
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => void handleCopy()}
                className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-1 text-xs hover:bg-slate-800"
              >
                <Copy className="h-3.5 w-3.5" />
                {copied ? "Скопировано" : "Копировать"}
              </button>
              <button
                type="button"
                onClick={handleDownload}
                className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-1 text-xs hover:bg-slate-800"
              >
                <Download className="h-3.5 w-3.5" />
                Скачать
              </button>
            </div>
          </div>
          <pre className="max-h-80 overflow-auto whitespace-pre-wrap font-mono text-xs text-emerald-300">
            {commands}
          </pre>
        </div>
      </div>
    </div>
  );
}
