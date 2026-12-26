#let doc = json(bytes(sys.inputs.at("data")))

#set page(
  paper: "a4",
  margin: (x: 12mm, y: 12mm),
  footer: context [
    #set text(size: 7.5pt, fill: luma(100))
    #grid(
      columns: (1fr, auto),
      [УПД № #doc.doc_number от #doc.moment],
      [Стр. #counter(page).display("1 / 1", both: true)],
    )
  ],
)
#set text(font: "Liberation Sans", size: 8.5pt, lang: "ru")

#grid(
  columns: (auto, 1fr),
  column-gutter: 10pt,
  box(stroke: 0.75pt + black, inset: 6pt)[
    *Универсальный передаточный документ* \
    Статус: #doc.upd_status
  ],
  align(right)[
    #text(size: 11pt, weight: "bold")[УПД № #doc.doc_number] \
    от #doc.moment \
    Валюта: #doc.currency
  ],
)

#v(8pt)

#table(
  columns: (1fr, 1fr),
  stroke: 0.5pt + luma(140),
  inset: 6pt,
  [
    *Продавец:* #doc.org.name \
    ИНН / КПП: #doc.org.inn / #doc.org.kpp \
    Адрес: #doc.org.address \
    Банк: #doc.org.bank_info
  ],
  [
    *Покупатель:* #doc.cp.name \
    ИНН / КПП: #doc.cp.inn / #doc.cp.kpp \
    Адрес: #doc.cp.address \
    Банк: #doc.cp.bank_info
  ],
)

#v(8pt)

#table(
  columns: (22pt, 55pt, 1fr, 34pt, 44pt, 60pt, 34pt, 56pt, 64pt),
  stroke: 0.5pt + luma(120),
  fill: (_, y) => if y == 0 { luma(238) },
  inset: 4pt,
  align: (center, left, left, center, right, right, center, right, right),
  table.header(
    [*№*], [*Артикул*], [*Наименование товара (работ, услуг)*], [*Ед.*], [*Кол-во*], [*Цена*], [*НДС*], [*Сумма НДС*], [*Всего с НДС*],
  ),
  ..doc.positions.map(p => (
    [#p.idx],
    [#p.sku],
    [#p.name#if p.tracking_codes != "" [ \ #emph[КИЗ: #p.tracking_codes]]],
    [#p.uom (#p.uom_code)],
    [#p.qty],
    [#p.price_fmt],
    [#p.vat_label],
    [#p.vat_fmt],
    [#p.sum_fmt],
  )).flatten(),
  table.cell(colspan: 7, align: right)[*Итого к оплате:*],
  [*#doc.total_vat_fmt*],
  [*#doc.total_fmt*],
)

#v(8pt)
*Всего наименований:* #doc.items_count, на сумму *#doc.total_fmt* (в т.ч. НДС *#doc.total_vat_fmt*). \
*Сумма прописью:* #doc.total_words.

#v(16pt)
#grid(
  columns: (1fr, 1fr),
  column-gutter: 24pt,
  [
    Руководитель организации: \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_ \
    Главный бухгалтер: \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_ \
    Товар передал: \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_
  ],
  [
    Товар получил: \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_ \
    Доверенность № \_\_\_\_\_\_\_\_\_\_ от \_\_\_\_\_\_\_\_\_\_ \
    М.П.
  ],
)
