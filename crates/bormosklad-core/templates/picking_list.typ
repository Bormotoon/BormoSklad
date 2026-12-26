#let doc = json(bytes(sys.inputs.at("data")))

#set page(
  paper: "a4",
  margin: (x: 12mm, y: 12mm),
  footer: context [
    #set text(size: 7.5pt, fill: luma(100))
    #grid(
      columns: (1fr, auto),
      [Лист сборки № #doc.doc_number от #doc.moment],
      [Стр. #counter(page).display("1 / 1", both: true)],
    )
  ],
)
#set text(font: "Liberation Sans", size: 9pt, lang: "ru")

#text(size: 13pt, weight: "bold")[Лист сборки (Picking List) № #doc.doc_number]
#v(4pt)
Дата: #doc.moment | Склад: *#doc.warehouse_name* | Получатель: *#doc.cp.name*

#v(8pt)

#table(
  columns: (24pt, 72pt, 1fr, 40pt, 54pt, 48pt),
  stroke: 0.5pt + luma(120),
  fill: (_, y) => if y == 0 { luma(238) },
  inset: 5pt,
  align: (center, left, left, center, right, center),
  table.header(
    [*№*], [*Артикул*], [*Товар*], [*Ед.*], [*Кол-во*], [*Собрано*],
  ),
  ..doc.positions.map(p => (
    [#p.idx],
    [#p.sku],
    [#p.name#if p.tracking_codes != "" [ \ #emph[КИЗ: #p.tracking_codes]]],
    [#p.uom (#p.uom_code)],
    [#p.qty],
    [#box(width: 10pt, height: 10pt, stroke: 0.6pt + black)],
  )).flatten(),
)

#v(10pt)
Всего позиций: *#doc.items_count*, общее количество: *#doc.total_qty_fmt* ед.

#v(18pt)
#grid(
  columns: (1fr, 1fr),
  [Сборщик: \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_],
  [Контролёр ОТК: \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_],
)
