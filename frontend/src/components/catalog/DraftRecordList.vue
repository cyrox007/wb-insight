<script setup>
import { nextTick, onBeforeUnmount, ref } from 'vue'
import CatalogServices from '@/API/Dashboard/CatalogServices.js'
import DashboardState from '@/components/DashboardState.vue'
import DateTransform from '@/utils/date_transform.js'
import BaseButton from '@/components/UI/Buttons/BaseButton.vue'

const props = defineProps({
  productId: { type: String, required: true },
  history: Boolean,
  variantAxes: Boolean,
  offerId: { type: String, default: '' },
  offerSku: { type: String, default: '' },
})
const showHistory = props.history || Boolean(props.offerId)
const axisTypes = new Map([
  ['string', 'Текст'], ['enum', 'Список'], ['number', 'Число'],
  ['boolean', 'Да/нет'], ['color', 'Цвет'], ['date', 'Дата'],
])
const labels = props.variantAxes ? {
  region: 'Оси вариаций группы', heading: 'Оси вариаций', open: 'Показать оси вариаций',
  loading: 'Загрузка осей вариаций', denied: 'Оси вариаций недоступны', error: 'Не удалось загрузить оси вариаций',
  empty: 'Для группы явно не выбраны оси вариаций', emptyPage: 'На этой странице нет осей',
  list: 'Выбранные оси вариаций', pages: 'Страницы осей вариаций',
} : props.offerId ? {
  region: 'История SKU: ' + props.offerSku, heading: 'История SKU', open: 'Показать историю SKU',
  loading: 'Загрузка истории SKU', denied: 'История SKU недоступна', error: 'Не удалось загрузить историю SKU',
  empty: 'У предложения пока нет истории', emptyPage: 'На этой странице нет версий SKU',
  list: 'Версии SKU', pages: 'Страницы истории SKU',
} : props.history ? {
  region: 'История черновика', heading: 'История черновика', open: 'Показать историю',
  loading: 'Загрузка истории', denied: 'История недоступна', error: 'Не удалось загрузить историю',
  empty: 'У черновика пока нет истории', emptyPage: 'На этой странице нет версий',
  list: 'Версии черновика', pages: 'Страницы истории',
} : {
  region: 'Торговые предложения черновика', heading: 'Торговые предложения', open: 'Показать SKU',
  loading: 'Загрузка предложений', denied: 'Предложения недоступны', error: 'Не удалось загрузить предложения',
  empty: 'В черновике пока нет предложений', emptyPage: 'На этой странице нет предложений',
  list: 'SKU предложений', pages: 'Страницы предложений',
}
const actions = new Map([
  ['create', 'Создание'], ['edit', 'Изменение'], ['activate', 'Активация'],
  ['archive', 'Архивирование'], ['restore', 'Возврат из архива'],
  ['soft_delete', 'Удаление черновика'], ['restore_soft_delete', 'Восстановление черновика'],
])
function validItem(item) {
  if (props.variantAxes) {
    return typeof item?.attribute_id === 'string' && item.attribute_id !== ''
      && typeof item.slug === 'string' && item.slug !== '' && axisTypes.has(item.type)
      && (item.unit === null || typeof item.unit === 'string') && typeof item.allow_custom === 'boolean'
  }
  return showHistory
    ? Number.isInteger(item?.version) && item.version > 0 && typeof item.action === 'string'
    : item?.product_id === props.productId && typeof item.id === 'string' && item.id !== '' && item.status === 'draft' && typeof item.sku === 'string'
}
const limit = 30
const maxOffset = 10000
const items = ref(null)
const offset = ref(0)
const hasMore = ref(false)
const loading = ref(false)
const error = ref('')
const results = ref(null)
let requestedOffset = 0
let current

async function load(nextOffset) {
  if (loading.value) return
  const hadFocus = results.value?.contains(document.activeElement)
  const request = new AbortController()
  current = request
  requestedOffset = nextOffset
  loading.value = true
  error.value = ''
  items.value = null
  try {
    const read = props.variantAxes ? CatalogServices.listVariantAxes
      : props.history ? CatalogServices.listRevisions : CatalogServices.listOffers
    const params = { limit, offset: nextOffset }
    const { data } = props.offerId
      ? await CatalogServices.listOfferRevisions(props.productId, props.offerId, params, request.signal)
      : await read(props.productId, params, request.signal)
    if (request.signal.aborted) return
    if (!Array.isArray(data?.items) || !data.items.every(validItem)) throw new Error('Unexpected draft records')
    items.value = data.items
    offset.value = nextOffset
    hasMore.value = data.has_more === true
  } catch (failure) {
    if (request.signal.aborted) return
    error.value = [401, 403, 404].includes(failure.response?.status) ? 'denied' : 'load'
  } finally {
    if (!request.signal.aborted) {
      loading.value = false
      await nextTick()
      if (hadFocus && current === request && !request.signal.aborted && document.activeElement === document.body) {
        results.value?.focus()
      }
    }
  }
}

onBeforeUnmount(() => current?.abort())
</script>

<template>
  <section ref="results" class="draft-records" tabindex="-1" :aria-label="labels.region" :aria-busy="loading">
    <h3>{{ labels.heading }}</h3>
    <DashboardState v-if="loading" kind="loading" :aria-label="labels.loading" />
    <DashboardState v-else-if="error === 'denied'" :title="labels.denied" />
    <DashboardState
      v-else-if="error"
      kind="error"
      :title="labels.error"
      action-label="Повторить"
      @retry="load(requestedOffset)"
    />
    <BaseButton v-else-if="items === null" variant="outline" @click="load(0)">{{ labels.open }}</BaseButton>
    <template v-else>
      <p v-if="!items.length" role="status">{{ offset ? labels.emptyPage : labels.empty }}</p>
      <ul v-else :aria-label="labels.list">
        <li v-for="item in items" :key="variantAxes ? item.attribute_id : showHistory ? item.version : item.id">
          <template v-if="variantAxes">
            <strong>{{ item.slug }}</strong>
            <span>{{ axisTypes.get(item.type) }}{{ item.unit ? ', ' + item.unit : '' }}</span>
            <span v-if="item.allow_custom">Своё значение разрешено</span>
          </template>
          <template v-else-if="showHistory">
            <strong>Версия {{ item.version }} · {{ actions.get(item.action) ?? 'Другое изменение' }}</strong>
            <time v-if="item.created_at" :datetime="item.created_at">{{ DateTransform.formatDate(item.created_at) }}</time>
            <span v-if="offerId && item.snapshot?.sku">SKU: {{ item.snapshot.sku }}</span>
            <span v-else-if="!offerId && item.snapshot?.title">Название: {{ item.snapshot.title }}</span>
          </template>
          <template v-else>
            <span>SKU: {{ item.sku }}</span>
            <slot name="offer-actions" :offer="item" />
          </template>
        </li>
      </ul>
      <nav
        v-if="offset || hasMore"
        class="draft-record-pages"
        :aria-label="labels.pages"
      >
        <BaseButton variant="outline" :disabled="!offset" @click="load(offset - limit)">Назад</BaseButton>
        <span aria-live="polite">Страница {{ Math.floor(offset / limit) + 1 }}</span>
        <BaseButton variant="outline" :disabled="!hasMore || offset + limit > maxOffset" @click="load(offset + limit)">Далее</BaseButton>
      </nav>
    </template>
  </section>
</template>

<style scoped>
.draft-records { margin-block: 8px; min-width: 0; }
.draft-records:focus-visible { outline: 2px solid var(--secondary-color); outline-offset: 3px; }
.draft-records ul { padding-inline-start: 24px; overflow-wrap: anywhere; }
.draft-records li { display: list-item; border: 0; padding: 2px 0; }
.draft-records :deep(.draft-records) { padding-inline-start: 4px; }
.draft-records li :is(time, span) { display: block; }
.draft-record-pages { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
</style>
