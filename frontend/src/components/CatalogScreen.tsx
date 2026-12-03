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
    const map = new Map<string, StockBalance>();
    for (const b of balances) {
      map.set(b.assortment_id, b);
    }
    return items.map((it) => {
      const b = map.get(it.id);
      return {
        ...it,
        stock_qty: b?.stock_qty ?? "0.000000",
        reserve_qty: b?.reserve_qty ?? "0.000000",
        available_qty: b?.available_qty ?? "0.000000",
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
          <tbody
            style={{ height: `${virtualizer.getTotalSize()}px`, position: "relative" }}
          >
            {virtualizer.getVirtualItems().map((vRow) => {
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
          </tbody>
        </table>
      </div>
    </div>
  );
}
