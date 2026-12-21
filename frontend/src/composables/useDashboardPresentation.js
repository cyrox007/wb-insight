import { computed } from 'vue'
import { formatFiniteNumber } from '../utils/safeNumber.js'

export function useDashboardPresentation({ stats }) {
  const primaryKpis = computed(() => [
    {
      key: 'ordered_amount',
      label: 'Заказано',
      value: stats.value.ordered_amount?.value,
      change: stats.value.ordered_amount?.change_percent ?? null,
      format: 'money',
      caption: `${formatMetric(stats.value.ordered_units?.value, 'number')} ед. заказано`,
    },
    {
      key: 'revenue',
      label: 'Выручка',
      value: stats.value.revenue?.value,
      change: stats.value.revenue?.change_percent ?? null,
      format: 'money',
      caption: `${formatMetric(stats.value.sold_units?.value, 'number')} ед. продано`,
    },
    {
      key: 'profit',
      label: 'Прибыль',
      value: stats.value.profit?.value,
      change: stats.value.profit?.change_percent ?? null,
      format: 'money',
      caption: stats.value.profit?.complete === false
        ? 'Оценка: себестоимость заполнена не для всех операций'
        : 'После себестоимости и учтённых расходов',
    },
    {
      key: 'to_pay',
      label: 'К выплате',
      value: stats.value.to_pay?.value,
      change: stats.value.to_pay?.change_percent ?? null,
      format: 'money',
      caption: 'По финансовому отчёту WB',
    },
    {
      key: 'buyout_rate',
      label: 'Выкуп',
      value: stats.value.buyout_rate?.value,
      change: stats.value.buyout_rate?.change_percent ?? null,
      format: 'percent',
      caption: 'Продажи относительно заказов',
    },
    {
      key: 'avg_price',
      label: 'Средняя цена заказа',
      value: stats.value.avg_price?.value,
      change: stats.value.avg_price?.change_percent ?? null,
      format: 'money',
      caption: 'Средняя сумма на заказанную единицу',
    },
  ])

  function formatNumber(value, maximumFractionDigits = 2) {
    return formatFiniteNumber(value, { maximumFractionDigits })
  }

  function formatMetric(value, format = 'number') {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
    if (format === 'money') return `${formatNumber(value)} ₽`
    if (format === 'percent') return `${formatNumber(value, 1)}%`
    return formatNumber(value)
  }

  function formatChange(change) {
    const value = Number(change)
    if (!Number.isFinite(value)) return '—'
    const prefix = value > 0 ? '+' : ''
    return `${prefix}${formatNumber(value, 1)}%`
  }

  function changeClass(change) {
    const value = Number(change)
    if (value > 0) return 'change-badge--positive'
    if (value < 0) return 'change-badge--negative'
    return 'change-badge--neutral'
  }

  return { primaryKpis, formatMetric, formatChange, changeClass }
}
