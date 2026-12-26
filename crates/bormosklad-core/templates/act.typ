#let doc = json(bytes(sys.inputs.at("data")))

#set page(
  paper: "a4",
  margin: (x: 15mm, y: 15mm),
  footer: context [
    #set text(size: 7.5pt, fill: luma(100))
    #grid(
      columns: (1fr, auto),
      [Акт № #doc.doc_number от #doc.moment],
      [Стр. #counter(page).display("1 / 1", both: true)],
    )
  ],
)
#set text(font: "Liberation Sans", size: 9pt, lang: "ru")

#text(size: 13pt, weight: "bold")[Акт № #doc.doc_number от #doc.moment]
#line(length: 100%, stroke: 1pt + black)
#v(8pt)

*Исполнитель:* #doc.org.name, ИНН #doc.org.inn, КПП #doc.org.kpp, #doc.org.address \
*Заказчик:* #doc.cp.name, ИНН #doc.cp.inn, КПП #doc.cp.kpp, #doc.cp.address

#v(8pt)

#table(
  columns: (24pt, 1fr, 38pt, 48pt, 72pt, 78pt),
  stroke: 0.5pt + luma(120),
  fill: (_, y) => if y == 0 { luma(238) },
  inset: 5pt,
  align: (center, left, center, right, right, right),
  table.header(
    [*№*], [*Наименование работ, услуг*], [*Ед.*], [*Кол-во*], [*Цена*], [*Сумма*],
  ),
  ..doc.positions.map(p => (
    [#p.idx],
    [#p.name],
    [#p.uom (#p.uom_code)],
    [#p.qty],
    [#p.price_fmt],
    [#p.sum_fmt],
  )).flatten(),
)

#v(8pt)
#align(right)[
  Итого: *#doc.total_fmt* \
  В том числе НДС: *#doc.total_vat_fmt*
]

#v(8pt)
Всего оказано услуг #doc.items_count, на сумму *#doc.total_fmt*. \
*Сумма прописью:* #doc.total_words. \
Вышеперечисленные услуги выполнены полностью и в срок. Заказчик претензий по объёму, качеству и срокам оказания услуг не имеет.

#v(20pt)
#grid(
  columns: (1fr, 1fr),
  column-gutter: 24pt,
  [*Исполнитель:* \ \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_ \ М.П.],
  [*Заказчик:* \ \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_ \ М.П.],
)
