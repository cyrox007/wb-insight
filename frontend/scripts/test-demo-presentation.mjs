import test from 'node:test'
import assert from 'node:assert/strict'
import { ref } from 'vue'
import { useDemoPresentation } from '../src/composables/useDemoPresentation.js'
import { formatMoney, formatPriceRange } from '../src/utils/safeNumber.js'

function harness() {
  const demoOverview = ref(null)
  const sectionData = ref({})
  const demoView = ref('overview')
  return { demoOverview, sectionData, demoView, ...useDemoPresentation({ demoOverview, sectionData, demoView }) }
}

test('Обзор: порядок показателей, нулевые и неизвестные значения, обновление данных', () => {
  const a = harness()
  assert.deepEqual(a.demoMetrics.value.map(item => item.value), [undefined, undefined, undefined, undefined])
  a.demoOverview.value = { stats: { revenue: { value: 1200 }, profit: { value: 0 }, marginality: { value: null }, ordered_units: { value: 5 } } }
  assert.deepEqual(a.demoMetrics.value, [
    { label: 'Выручка', value: 1200, unit: ' ₽' },
    { label: 'Прибыль после налога', value: 0, unit: ' ₽' },
    { label: 'Маржинальность', value: null, unit: '%' },
    { label: 'Заказано, шт.', value: 5 },
  ])
  a.demoOverview.value.stats.revenue.value = 1400
  assert.equal(a.demoMetrics.value[0].value, 1400)
})

test('Юнит-экономика: отсутствие данных, нулевой налог и неполная прибыль', () => {
  const a = harness()
  a.demoView.value = 'economy'
  assert.deepEqual(a.demoMetrics.value, [])
  const summary = { tax: 0, profit: null, cost_price: 50, profit_per_unit: null, profit_complete: false }
  a.sectionData.value.economy = { summary, table: [] }
  assert.deepEqual(a.economySummary.value, summary)
  assert.deepEqual(a.demoMetrics.value, [
    { label: 'Налог', value: 0, unit: ' ₽' },
    { label: 'Прибыль после налога', value: null, unit: ' ₽' },
    { label: 'Себестоимость', value: 50, unit: ' ₽' },
    { label: 'Прибыль на единицу', value: null, unit: ' ₽' },
  ])
  delete a.sectionData.value.economy
  assert.deepEqual(a.demoMetrics.value, [])
})

test('Цены: данные и история без дополнительных KPI, существующее форматирование', () => {
  const a = harness()
  a.demoView.value = 'prices'
  const prices = { products: [{ nm_id: 1 }], recent_changes: [{ changed_at: '2026-11-21' }] }
  a.sectionData.value.prices = prices
  assert.deepEqual(a.demoPrices.value, prices)
  assert.deepEqual(a.demoMetrics.value, [])
  assert.equal(formatPriceRange({ min: 0, max: 0 }, 'RUB'), '0 ₽')
  assert.equal(formatPriceRange({ min: null, max: 5 }, 'RUB'), '—')
  assert.equal(formatMoney(null, 'RUB'), '—')
  assert.equal(formatMoney(0, 'RUB'), '0 ₽')
})

test('Остатки: пустой список и два показателя при наличии товара', () => {
  const a = harness()
  a.demoView.value = 'stocks'
  a.sectionData.value.stocks = { items: [], summary: { stock_units: 0, recommended_supply_units: null } }
  assert.deepEqual(a.demoMetrics.value, [])
  a.sectionData.value.stocks.items.push({ nm_id: 1 })
  assert.deepEqual(a.demoMetrics.value, [
    { label: 'На складах WB', value: 0, unit: ' шт.' },
    { label: 'Рекомендовано поставить', value: null, unit: ' шт.' },
  ])
})

test('Финансы: шесть показателей, неизвестные банковские суммы и статусы сверки', () => {
  const a = harness()
  a.demoView.value = 'finance'
  assert.deepEqual(a.demoMetrics.value, [])
  a.sectionData.value.finance = { summary: { for_pay: 100, bank_payment: null, balance_current: 0, for_withdraw: null, partial_reports: 2, mismatch_reports: 0 } }
  assert.deepEqual(a.demoMetrics.value, [
    { label: 'Расчётная выплата', value: 100, unit: ' ₽' },
    { label: 'Банковское перечисление', value: null, unit: ' ₽' },
    { label: 'Текущий баланс', value: 0, unit: ' ₽' },
    { label: 'Доступно к выводу', value: null, unit: ' ₽' },
    { label: 'Частично сверено отчётов', value: 2 },
    { label: 'Отчётов с расхождениями', value: 0 },
  ])
  assert.deepEqual(['matched', 'mismatch', 'not_synced', 'partial', null].map(a.reportStatus),
    ['Сверено', 'Расхождение', 'Нет детализации', 'Сверено частично', 'Статус неизвестен'])
})

test('Реклама: расходы и заказы без подстановки неизвестной атрибуции', () => {
  const a = harness()
  a.demoView.value = 'ads'
  a.sectionData.value.ads = { conversions: { expenses: 0 }, funnel: { total_orders: 7, total_orders_amount: 400, ad_orders: null } }
  assert.deepEqual(a.demoMetrics.value, [
    { label: 'Расходы на рекламу', value: 0, unit: ' ₽' },
    { label: 'Все заказы кабинета', value: 7 },
    { label: 'Сумма всех заказов', value: 400, unit: ' ₽' },
    { label: 'Заказы из рекламы', value: null },
  ])
  assert.deepEqual(a.adSpendMetrics, [{ key: 'amount', name: 'Расходы, ₽', color: '#e26478', visible: true, type: 'rub' }])
})

test('Форматирование: ноль, прочерк, дроби, московская дата и изоляция экземпляров', () => {
  const a = harness()
  const b = harness()
  assert.equal(a.formatMetric(0, ' ₽'), '0,00 ₽')
  assert.equal(a.formatMetric(0, '%'), '0%')
  assert.equal(a.formatMetric(1.25, '%'), '1,25%')
  for (const value of [null, undefined, '', NaN, Infinity, 'не число']) assert.equal(a.formatMetric(value, ' ₽'), '—')
  assert.equal(a.demoDate('2026-11-20T22:30:00Z'), '21.11.2026')
  for (const value of [null, '', 'не дата']) assert.equal(a.demoDate(value), '—')
  a.sectionData.value.ads = { conversions: {}, funnel: {} }
  a.demoView.value = 'ads'
  assert.equal(b.demoAds.value, undefined)
  assert.equal(b.demoMetrics.value.length, 4)
  a.sectionData.value = {}
  assert.deepEqual(a.demoMetrics.value, [])
})
