import { useMemo, useRef, useState } from "react";
import {
  createColumnHelper,
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  type SortingState,
  useReactTable,
} from "@tanstack/react-table";
import { useVirtualizer } from "@tanstack/react-virtual";
import { Plus, Search } from "lucide-react";
import type { ApiClient, AssortmentItem, StockBalance } from "../api/client";
import { formatMinorMoney, parseDecimalToMicros } from "../api/client";

interface CatalogRow extends AssortmentItem {
  stock_qty: string;
  reserve_qty: string;
  available_qty: string;
}

function addScaledQty(a: string, b: string): string {
  const total = parseDecimalToMicros(a) + parseDecimalToMicros(b);
  const neg = total < 0n;
  const abs = neg ? -total : total;
  const whole = abs / 1_000_000n;
  const frac = (abs % 1_000_000n).toString().padStart(6, "0");
  return `${neg ? "-" : ""}${whole}.${frac}`;
}

const columnHelper = createColumnHelper<CatalogRow>();

export function CatalogScreen({
  client,
  items,
  balances,
  onCreated,
  hasNextPage,
  isFetchingNextPage,
  onLoadMore,
  onOpenDetail,
}: {
  client?: ApiClient;
  items: AssortmentItem[];
  balances: StockBalance[];
  onCreated?: () => void;
  hasNextPage?: boolean;
  isFetchingNextPage?: boolean;
  onLoadMore?: () => void;
  onOpenDetail?: (id: string) => void;
}) {
  const parentRef = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState("");
  const [sorting, setSorting] = useState<SortingState>([]);
  const [newName, setNewName] = useState("");
  const [newKind, setNewKind] = useState<AssortmentItem["kind"]>("product");
  const [creating, setCreating] = useState(false);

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
    const q = query.trim().toLowerCase();
    return items
      .filter(
        (it) =>
          !q ||
          it.name.toLowerCase().includes(q) ||
          (it.code ?? "").toLowerCase().includes(q) ||
          (it.article ?? "").toLowerCase().includes(q),
      )
      .map((it) => {
        const b = map.get(it.id);
        return {
          ...it,
          stock_qty: b?.stock ?? "0.000000",
          reserve_qty: b?.reserve ?? "0.000000",
          available_qty: b?.avail ?? "0.000000",
        };
      });
  }, [items, balances, query]);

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
    state: { sorting },
    onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });

  const { rows } = table.getRowModel();
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => 40,
    overscan: 12,
  });

  const handleQuickCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!client || !newName.trim() || creating) return;
    setCreating(true);
    try {
      await client.createAssortment({ name: newName.trim(), kind: newKind });
      setNewName("");
      onCreated?.();
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="relative flex-1 min-w-[220px] max-w-sm">
          <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
          <input
            aria-label="Поиск по каталогу"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Поиск по названию, коду, артикулу..."
            className="w-full rounded-lg border border-slate-300 bg-white py-1.5 pl-9 pr-3 text-sm"
          />
        </div>
        {client && (
          <form onSubmit={handleQuickCreate} className="flex items-center gap-2">
            <input
              aria-label="Название новой позиции"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder="Новый товар / услуга"
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm"
            />
            <select
              aria-label="Тип новой позиции"
              value={newKind}
              onChange={(e) => setNewKind(e.target.value as AssortmentItem["kind"])}
              className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-sm"
            >
              <option value="product">Товар</option>
              <option value="variant">Модификация</option>
              <option value="bundle">Комплект</option>
              <option value="service">Услуга</option>
            </select>
            <button
              type="submit"
              disabled={creating || !newName.trim()}
              className="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50"
            >
              <Plus className="h-4 w-4" />
              Создать
            </button>
          </form>
        )}
      </div>

      <div className="rounded-xl border border-slate-200 bg-white shadow-sm">
        <div ref={parentRef} className="h-[520px] overflow-auto">
          <table className="w-full border-collapse text-left text-sm">
            <thead className="sticky top-0 z-10 bg-slate-100 text-xs font-semibold uppercase text-slate-600">
              {table.getHeaderGroups().map((hg) => (
                <tr key={hg.id}>
                  {hg.headers.map((h) => (
                    <th
                      key={h.id}
                      onClick={h.column.getToggleSortingHandler()}
                      className="cursor-pointer select-none border-b border-slate-200 px-3 py-2.5"
                    >
                      {flexRender(h.column.columnDef.header, h.getContext())}
                      {h.column.getIsSorted() === "asc"
                        ? " ↑"
                        : h.column.getIsSorted() === "desc"
                          ? " ↓"
                          : ""}
                    </th>
                  ))}
                </tr>
              ))}
            </thead>
            <tbody>
              {virtualizer.getVirtualItems().length === 0 ? (
                <tr>
                  <td colSpan={columns.length} className="px-4 py-8 text-center text-slate-400">
                    Позиции не найдены
                  </td>
                </tr>
              ) : (
                virtualizer.getVirtualItems().map((vr) => {
                  const row = rows[vr.index];
                  return (
                    <tr
                      key={row.id}
                      onClick={() => onOpenDetail?.(row.original.id)}
                      className={`border-b border-slate-100 hover:bg-slate-50 ${
                        onOpenDetail ? "cursor-pointer" : ""
                      }`}
                    >
                      {row.getVisibleCells().map((cell) => (
                        <td key={cell.id} className="px-3 py-2 text-slate-800">
                          {flexRender(cell.column.columnDef.cell, cell.getContext())}
                        </td>
                      ))}
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
        {hasNextPage && onLoadMore && (
          <div className="border-t border-slate-200 p-3 text-center">
            <button
              type="button"
              disabled={isFetchingNextPage}
              onClick={onLoadMore}
              className="rounded-lg border border-slate-300 bg-white px-4 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              {isFetchingNextPage ? "Загрузка..." : "Загрузить ещё"}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
