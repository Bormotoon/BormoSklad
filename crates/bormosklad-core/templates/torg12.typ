#let doc = json(bytes(sys.inputs.at("data")))

#set page(
  paper: "a4",
  margin: (x: 12mm, y: 12mm),
  footer: context [
    #set text(size: 7.5pt, fill: luma(100))
    #grid(
      columns: (1fr, auto),
      [ТОРГ-12 № #doc.doc_number от #doc.moment],
      [Стр. #counter(page).display("1 / 1", both: true)],
    )
  ],
)
#set text(font: "Liberation Sans", size: 8.5pt, lang: "ru")

#align(right)[#text(size: 7.5pt)[Унифицированная форма № ТОРГ-12]]
#align(center)[#text(size: 11pt, weight: "bold")[ТОВАРНАЯ НАКЛАДНАЯ № #doc.doc_number от #doc.moment]]

#v(8pt)

#table(
  columns: (90pt, 1fr),
  stroke: 0.5pt + luma(150),
  inset: 5pt,
  [*Грузоотправитель:*], [#doc.org.name, ИНН #doc.org.inn, КПП #doc.org.kpp, #doc.org.address],
  [*Грузополучатель:*], [#doc.cp.name, ИНН #doc.cp.inn, КПП #doc.cp.kpp, #doc.cp.address],
  [*Склад отгрузки:*], [#doc.warehouse_name],
  [*Плательщик:*], [#doc.cp.name (#doc.cp.bank_info)],
)

#v(8pt)

#table(
  columns: (22pt, 50pt, 1fr, 44pt, 40pt, 56pt, 38pt, 38pt, 52pt, 58pt),
  stroke: 0.5pt + luma(120),
  fill: (_, y) => if y == 0 { luma(238) },
  inset: 3.5pt,
  align: (center, left, left, center, right, right, center, center, right, right),
  table.header(
    [*№*], [*Код*], [*Товар (наименование, сорт)*], [*Ед. (ОКЕИ)*], [*Кол-во*], [*Цена*], [*Скидка*], [*НДС*], [*Сумма НДС*], [*Сумма с НДС*],
  ),
  ..doc.positions.map(p => (
    [#p.idx],
    [#p.sku],
    [#p.name#if p.tracking_codes != "" [ \ #emph[КИЗ: #p.tracking_codes]]],
    [#p.uom (#p.uom_code)],
    [#p.qty],
    [#p.price_fmt],
    [#p.discount_fmt],
    [#p.vat_label],
    [#p.vat_fmt],
    [#p.sum_fmt],
  )).flatten(),
  table.cell(colspan: 4, align: right)[*Итого:*],
  [*#doc.total_qty_fmt*],
  [],
  [],
  [],
  [*#doc.total_vat_fmt*],
  [*#doc.total_fmt*],
)

#v(8pt)
Товарная накладная содержит *#doc.items_count* порядковых номеров, всего отпущено *#doc.total_qty_fmt* ед. на сумму *#doc.total_fmt* (в т.ч. НДС: *#doc.total_vat_fmt*). \
*Сумма прописью:* #doc.total_words.

#v(16pt)
#grid(
  columns: (1fr, 1fr),
  column-gutter: 24pt,
  [
    Отпуск груза разрешил: \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_ \
    Отпуск груза произвёл: \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_ \
    М.П.
  ],
  [
    Груз принял: \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_ \
    Груз получил грузополучатель: \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_ \
    М.П.
  ],
)
