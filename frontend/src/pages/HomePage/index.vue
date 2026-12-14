<script setup>
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import { useDemoStore } from '@/stores/demo'
import BaseCarts from '@/components/Diagrams/BaseCarts.vue'
import { formatFiniteNumber, formatMoney, formatPriceRange } from '@/utils/safeNumber'

const demo = useDemoStore()
const demoBusy = ref(false)
const demoError = ref('')
const demoOverview = ref(null)
const sectionData = ref({})
const sectionBusy = ref({})
const sectionError = ref({})
const demoView = ref('overview')
const demoHeading = ref(null)
const demoPanel = ref(null)
const demoLauncher = ref(null)
const selectedFrom = ref('')
const selectedTo = ref('')
const appliedRange = ref(null)
const periodBusy = ref(false)
const periodError = ref('')
let expiryTimer
let mounted = true

const demoViews = {
  overview: 'Обзор', economy: 'Юнит-экономика', prices: 'Цены', stocks: 'Остатки',
  finance: 'Финансы', ads: 'Реклама',
}
const matchesRange = (period, range) => Boolean(range && period?.start_date === range.start_date &&
  period?.end_date === range.end_date)
const sectionContracts = {
  economy: { requiredArrays: ['table'], usePeriod: true, error: 'Не удалось загрузить юнит-экономику.' },
  prices: { requiredArrays: ['products', 'recent_changes'], error: 'Не удалось загрузить цены.' },
  stocks: {
    requiredArrays: ['items'],
    validate: (data, meta) => data.period?.end_date === meta.date_to && Boolean(data.period.start_date),
    error: 'Не удалось загрузить остатки.',
  },
  finance: {
    requiredArrays: ['reports', 'balances'], usePeriod: true,
    validate: (data, meta, range) => data.period_basis === 'overlapping_reports' && matchesRange(data, range),
    error: 'Не удалось загрузить финансы.',
  },
  ads: {
    requiredArrays: ['articles_table', 'dynamics_chart'], requiredObjects: ['funnel', 'conversions'], usePeriod: true,
    validate: (data, meta, range) => data.spend_only === true && matchesRange(data.period, range),
    error: 'Не удалось загрузить рекламу.',
  },
}
const fixturePeriod = computed(() => demo.metadata)
// Код 401 очищает хранилище раньше, чем обработчик закрывает панель.
const visibleFixturePeriod = computed(() => fixturePeriod.value || demoOverview.value?.meta)
const viewUsesSelectedPeriod = computed(() => demoView.value === 'overview' || Boolean(sectionContracts[demoView.value]?.usePeriod))
const displayedRange = computed(() => viewUsesSelectedPeriod.value ? appliedRange.value : null)
const dateInputPattern = /^\d{4}-\d{2}-\d{2}$/
const datesAreValid = computed(() => {
  const available = fixturePeriod.value
  return Boolean(available && dateInputPattern.test(selectedFrom.value) && dateInputPattern.test(selectedTo.value) &&
    available.date_from <= selectedFrom.value && selectedFrom.value <= selectedTo.value &&
    selectedTo.value <= available.date_to)
})
const rangeChanged = computed(() =>
  selectedFrom.value !== appliedRange.value?.start_date || selectedTo.value !== appliedRange.value?.end_date
)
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

function matchesDemoPeriod(meta, expected) {
  return meta?.demo === true && meta.read_only === true &&
    Boolean(expected?.date_from && expected?.date_to) &&
    meta.date_from === expected.date_from && meta.date_to === expected.date_to &&
    meta.fixture_version === expected.fixture_version
}

function clearDemo() {
  clearTimeout(expiryTimer)
  demo.end()
  demoOverview.value = null
  sectionData.value = {}
  sectionError.value = {}
  sectionBusy.value = {}
  demoView.value = 'overview'
  selectedFrom.value = selectedTo.value = ''
  appliedRange.value = null
  periodBusy.value = false
  periodError.value = ''
}

async function closeDemo(message = '', restoreFocus = false) {
  const active = document.activeElement
  const wasInDemo = demoPanel.value?.contains(active)
  clearDemo()
  demoError.value = message
  if (restoreFocus || wasInDemo) {
    await nextTick()
    if (mounted && !demoOverview.value && document.activeElement === document.body) {
      demoLauncher.value?.focus()
    }
  }
}

async function openDemo() {
  if (demoBusy.value || demoOverview.value) return
  clearDemo()
  demoBusy.value = true
  demoError.value = ''
  try {
    const meta = await demo.start()
    if (!meta || !mounted) return
    expiryTimer = setTimeout(() => {
      closeDemo('Демонстрационная сессия истекла. Откройте демо ещё раз.')
    }, Math.max(0, demo.expiresAt - Date.now()))
    const response = await demo.read('overview')
    if (!mounted || !response) return
    if (!matchesDemoPeriod(response.meta, meta) || !response.stats) {
      throw new Error('Данные обзора не готовы.')
    }
    selectedFrom.value = meta.date_from
    selectedTo.value = meta.date_to
    appliedRange.value = { start_date: meta.date_from, end_date: meta.date_to }
    // Переходим к обзору только если пользователь остался на кнопке запуска.
    const shouldFocusOverview = document.activeElement === demoLauncher.value
    demoOverview.value = response
    await nextTick()
    if (shouldFocusOverview && mounted && document.activeElement === document.body) {
      demoHeading.value?.focus()
    }
  } catch (error) {
    if (!mounted || demoError.value) return
    clearDemo()
    demoError.value = error?.message || 'Демонстрация пока недоступна.'
  } finally {
    demoBusy.value = false
  }
}

async function applyDemoPeriod() {
  const expected = fixturePeriod.value
  if (!expected || periodBusy.value || !datesAreValid.value || !rangeChanged.value) return
  const requested = { start_date: selectedFrom.value, end_date: selectedTo.value }
  periodBusy.value = true
  periodError.value = ''
  try {
    const response = await demo.read('overview', requested)
    if (!mounted || fixturePeriod.value !== expected || !response) return
    if (!matchesDemoPeriod(response.meta, expected) || !response.stats) {
      throw new Error('Данные обзора не готовы.')
    }
    demoOverview.value = response
    appliedRange.value = requested
    for (const [view, contract] of Object.entries(sectionContracts)) {
      if (!contract.usePeriod) continue
      delete sectionData.value[view]
      delete sectionError.value[view]
      delete sectionBusy.value[view]
    }
    if (sectionContracts[demoView.value]?.usePeriod) selectDemoView(demoView.value)
  } catch {
    if (!mounted) return
    if (!demo.accessToken) {
      closeDemo('Демонстрационная сессия завершилась. Откройте демо ещё раз.')
    } else if (fixturePeriod.value === expected) {
      periodError.value = 'Не удалось обновить период. Показаны данные за предыдущий выбранный период.'
    }
  } finally {
    if (fixturePeriod.value === expected) periodBusy.value = false
  }
}

async function selectDemoView(view) {
  demoView.value = view
  const expected = fixturePeriod.value
  const contract = sectionContracts[view]
  const range = contract?.usePeriod ? appliedRange.value : null
  const current = () => fixturePeriod.value === expected && (!contract.usePeriod || appliedRange.value === range)
  if (!contract || !expected || sectionData.value[view] || sectionBusy.value[view]) return
  sectionBusy.value[view] = true
  sectionError.value[view] = ''
  try {
    const response = await demo.read(view, range || {})
    if (!mounted || !current() || !response) return
    if (!matchesDemoPeriod(response.meta, expected) || !response.data ||
        !(contract.requiredObjects || ['summary']).every((key) => response.data[key] &&
          typeof response.data[key] === 'object' && !Array.isArray(response.data[key])) ||
        !contract.requiredArrays.every((key) => Array.isArray(response.data[key])) ||
        (contract.validate && !contract.validate(response.data, expected, range))) {
      throw new Error(contract.error)
    }
    sectionData.value[view] = response.data
  } catch {
    if (!mounted) return
    if (!demo.accessToken) {
      closeDemo('Демонстрационная сессия завершилась. Откройте демо ещё раз.')
    } else if (current()) {
      sectionError.value[view] = contract.error
    }
  } finally {
    if (current()) sectionBusy.value[view] = false
  }
}

function retryDemoView(event) {
  // Кнопка повтора исчезает при начале запроса. Оставляем фокус внутри раздела.
  if (document.activeElement === event.currentTarget) {
    demoPanel.value?.querySelector('.demo-nav button[aria-pressed="true"]')?.focus()
  }
  return selectDemoView(demoView.value)
}

onBeforeUnmount(() => {
  mounted = false
  clearDemo()
})

const openRegister = () => window.dispatchEvent(new CustomEvent('wb:open-register'))
const openLogin = () => window.dispatchEvent(new CustomEvent('wb:open-login'))

const problems = [
  { icon: '₽', title: 'Теряется прибыль', text: 'Выручка растёт, а денег больше не становится — комиссии и расходы съедают результат.' },
  { icon: '↗', title: 'Непонятная экономика', text: 'Сложно быстро понять, какие товары действительно зарабатывают, а какие создают оборот без прибыли.' },
  { icon: '◎', title: 'Реклама работает вслепую', text: 'Бюджет расходуется, но не всегда понятно, какие кампании и товары возвращают вложения.' },
  { icon: '□', title: 'Заканчиваются остатки', text: 'Нет единого взгляда на скорость продаж, остатки и риск упустить выручку из-за out-of-stock.' },
  { icon: '%', title: 'Комиссии и удержания', text: 'Финансовые отчёты WB приходится собирать вручную, чтобы объяснить разницу между продажами и выплатой.' },
  { icon: '≡', title: 'Слишком много таблиц', text: 'Данные разбросаны между кабинетами, Excel и отчётами. На сбор уходит время, которое можно тратить на рост.' },
]

const features = [
  { icon: '◫', title: 'Аналитика в одном месте', text: 'Продажи, возвраты, товары, остатки, реклама и финансы в едином рабочем контуре.' },
  { icon: '₽', title: 'Прибыль и маржинальность', text: 'Смотрите экономику по товарам с учётом себестоимости, комиссий, логистики и расходов.' },
  { icon: '◔', title: 'Финансовый контроль', text: 'Сводите начисления, удержания и выплаты WB в понятную картину движения денег.' },
  { icon: '⌁', title: 'Остатки и stockout', text: 'Находите товары с риском дефицита и планируйте пополнение до того, как продажи остановятся.' },
  { icon: '↗', title: 'Реклама и воронка', text: 'Сопоставляйте рекламные расходы с продажами и оценивайте эффективность кампаний.' },
  { icon: '⚡', title: 'Автоматическая синхронизация', text: 'Система сама собирает доступные данные WB и обновляет рабочие показатели.' },
  { icon: '🔔', title: 'Контроль важных событий', text: 'Следите за критичными изменениями и отклонениями, не открывая десятки отчётов.' },
  { icon: '◎', title: 'Несколько кабинетов', text: 'Работайте с несколькими WB-аккаунтами и переключайтесь между ними без смешивания данных.' },
]

const roadmap = [
  { title: 'AI-рекомендации', text: 'Подсказки по точкам роста, проблемам и приоритетным действиям на основе ваших показателей.' },
  { title: 'Прогноз спроса', text: 'Более глубокое планирование поставок и прогнозирование потребности в остатках.' },
  { title: 'Анализ конкурентов', text: 'Сравнение рыночной динамики, цен и видимых изменений в конкурентном окружении.' },
  { title: 'Рекомендации по ценам', text: 'Сценарии изменения цены с фокусом на маржу, спрос и целевую прибыль.' },
  { title: 'Умные уведомления', text: 'Больше сценариев оповещений и удобная доставка важных событий в привычные каналы.' },
  { title: 'Другие маркетплейсы', text: 'Расширение единой модели аналитики за пределы Wildberries.' },
]

const faqs = [
  ['Нужно ли загружать Excel вручную?', 'Нет. Основной сценарий — подключить кабинет Wildberries и синхронизировать данные через API.'],
  ['Можно ли подключить несколько кабинетов?', 'Да. Архитектура системы поддерживает раздельную работу с несколькими marketplace-аккаунтами.'],
  ['Мои токены Wildberries будут видны в интерфейсе?', 'Нет. Чувствительные credentials обрабатываются на сервере и не должны отображаться обратно в открытом виде.'],
  ['Что будет после регистрации?', 'Вы создаёте аккаунт, подключаете Wildberries и переходите к синхронизации данных и рабочим дашбордам.'],
]
</script>

<template>
  <div class="landing">
    <section class="hero">
      <div class="landing-shell hero__grid">
        <div class="hero__copy">
          <div class="eyebrow"><span class="eyebrow__dot"></span> Аналитика продавца Wildberries без хаоса в таблицах</div>
          <h1>Управляйте <span>прибылью</span> на Wildberries, а не просто смотрите на выручку</h1>
          <p class="hero__lead">
            WB Insight собирает ключевые показатели продавца в одном месте, помогает увидеть реальную экономику,
            находить точки роста и принимать решения на основе данных.
          </p>
          <div class="hero__actions">
            <button type="button" class="cta cta--primary" @click="openRegister">
              Попробовать бесплатно <span>→</span>
            </button>
            <a class="cta cta--secondary" href="#product">Посмотреть демо</a>
          </div>
          <div class="hero__meta">
            <span>✓ Быстрый старт</span>
            <span>✓ Без ручной загрузки отчётов</span>
            <span>✓ Подключение через API WB</span>
          </div>
        </div>

        <section class="product-preview" id="product" tabindex="-1" aria-label="Демонстрационный интерфейс WB Insight">
          <div class="product-preview__top">
            <div class="preview-brand"><span class="preview-brand__mark">WB</span> Insight</div>
            <span class="demo-badge">Демонстрационные данные</span>
          </div>
          <div ref="demoPanel" class="preview-main">
            <template v-if="!demoOverview">
              <h2>Посмотрите на прибыль и расходы</h2>
              <p>Откройте обзор, юнит-экономику, цены и остатки на примере магазина. Регистрация и подключение кабинета WB не нужны.</p>
              <button ref="demoLauncher" type="button" class="cta cta--secondary" :aria-disabled="demoBusy" @click="openDemo">
                {{ demoBusy ? 'Открываем…' : 'Открыть демо' }}
              </button>
              <p v-if="demoBusy" role="status">Загружаем обзор…</p>
              <p v-if="demoError" role="alert">{{ demoError }}</p>
            </template>
            <template v-else>
              <p class="demo-period" role="status">
                Только чтение.
                <template v-if="displayedRange">
                  Период: {{ displayedRange.start_date }} — {{ displayedRange.end_date }}.
                </template>
                <template v-else>
                  Фиксированные данные демо: {{ visibleFixturePeriod.date_from }} — {{ visibleFixturePeriod.date_to }}.
                </template>
              </p>
              <h2 ref="demoHeading" tabindex="-1">{{ demoViews[demoView] }}</h2>
              <nav class="demo-nav" aria-label="Разделы демонстрации">
                <button v-for="(label, view) in demoViews" :key="view" type="button"
                  :aria-pressed="demoView === view" @click="selectDemoView(view)">{{ label }}</button>
              </nav>
              <button type="button" class="demo-exit cta cta--secondary" @click="closeDemo('', true)">
                Выйти из демо
              </button>
              <form v-if="viewUsesSelectedPeriod" class="demo-period-filter" aria-label="Период демо"
                @submit.prevent="applyDemoPeriod">
                <label>Начало периода
                  <input v-model="selectedFrom" type="date" required :readonly="periodBusy"
                    :min="visibleFixturePeriod.date_from" :max="selectedTo || visibleFixturePeriod.date_to" />
                </label>
                <label>Конец периода
                  <input v-model="selectedTo" type="date" required :readonly="periodBusy"
                    :min="selectedFrom || visibleFixturePeriod.date_from" :max="visibleFixturePeriod.date_to" />
                </label>
                <button type="submit" class="cta cta--secondary" :aria-disabled="periodBusy || !datesAreValid || !rangeChanged">
                  {{ periodBusy ? 'Обновляем…' : 'Применить период' }}
                </button>
              </form>
              <p v-if="viewUsesSelectedPeriod && periodError" role="alert">{{ periodError }}</p>
              <dl v-if="demoMetrics.length" class="demo-metrics">
                <div v-for="metric in demoMetrics" :key="metric.label">
                  <dt>{{ metric.label }}</dt>
                  <dd>{{ formatMetric(metric.value, metric.unit) }}</dd>
                </div>
              </dl>
              <p v-if="demoView === 'overview' && demoOverview.stats.profit?.complete === false">
                {{ demoOverview.stats.profit.warning || 'Не все расходы учтены.' }}
              </p>
              <p v-if="sectionBusy[demoView]" role="status">Загружаем раздел…</p>
              <div v-else-if="sectionError[demoView]">
                <p role="alert">{{ sectionError[demoView] }}</p>
                <button type="button" class="cta cta--secondary" @click="retryDemoView">Повторить</button>
              </div>
              <template v-else-if="demoView === 'economy' && demoEconomy">
                <p v-if="economySummary.profit_complete === false">{{ economySummary.profit_warning || 'Не все расходы учтены.' }}</p>
                <table v-if="demoEconomy.table.length" class="demo-products">
                  <caption>Прибыль по товарам</caption>
                  <thead><tr><th scope="col">Артикул WB</th><th scope="col">Прибыль</th></tr></thead>
                  <tbody>
                    <tr v-for="row in demoEconomy.table" :key="row.wb_article">
                      <th scope="row">{{ row.wb_article ?? 'Без артикула' }}</th>
                      <td>{{ formatMetric(row.profit, ' ₽') }}</td>
                    </tr>
                  </tbody>
                </table>
                <p v-else>За этот период данных по товарам нет.</p>
              </template>
              <template v-else-if="demoView === 'prices' && demoPrices">
                <p>Последние цены в демонстрационном периоде. У товара с несколькими размерами цены могут различаться.</p>
                <table v-if="demoPrices.products.length" class="demo-products">
                  <caption>Цены товаров</caption>
                  <thead><tr><th scope="col">Товар</th><th scope="col">Со скидкой</th></tr></thead>
                  <tbody>
                    <tr v-for="item in demoPrices.products" :key="item.nm_id">
                      <th scope="row">
                        {{ item.product_name || item.vendor_code || 'Без названия' }}
                        <small class="demo-caption">Артикул WB: {{ item.nm_id }}</small>
                      </th>
                      <td>
                        {{ formatPriceRange(item.discounted_price, item.currency) }}
                        <small class="demo-caption">Без скидки: {{ formatPriceRange(item.base_price, item.currency) }}</small>
                      </td>
                    </tr>
                  </tbody>
                </table>
                <p v-else>В демонстрационных данных пока нет цен.</p>
                <details v-if="demoPrices.recent_changes.length" class="demo-price-history">
                  <summary>Последние изменения цен ({{ demoPrices.recent_changes.length }})</summary>
                  <p>За демонстрационный период ({{ demoPrices.history_window_days }} дней).</p>
                  <ul>
                    <li v-for="change in demoPrices.recent_changes"
                      :key="[change.nm_id, change.size_id, change.changed_at].join(':')">
                      <strong>{{ change.product_name || change.vendor_code || change.nm_id }}</strong>
                      <small v-if="change.tech_size_name" class="demo-caption">Размер: {{ change.tech_size_name }}</small>
                      <span>
                        {{ formatMoney(change.previous_discounted_price, change.currency) }}
                        → {{ formatMoney(change.discounted_price, change.currency) }}
                      </span>
                      <time :datetime="change.changed_at" class="demo-caption">{{ demoDate(change.changed_at) }}</time>
                    </li>
                  </ul>
                </details>
                <p v-else>За демонстрационный период изменений цен нет.</p>
              </template>
              <template v-else-if="demoView === 'stocks' && demoStocks">
                <p>
                  Снимок на {{ demoDate(demoStocks.period.end_date) }}.
                  Рекомендации рассчитаны по заказам
                  с {{ demoDate(demoStocks.period.start_date) }} по {{ demoDate(demoStocks.period.end_date) }}.
                </p>
                <p v-if="demoStocks.summary.in_way_to_client == null && demoStocks.summary.in_way_from_client == null">
                  Данных о товарах в пути нет.
                </p>
                <table v-if="demoStocks.items.length" class="demo-products">
                  <caption>Остатки по товарам</caption>
                  <thead><tr><th scope="col">Товар</th><th scope="col">На складе</th><th scope="col">Поставить</th></tr></thead>
                  <tbody>
                    <tr v-for="item in demoStocks.items" :key="item.nm_id">
                      <th scope="row">
                        {{ item.product_name || 'Без названия' }}
                        <small class="demo-caption">Артикул WB: {{ item.nm_id }}</small>
                      </th>
                      <td>{{ formatMetric(item.stock_units) }}</td>
                      <td>{{ formatMetric(item.recommended_supply_units) }}</td>
                    </tr>
                  </tbody>
                </table>
                <p v-else>В демонстрационных данных пока нет остатков.</p>
              </template>
              <template v-else-if="demoView === 'finance' && demoFinance">
                <p>Показаны целые недельные отчёты, пересекающие выбранный период. Суммы не пересчитаны пропорционально дням.</p>
                <p>Расчётная выплата — не банковское перечисление. Неизвестные суммы и удержания обозначены прочерком.</p>
                <table v-if="demoFinance.reports.length" class="demo-products">
                  <caption>Финансовые отчёты</caption>
                  <thead><tr><th scope="col">Отчёт и сверка</th><th scope="col">Расчётные суммы</th></tr></thead>
                  <tbody>
                    <tr v-for="report in demoFinance.reports" :key="[report.token_id, report.report_id].join(':')">
                      <th scope="row">
                        {{ demoDate(report.date_from) }} — {{ demoDate(report.date_to) }}
                        <small class="demo-caption">{{ reportStatus(report.reconciliation_status) }}</small>
                      </th>
                      <td>
                        {{ formatMoney(report.for_pay, report.currency) }}
                        <small class="demo-caption">Продажи: {{ formatMoney(report.retail_amount, report.currency) }}</small>
                        <small class="demo-caption">Комиссия: {{ formatMoney(report.wb_commission, report.currency) }}</small>
                        <small class="demo-caption">Логистика: {{ formatMoney(report.delivery, report.currency) }}</small>
                        <small class="demo-caption">Хранение: {{ formatMoney(report.storage, report.currency) }}</small>
                        <small class="demo-caption">Банк: {{ formatMoney(report.bank_payment, report.currency) }}</small>
                      </td>
                    </tr>
                  </tbody>
                </table>
                <p v-else>Нет финансовых отчётов за выбранный период.</p>
              </template>
              <template v-else-if="demoView === 'ads' && demoAds">
                <p>Доступны расходы и общие заказы. Показов рекламы, кликов и атрибуции рекламных заказов в демоданных нет.</p>
                <template v-if="demoAds.dynamics_chart.length">
                  <h3>Динамика рекламных расходов</h3>
                  <BaseCarts :chart-data="demoAds.dynamics_chart" :metrics="adSpendMetrics" />
                </template>
                <p v-else>За выбранный период нет динамики расходов.</p>
                <table v-if="demoAds.articles_table.length" class="demo-products">
                  <caption>Расходы по товарам</caption>
                  <thead><tr><th scope="col">Товар</th><th scope="col">Расходы</th></tr></thead>
                  <tbody>
                    <tr v-for="item in demoAds.articles_table" :key="[item.nm_id, item.product_name].join(':')">
                      <th scope="row">
                        {{ item.product_name || 'Без названия' }}
                        <small class="demo-caption">Артикул WB: {{ item.nm_id }}</small>
                      </th>
                      <td>
                        {{ formatMetric(item.expenses, ' ₽') }}
                        <small class="demo-caption">Все заказы: {{ formatMetric(item.total_orders) }}</small>
                        <small class="demo-caption">ДРР от всех заказов: {{ formatMetric(item.drr_from_orders, '%') }}</small>
                      </td>
                    </tr>
                  </tbody>
                </table>
                <p v-else>Нет расходов по товарам за выбранный период.</p>
              </template>
            </template>
          </div>
        </section>
      </div>
    </section>

    <section class="section section--soft" id="problems">
      <div class="landing-shell">
        <div class="section-heading">
          <p class="section-kicker">Знакомая ситуация?</p>
          <h2>Почему прибыль продавца теряется между отчётами</h2>
          <p>Проблема обычно не в отсутствии данных. Проблема в том, что они разбросаны, запаздывают и не отвечают на вопрос: «Что делать дальше?»</p>
        </div>
        <div class="problem-grid">
          <article v-for="item in problems" :key="item.title" class="problem-card">
            <span class="problem-card__icon">{{ item.icon }}</span>
            <h3>{{ item.title }}</h3>
            <p>{{ item.text }}</p>
          </article>
        </div>
      </div>
    </section>

    <section class="section" id="features">
      <div class="landing-shell">
        <div class="section-heading section-heading--split">
          <div>
            <p class="section-kicker">Наше решение</p>
            <h2>Вся аналитика продавца в одной системе</h2>
          </div>
          <p>Не ещё один отчёт, а рабочее пространство, где продажи, экономика, остатки, реклама и деньги связаны между собой.</p>
        </div>
        <div class="feature-grid">
          <article v-for="item in features" :key="item.title" class="feature-card">
            <span>{{ item.icon }}</span>
            <div><h3>{{ item.title }}</h3><p>{{ item.text }}</p></div>
          </article>
        </div>
      </div>
    </section>

    <section class="section proof">
      <div class="landing-shell">
        <div class="proof__panel">
          <div>
            <p class="section-kicker">Главное — действие</p>
            <h2>Из цифр — в понятные решения</h2>
          </div>
          <div class="proof__items">
            <article><strong>01</strong><span>Поймите, где зарабатываете</span></article>
            <article><strong>02</strong><span>Найдите потери и отклонения</span></article>
            <article><strong>03</strong><span>Сфокусируйтесь на точках роста</span></article>
            <article><strong>04</strong><span>Проверяйте результат изменений</span></article>
          </div>
        </div>
      </div>
    </section>

    <section class="section steps" id="how">
      <div class="landing-shell">
        <div class="section-heading">
          <p class="section-kicker">Как это работает</p>
          <h2>Начните за три шага</h2>
        </div>
        <div class="steps__grid">
          <article><b>1</b><h3>Создайте аккаунт</h3><p>Пройдите регистрацию и войдите в личный кабинет WB Insight.</p></article>
          <article><b>2</b><h3>Подключите Wildberries</h3><p>Добавьте marketplace credential через защищённый серверный контур.</p></article>
          <article><b>3</b><h3>Получайте аналитику</h3><p>Синхронизируйте данные и работайте с дашбордами, финансами, остатками и рекламой.</p></article>
        </div>
        <div class="center-cta"><button class="cta cta--primary" type="button" @click="openRegister">Создать аккаунт →</button></div>
      </div>
    </section>

    <section class="section roadmap" id="roadmap">
      <div class="landing-shell">
        <div class="section-heading section-heading--split">
          <div>
            <p class="section-kicker">Дальше — больше</p>
            <h2>Что мы планируем развивать</h2>
          </div>
          <p>Эти возможности входят в направление развития продукта. Они показаны как roadmap и могут меняться по мере развития сервиса.</p>
        </div>
        <div class="roadmap-grid">
          <article v-for="item in roadmap" :key="item.title">
            <span>В планах</span>
            <h3>{{ item.title }}</h3>
            <p>{{ item.text }}</p>
          </article>
        </div>
      </div>
    </section>

    <section class="section faq" id="faq">
      <div class="landing-shell faq__grid">
        <div class="faq__intro">
          <p class="section-kicker">FAQ</p>
          <h2>Перед стартом</h2>
          <p>Короткие ответы на основные вопросы перед регистрацией.</p>
          <button type="button" class="text-link" @click="openLogin">Уже есть аккаунт? Войти →</button>
        </div>
        <div class="faq__items">
          <details v-for="item in faqs" :key="item[0]">
            <summary>{{ item[0] }} <span>+</span></summary>
            <p>{{ item[1] }}</p>
          </details>
        </div>
      </div>
    </section>

    <section class="final-cta">
      <div class="landing-shell final-cta__panel">
        <div>
          <p class="section-kicker">Готовы увидеть бизнес целиком?</p>
          <h2>Превратите данные Wildberries в управляемую систему</h2>
          <p>Начните с регистрации, подключите кабинет и переходите от ручного сбора цифр к регулярной аналитике.</p>
        </div>
        <button type="button" class="cta cta--white" @click="openRegister">Попробовать WB Insight →</button>
      </div>
    </section>

    <footer class="landing-footer">
      <div class="landing-shell landing-footer__inner">
        <div class="landing-footer__brand"><span>WB</span><strong>Insight</strong></div>
        <nav>
          <a href="#features">Возможности</a>
          <a href="#how">Как работает</a>
          <a href="#roadmap">Roadmap</a>
          <a href="#faq">FAQ</a>
          <RouterLink to="/terms">Условия</RouterLink>
          <RouterLink to="/privacy">Конфиденциальность</RouterLink>
        </nav>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.landing {
  --ink: var(--text-color);
  --muted: var(--text-muted);
  --line: var(--border-color);
  --violet: var(--secondary-color);
  --violet-2: var(--secondary-hover);
  --pink: var(--accent-color);
  --surface: var(--card-bg);
  --soft: var(--light-bg);
  color: var(--ink);
  background:
    radial-gradient(circle at 74% 4%, rgba(99,91,255,.13), transparent 28rem),
    radial-gradient(circle at 12% 10%, rgba(236,72,153,.07), transparent 22rem),
    var(--dark-bg);
  overflow: hidden;
}
.landing-shell { width: min(100% - 40px, 1240px); margin: 0 auto; }
.hero { padding: 74px 0 88px; }
.hero__grid { display: grid; grid-template-columns: .9fr 1.15fr; gap: 52px; align-items: center; }
.eyebrow,.section-kicker { color: var(--secondary-color); font-weight: 800; font-size: 12px; letter-spacing: .08em; text-transform: uppercase; }
.eyebrow { display: inline-flex; align-items: center; gap: 8px; padding: 8px 12px; border: 1px solid var(--line); border-radius: 999px; background: color-mix(in srgb, var(--surface) 88%, transparent); }
.eyebrow__dot { width: 7px; height: 7px; border-radius: 50%; background: linear-gradient(135deg,var(--violet),var(--pink)); box-shadow: 0 0 0 5px rgba(99,91,255,.08); }
.hero h1 { margin-top: 22px; font-size: clamp(42px,5.3vw,72px); line-height: 1.02; letter-spacing: -.055em; color: var(--ink); }
.hero h1 span { color: var(--violet); }
.hero__lead { max-width: 650px; margin-top: 24px; color: var(--muted); font-size: 18px; line-height: 1.72; }
.hero__actions { display: flex; gap: 12px; margin-top: 30px; flex-wrap: wrap; }
.cta { min-height: 50px; padding: 0 20px; display: inline-flex; align-items: center; justify-content: center; gap: 10px; border-radius: 13px; border: 1px solid transparent; font-weight: 800; cursor: pointer; transition: transform .18s ease, box-shadow .18s ease, background .18s ease; }
.cta:hover { transform: translateY(-2px); }
.cta--primary { color: #fff; background: linear-gradient(135deg,#625bff,#7139e7); box-shadow: 0 14px 30px rgba(99,91,255,.25); }
.cta--secondary { color: var(--ink); border-color: var(--line); background: color-mix(in srgb, var(--surface) 88%, transparent); }
.cta--white { color: #4b42e8; background: #fff; box-shadow: 0 15px 30px rgba(20,20,70,.18); }
.hero__meta { display: flex; gap: 20px; flex-wrap: wrap; margin-top: 20px; color: var(--muted); font-size: 12px; font-weight: 650; }

.product-preview { border: 1px solid rgba(112,99,255,.18); border-radius: 24px; background: color-mix(in srgb, var(--surface) 94%, transparent); box-shadow: 0 34px 80px rgba(61,48,145,.18); overflow: hidden; }
.product-preview__top { min-height: 54px; padding: 0 18px; display:flex; align-items:center; justify-content:space-between; border-bottom:1px solid var(--line); }
.preview-brand { display:flex; align-items:center; gap:8px; font-weight:900; }
.preview-brand__mark { padding:5px 7px; color:#fff; font-size:10px; border-radius:7px; background:linear-gradient(135deg,#625bff,#8b5cf6); }
.demo-badge { padding:6px 9px; border-radius:999px; background:color-mix(in srgb, var(--secondary-color) 11%, var(--surface)); color:var(--secondary-color); font-size:10px; font-weight:800; }
.preview-main { min-width:0; padding:clamp(16px, 3vw, 26px); }
.preview-main h2 { font-size:clamp(19px, 2.2vw, 24px); margin:0 0 12px; }
.preview-main p { color:var(--muted); line-height:1.55; margin:0 0 14px; }
.preview-main .cta + p { margin:12px 0 0; }
.demo-period { font-size:13px; }
.demo-period-filter { display:flex; flex-wrap:wrap; gap:8px; align-items:end; margin:0 0 12px; }
.demo-period-filter label { display:grid; gap:4px; font-size:13px; min-width:0; }
.demo-period-filter input { min-width:0; max-width:100%; font:inherit; padding:6px; border:1px solid var(--line); border-radius:8px; }
.demo-period-filter button[aria-disabled="true"] { opacity:.65; cursor:default; transform:none; }
.demo-nav { display:flex; flex-wrap:wrap; gap:8px; margin:0 0 12px; }
.demo-exit { margin-bottom:12px; }
.preview-main :is(button,input,summary,h2):focus-visible { outline:2px solid currentColor; outline-offset:3px; }
.demo-nav button { border:1px solid var(--line); color:var(--ink); border-radius:8px; padding:9px 12px; background:var(--surface); font:inherit; font-size:13px; cursor:pointer; }
.demo-nav button[aria-pressed="true"] { border-color:var(--secondary-color); color:var(--secondary-color); font-weight:700; }
.demo-metrics { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; margin:0 0 14px; }
.demo-metrics > div { background:var(--soft); border-radius:10px; padding:10px; }
.demo-metrics dt { color:var(--muted); font-size:12px; }
.demo-metrics dd { color:var(--ink); font-size:clamp(13px, 1.6vw, 18px); font-weight:800; margin:4px 0 0; }
.demo-products { width:100%; border-collapse:collapse; font-size:13px; }
.demo-products caption { font-weight:700; text-align:left; margin:0 0 6px; }
.demo-products th,.demo-products td { padding:7px 5px; border-bottom:1px solid var(--line); text-align:left; }
.demo-products tr > :last-child { text-align:right; }
.demo-caption { display:block; font-size:11px; color:var(--muted); font-weight:400; margin-top:3px; }
.demo-price-history { margin-top:18px; font-size:13px; }
.demo-price-history summary { cursor:pointer; font-weight:700; padding:8px 0; }
.demo-price-history p { margin:6px 0 0; }
.demo-price-history ul { padding:0; margin:4px 0 0; list-style:none; }
.demo-price-history li { display:grid; gap:4px; padding:8px 0; border-top:1px solid var(--line); }

.section { padding: 96px 0; }
.section--soft { background: var(--soft); border-top:1px solid var(--line); border-bottom:1px solid var(--line); }
.section-heading { max-width:780px; margin-bottom:42px; }
.section-heading h2,.final-cta h2 { margin-top:8px; color:var(--ink); font-size:clamp(32px,4vw,48px); letter-spacing:-.04em; line-height:1.08; }
.section-heading > p:last-child { margin-top:14px; color:var(--muted); font-size:16px; line-height:1.7; }
.section-heading--split { max-width:none; display:grid; grid-template-columns:1fr .7fr; gap:60px; align-items:end; }
.section-heading--split > p { margin:0 0 4px; }

.problem-grid { display:grid; grid-template-columns:repeat(3,1fr); gap:14px; }
.problem-card { padding:24px; min-height:210px; border:1px solid var(--line); border-radius:18px; background:linear-gradient(145deg,var(--surface),color-mix(in srgb, var(--surface) 94%, var(--pink) 6%)); }
.problem-card__icon { width:42px; height:42px; display:grid; place-items:center; border-radius:12px; color:var(--danger-color); background:color-mix(in srgb, var(--pink) 12%, var(--surface)); font-size:20px; font-weight:900; }
.problem-card h3,.feature-card h3,.roadmap-grid h3,.steps h3 { margin-top:18px; font-size:17px; letter-spacing:-.02em; }
.problem-card p,.feature-card p,.roadmap-grid p,.steps p { margin-top:9px; color:var(--muted); font-size:14px; line-height:1.65; }

.feature-grid { display:grid; grid-template-columns:repeat(4,1fr); gap:14px; }
.feature-card { display:flex; gap:14px; padding:20px; border:1px solid var(--line); border-radius:16px; background:var(--surface); box-shadow:var(--shadow-sm); }
.feature-card > span { flex:0 0 38px; width:38px; height:38px; display:grid; place-items:center; border-radius:11px; color:var(--secondary-color); background:color-mix(in srgb, var(--secondary-color) 12%, var(--surface)); font-weight:900; }
.feature-card h3 { margin-top:2px; }
.feature-card p { margin-top:6px; }

.proof { padding-top:20px; }
.proof__panel { padding:36px; display:grid; grid-template-columns:.6fr 1fr; gap:40px; align-items:center; border-radius:26px; background:linear-gradient(135deg,#17133f,#4e40cd 66%,#6c5cff); color:#fff; box-shadow:0 30px 80px rgba(56,47,143,.24); }
.proof__panel h2 { margin-top:8px; font-size:38px; letter-spacing:-.04em; }
.proof__panel .section-kicker { color:#cfcaff; }
.proof__items { display:grid; grid-template-columns:repeat(2,1fr); gap:12px; }
.proof__items article { padding:16px; display:flex; gap:12px; align-items:center; border:1px solid rgba(255,255,255,.13); border-radius:14px; background:rgba(255,255,255,.07); }
.proof__items strong { color:#cfcaff; font-size:13px; }
.proof__items span { font-size:13px; font-weight:700; }

.steps__grid { display:grid; grid-template-columns:repeat(3,1fr); gap:24px; }
.steps article { position:relative; padding:28px; border-top:1px solid var(--line); }
.steps article b { width:42px; height:42px; display:grid; place-items:center; border-radius:50%; color:#fff; background:linear-gradient(135deg,#635bff,#8b5cf6); box-shadow:0 10px 22px rgba(99,91,255,.25); }
.center-cta { margin-top:34px; text-align:center; }

.roadmap { background:var(--soft); border-top:1px solid var(--line); border-bottom:1px solid var(--line); }
.roadmap-grid { display:grid; grid-template-columns:repeat(3,1fr); gap:14px; }
.roadmap-grid article { padding:22px; border:1px solid var(--line); border-radius:17px; background:color-mix(in srgb, var(--surface) 94%, transparent); }
.roadmap-grid article > span { display:inline-flex; padding:5px 8px; border-radius:999px; color:var(--success-color); background:color-mix(in srgb, var(--success-color) 12%, var(--surface)); font-size:9px; font-weight:900; text-transform:uppercase; letter-spacing:.08em; }

.faq__grid { display:grid; grid-template-columns:.45fr 1fr; gap:70px; align-items:start; }
.faq__intro h2 { margin-top:8px; font-size:42px; letter-spacing:-.04em; }
.faq__intro > p:last-of-type { margin-top:12px; color:var(--muted); line-height:1.7; }
.text-link { margin-top:20px; padding:0; border:0; color:var(--secondary-color); background:transparent; font-weight:800; cursor:pointer; }
.faq__items details { border-bottom:1px solid var(--line); }
.faq__items summary { padding:20px 0; display:flex; justify-content:space-between; gap:20px; list-style:none; font-weight:800; cursor:pointer; }
.faq__items summary::-webkit-details-marker { display:none; }
.faq__items summary span { color:var(--secondary-color); font-size:20px; }
.faq__items details[open] summary span { transform:rotate(45deg); }
.faq__items details p { padding:0 0 20px; color:var(--muted); line-height:1.7; }

.final-cta { padding:34px 0 70px; }
.final-cta__panel { padding:44px; display:flex; justify-content:space-between; gap:36px; align-items:center; border-radius:28px; color:#fff; background:linear-gradient(115deg,#5045e5,#6d5dfc 55%,#a14ee9); box-shadow:0 28px 70px rgba(87,72,221,.25); }
.final-cta .section-kicker { color:#dcd8ff; }
.final-cta h2 { max-width:760px; color:#fff; font-size:40px; }
.final-cta p:last-child { max-width:700px; margin-top:12px; color:#ebe9ff; line-height:1.65; }
.final-cta .cta { flex:0 0 auto; }

.landing-footer { border-top:1px solid var(--line); background:var(--surface); }
.landing-footer__inner { min-height:90px; display:flex; justify-content:space-between; gap:24px; align-items:center; }
.landing-footer__brand { display:flex; align-items:center; gap:7px; }
.landing-footer__brand span { padding:6px 8px; border-radius:8px; color:#fff; background:#655cf3; font-size:11px; font-weight:900; }
.landing-footer nav { display:flex; gap:20px; flex-wrap:wrap; color:var(--muted); font-size:12px; font-weight:700; }

@media (max-width: 1050px) {
  .hero__grid { grid-template-columns:1fr; }
  .hero__copy { max-width:760px; }
  .feature-grid { grid-template-columns:repeat(2,1fr); }
  .problem-grid { grid-template-columns:repeat(2,1fr); }
  .proof__panel { grid-template-columns:1fr; }
}
@media (max-width: 760px) {
  .landing-shell { width:min(100% - 24px,1240px); }
  .hero { padding:52px 0 64px; }
  .hero h1 { font-size:42px; }
  .hero__lead { font-size:16px; }
  .hero__actions .cta { width:100%; }
  .hero__meta { gap:9px 16px; }
  .product-preview { border-radius:18px; }
  .section { padding:72px 0; }
  .section-heading--split { grid-template-columns:1fr; gap:10px; }
  .problem-grid,.feature-grid,.roadmap-grid,.steps__grid { grid-template-columns:1fr; }
  .problem-card { min-height:auto; }
  .faq__grid { grid-template-columns:1fr; gap:24px; }
  .proof__panel { padding:28px 20px; }
  .proof__items { grid-template-columns:1fr; }
  .final-cta__panel { padding:30px 22px; flex-direction:column; align-items:flex-start; }
  .final-cta .cta { width:100%; }
  .landing-footer__inner { padding:24px 0; align-items:flex-start; flex-direction:column; }
}
</style>
