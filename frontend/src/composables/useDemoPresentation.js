import { computed } from 'vue'
import { formatFiniteNumber } from '../utils/safeNumber.js'

export function useDemoPresentation({ demoOverview, sectionData, demoView }) {
  const demoEconomy = computed(() => sectionData.value.economy)
  const demoPrices = computed(() => sectionData.value.prices)
  const demoStocks = computed(() => sectionData.value.stocks)
  const demoFinance = computed(() => sectionData.value.finance)
  const demoAds = computed(() => sectionData.value.ads)
  const adSpendMetrics = [{ key: 'amount', name: 'Расходы, ₽', color: '#e26478', visible: true, type: 'rub' }]
  const reportStatus = (status) => ({
    matched: 'Сверено',
    mismatch: 'Расхождение',
    not_synced: 'Нет детализации',
    partial: 'Сверено частично',
  }[status] || 'Статус неизвестен')
  const economySummary = computed(() => demoEconomy.value?.summary)
  const formatDemoDate = new Intl.DateTimeFormat('ru-RU', {
    timeZone: 'Europe/Moscow', day: '2-digit', month: '2-digit', year: 'numeric',
  })
  function demoDate(value) {
    const date = new Date(value)
    return value && Number.isFinite(date.getTime()) ? formatDemoDate.format(date) : '—'
  }
  const overviewStats = computed(() => {
    const d = demoOverview.value?.stats
    return [
      { label: 'Выручка', value: d?.revenue?.value, unit: ' ₽' },
      { label: 'Прибыль после налога', value: d?.profit?.value, unit: ' ₽' },
      { label: 'Маржинальность', value: d?.marginality?.value, unit: '%' },
      { label: 'Заказано, шт.', value: d?.ordered_units?.value },
    ]
  })
  const economyStats = computed(() => {
    const d = economySummary.value
    return [
      { label: 'Налог', value: d?.tax, unit: ' ₽' },
      { label: 'Прибыль после налога', value: d?.profit, unit: ' ₽' },
      { label: 'Себестоимость', value: d?.cost_price, unit: ' ₽' },
      { label: 'Прибыль на единицу', value: d?.profit_per_unit, unit: ' ₽' },
    ]
  })
  const demoMetrics = computed(() => {
    if (demoView.value === 'overview') return overviewStats.value
    if (demoView.value === 'economy' && economySummary.value) return economyStats.value
    if (demoView.value === 'stocks' && demoStocks.value?.items.length) {
      const stats = demoStocks.value.summary
      return [
        { label: 'На складах WB', value: stats.stock_units, unit: ' шт.' },
        { label: 'Рекомендовано поставить', value: stats.recommended_supply_units, unit: ' шт.' },
      ]
    }
    if (demoView.value === 'finance' && demoFinance.value) {
      const stats = demoFinance.value.summary
      return [
        { label: 'Расчётная выплата', value: stats.for_pay, unit: ' ₽' },
        { label: 'Банковское перечисление', value: stats.bank_payment, unit: ' ₽' },
        { label: 'Текущий баланс', value: stats.balance_current, unit: ' ₽' },
        { label: 'Доступно к выводу', value: stats.for_withdraw, unit: ' ₽' },
        { label: 'Частично сверено отчётов', value: stats.partial_reports },
        { label: 'Отчётов с расхождениями', value: stats.mismatch_reports },
      ]
    }
    if (demoView.value === 'ads' && demoAds.value) {
      const { conversions, funnel } = demoAds.value
      return [
        { label: 'Расходы на рекламу', value: conversions.expenses, unit: ' ₽' },
        { label: 'Все заказы кабинета', value: funnel.total_orders },
        { label: 'Сумма всех заказов', value: funnel.total_orders_amount, unit: ' ₽' },
        { label: 'Заказы из рекламы', value: funnel.ad_orders },
      ]
    }
    return []
  })
  const formatMetric = (value, unit = '') => {
    const formatted = formatFiniteNumber(value, { minimumFractionDigits: unit === ' ₽' ? 2 : 0, fallback: '' })
    return formatted ? formatted + unit : '—'
  }

  return {
    demoEconomy,
    demoPrices,
    demoStocks,
    demoFinance,
    demoAds,
    adSpendMetrics,
    reportStatus,
    economySummary,
    demoDate,
    demoMetrics,
    formatMetric,
  }
}
