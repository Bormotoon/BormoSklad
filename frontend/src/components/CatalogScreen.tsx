import { useMemo, useRef } from "react";
import {
  createColumnHelper,
  flexRender,
  getCoreRowModel,
  useReactTable,
} from "@tanstack/react-table";
import { useVirtualizer } from "@tanstack/react-virtual";
import type { AssortmentItem, StockBalance } from "../api/client";
import { formatMinorMoney } from "../api/client";

interface CatalogRow extends AssortmentItem {
  stock_qty: string;
  reserve_qty: string;
  available_qty: string;
}

function addScaledQty(a: string, b: string): string {
  const toMicros = (s: string): bigint => {
    const neg = s.startsWith("-");
    const clean = neg ? s.slice(1) : s;
    const [intPart = "0", fracPart = ""] = clean.split(".");
    const padded = `${fracPart}000000`.slice(0, 6);
    const val = BigInt(intPart || "0") * 1_000_000n + BigInt(padded);
    return neg ? -val : val;
  };
  const total = toMicros(a) + toMicros(b);
  const neg = total < 0n;
  const abs = neg ? -total : total;
  const whole = abs / 1_000_000n;
  const frac = (abs % 1_000_000n).toString().padStart(6, "0");
  return `${neg ? "-" : ""}${whole}.${frac}`;
}

const columnHelper = createColumnHelper<CatalogRow>();

export function CatalogScreen({
  items,
  balances,
}: {
  items: AssortmentItem[];
  balances: StockBalance[];
}) {
  const parentRef = useRef<HTMLDivElement>(null);

  const data = useMemo<CatalogRow[]>(() => {
    const map = new Map<string, { stock: string; reserve: string; avail: string }>();
    for (const b of balances) {
      const prev = map.get(b.assortment_id);
      if (!prev) {
        map.set(b.assortment_id, {
          stock: b.stock_qty,
          reserve: b.reserve_qty,
          avail: b.available_qty,
        });
      } else {
        map.set(b.assortment_id, {
          stock: addScaledQty(prev.stock, b.stock_qty),
          reserve: addScaledQty(prev.reserve, b.reserve_qty),
          avail: addScaledQty(prev.avail, b.available_qty),
        });
      }
    }
    return items.map((it) => {
      const b = map.get(it.id);
      return {
        ...it,
        stock_qty: b?.stock ?? "0.000000",
        reserve_qty: b?.reserve ?? "0.000000",
        available_qty: b?.avail ?? "0.000000",
      };
    });
  }, [items, balances]);

  const columns = useMemo(
    () => [
      columnHelper.accessor("code", {
        header: "Код",
        cell: (i) => i.getValue() ?? "—",
      }),
      columnHelper.accessor("name", { header: "Наименование" }),
      columnHelper.accessor("kind", { header: "Тип" }),
      columnHelper.accessor("buy_price_minor", {
        header: "Закупочная",
        cell: (i) => formatMinorMoney(i.getValue()),
      }),
      columnHelper.accessor("stock_qty", { header: "Остаток" }),
      columnHelper.accessor("reserve_qty", { header: "Резерв" }),
      columnHelper.accessor("available_qty", { header: "Доступно" }),
    ],
    [],
  );

  const table = useReactTable({
    data,
    columns,
    getCoreRowModel: getCoreRowModel(),
  });

  const { rows } = table.getRowModel();
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => 40,
    overscan: 12,
  });

  const vItems = virtualizer.getVirtualItems();
  const paddingTop = vItems.length > 0 ? vItems[0].start : 0;
  const paddingBottom =
    vItems.length > 0 ? virtualizer.getTotalSize() - vItems[vItems.length - 1].end : 0;

  return (
    <div className="rounded-xl border border-slate-200 bg-white shadow-sm">
      <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3">
        <h2 className="text-base font-semibold text-slate-800">
          Каталог и остатки ({data.length})
        </h2>
      </div>
      <div ref={parentRef} className="h-[480px] overflow-auto">
        <table className="w-full border-collapse text-left text-sm">
          <thead className="sticky top-0 z-10 bg-slate-100 text-xs font-medium uppercase text-slate-600">
            {table.getHeaderGroups().map((hg) => (
              <tr key={hg.id}>
                {hg.headers.map((h) => (
                  <th key={h.id} className="border-b border-slate-200 px-3 py-2">
                    {flexRender(h.column.columnDef.header, h.getContext())}
                  </th>
                ))}
              </tr>
            ))}
          </thead>
          <tbody>
            {paddingTop > 0 && (
              <tr>
                <td colSpan={columns.length} style={{ height: `${paddingTop}px` }} />
              </tr>
            )}
            {vItems.map((vRow) => {
              const row = rows[vRow.index];
              return (
                <tr
                  key={row.id}
                  className="border-b border-slate-100 hover:bg-slate-50"
                  style={{ height: `${vRow.size}px` }}
                >
                  {row.getVisibleCells().map((cell) => (
                    <td key={cell.id} className="px-3 py-2">
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </td>
                  ))}
                </tr>
              );
            })}
            {paddingBottom > 0 && (
              <tr>
                <td colSpan={columns.length} style={{ height: `${paddingBottom}px` }} />
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
