import test from 'node:test'
import assert from 'node:assert/strict'
import { ref } from 'vue'
import { useDashboardPresentation } from '../src/composables/useDashboardPresentation.js'

function harness(initial = {}) {
  const stats = ref(initial)
  return { stats, ...useDashboardPresentation({ stats }) }
}

test('Шесть KPI: порядок, подписи, исходные значения и динамика', () => {
  const a = harness({
    ordered_amount: { value: 100, change_percent: 5 }, ordered_units: { value: 2 },
    revenue: { value: 80, change_percent: -2 }, sold_units: { value: 1 },
    profit: { value: -10, change_percent: 0, complete: true },
    to_pay: { value: 50, change_percent: null },
    buyout_rate: { value: 50, change_percent: 1.25 },
    avg_price: { value: 50 },
  })
  assert.deepEqual(a.primaryKpis.value, [
    { key: 'ordered_amount', label: 'Заказано', value: 100, change: 5, format: 'money', caption: '2 ед. заказано' },
    { key: 'revenue', label: 'Выручка', value: 80, change: -2, format: 'money', caption: '1 ед. продано' },
    { key: 'profit', label: 'Прибыль', value: -10, change: 0, format: 'money', caption: 'После себестоимости и учтённых расходов' },
    { key: 'to_pay', label: 'К выплате', value: 50, change: null, format: 'money', caption: 'По финансовому отчёту WB' },
    { key: 'buyout_rate', label: 'Выкуп', value: 50, change: 1.25, format: 'percent', caption: 'Продажи относительно заказов' },
    { key: 'avg_price', label: 'Средняя цена заказа', value: 50, change: null, format: 'money', caption: 'Средняя сумма на заказанную единицу' },
  ])
})

test('Нет данных: прочерки, отсутствующая динамика и нулевые значения', () => {
  const a = harness()
  assert.equal(a.primaryKpis.value.length, 6)
  assert.deepEqual(a.primaryKpis.value.map(item => item.change), Array(6).fill(null))
  assert.equal(a.primaryKpis.value[0].caption, '— ед. заказано')
  assert.equal(a.primaryKpis.value[1].caption, '— ед. продано')
  for (const item of a.primaryKpis.value) assert.equal(a.formatMetric(item.value, item.format), '—')
  a.stats.value = { ordered_amount: { value: 0, change_percent: 0 }, ordered_units: { value: 0 }, revenue: { value: null } }
  assert.equal(a.primaryKpis.value[0].caption, '0 ед. заказано')
  assert.equal(a.primaryKpis.value[0].change, 0)
  assert.equal(a.formatMetric(a.primaryKpis.value[0].value, 'money'), '0 ₽')
  assert.equal(a.formatMetric(a.primaryKpis.value[1].value, 'money'), '—')
})

test('Неполная прибыль: предупреждение и обновление без подмены значения', () => {
  const a = harness({ profit: { value: 0, complete: false } })
  assert.equal(a.primaryKpis.value[2].caption, 'Оценка: себестоимость заполнена не для всех операций')
  assert.equal(a.primaryKpis.value[2].value, 0)
  a.stats.value.profit.complete = true
  assert.equal(a.primaryKpis.value[2].caption, 'После себестоимости и учтённых расходов')
  a.stats.value.profit = { value: null, complete: false }
  assert.equal(a.primaryKpis.value[2].value, null)
})

test('Форматы денег, процентов и чисел без изменения округления', () => {
  const a = harness()
  assert.equal(a.formatMetric(12.345, 'money'), '12,35 ₽')
  assert.equal(a.formatMetric(-12.345, 'percent').replace('−', '-'), '-12,3%')
  assert.equal(a.formatMetric('1.25'), '1,25')
  assert.equal(a.formatMetric(0, 'percent'), '0%')
  assert.equal(a.formatMetric(null, 'money'), '—')
  assert.equal(a.formatMetric(undefined, 'percent'), '—')
  assert.equal(a.formatMetric(NaN), '—')
  assert.equal(a.formatMetric('не число'), '—')
})

test('Динамика: знак, округление, цвет и нечисловое значение', () => {
  const a = harness()
  assert.equal(a.formatChange(2.25), '+2,3%')
  assert.equal(a.formatChange(-2.25).replace('−', '-'), '-2,3%')
  assert.equal(a.formatChange(0), '0%')
  assert.equal(a.formatChange(undefined), '—')
  assert.equal(a.formatChange(Infinity), '—')
  assert.equal(a.changeClass(2), 'change-badge--positive')
  assert.equal(a.changeClass(-2), 'change-badge--negative')
  assert.equal(a.changeClass(0), 'change-badge--neutral')
  assert.equal(a.changeClass('не число'), 'change-badge--neutral')
})

test('Экземпляры независимы, новые данные не меняют другой экран', () => {
  const a = harness()
  const b = harness({ revenue: { value: 10 } })
  a.stats.value = { revenue: { value: 20 } }
  assert.equal(a.primaryKpis.value[1].value, 20)
  assert.equal(b.primaryKpis.value[1].value, 10)
  a.stats.value = {}
  assert.equal(a.primaryKpis.value[1].value, undefined)
  assert.equal(b.primaryKpis.value[1].value, 10)
})
