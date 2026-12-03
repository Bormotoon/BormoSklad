import { useState } from "react";
import { Tag } from "lucide-react";

export function LabelEditor() {
  const [title, setTitle] = useState("Кофе зерновой 1кг");
  const [barcode, setBarcode] = useState("010460000000000121abc");
  const [price, setPrice] = useState("1 250.00 ₽");
  const [lang, setLang] = useState<"zpl" | "tspl">("zpl");
  const [dpi, setDpi] = useState<203 | 300>(203);
  const [widthMm, setWidthMm] = useState(58);
  const [heightMm, setHeightMm] = useState(40);

  const previewCommands =
    lang === "zpl"
      ? `^XA\n^CI28\n^PW${widthMm * (dpi === 300 ? 12 : 8)}\n^LL${heightMm * (dpi === 300 ? 12 : 8)}\n^FO32,32^A0N,28,28^FD${title}^FS\n^FO32,80^BXN,4,200,0,0,1,_^FH_^FD_1${barcode}^FS\n^FO32,224^A0N,36,36^FD${price}^FS\n^XZ`
      : `SIZE ${widthMm} mm,${heightMm} mm\nGAP 2 mm,0 mm\nCLS\nTEXT 32,32,"3",0,1,1,"${title}"\nDMATRIX 32,80,120,120,"~1${barcode}"\nTEXT 32,224,"3",0,1,1,"${price}"\nPRINT 1,1`;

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
          <label className="block">
            <span className="text-slate-600">Ширина (мм)</span>
            <input
              type="number"
              value={widthMm}
              onChange={(e) => setWidthMm(Number(e.target.value))}
              className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
            />
          </label>
          <label className="block">
            <span className="text-slate-600">Высота (мм)</span>
            <input
              type="number"
              value={heightMm}
              onChange={(e) => setHeightMm(Number(e.target.value))}
              className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
            />
          </label>
        </div>
        <input
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
          placeholder="Наименование"
        />
        <input
          value={barcode}
          onChange={(e) => setBarcode(e.target.value)}
          className="w-full rounded-lg border border-slate-300 px-3 py-1.5 font-mono text-sm"
          placeholder="DataMatrix / GS1-128 / EAN-13"
        />
        <input
          value={price}
          onChange={(e) => setPrice(e.target.value)}
          className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
          placeholder="Цена"
        />
      </div>

      <div className="space-y-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <h3 className="text-sm font-semibold text-slate-700">
          Миллиметровая сетка ({widthMm}×{heightMm} мм)
        </h3>
        <div
          className="relative flex flex-col justify-between rounded border-2 border-dashed border-slate-400 p-3"
          style={{
            width: `${widthMm * 4}px`,
            height: `${heightMm * 4}px`,
            backgroundImage:
              "linear-gradient(to right, #e2e8f0 1px, transparent 1px), linear-gradient(to bottom, #e2e8f0 1px, transparent 1px)",
            backgroundSize: "8px 8px",
          }}
        >
          <div className="truncate text-xs font-semibold text-slate-900">{title}</div>
          <div className="font-mono text-[10px] text-slate-600">[DataMatrix: {barcode.slice(0, 16)}…]</div>
          <div className="text-sm font-bold text-slate-900">{price}</div>
        </div>
        <pre className="overflow-auto rounded-lg bg-slate-900 p-3 text-xs text-emerald-300">
          {previewCommands}
        </pre>
      </div>
    </div>
  );
}
