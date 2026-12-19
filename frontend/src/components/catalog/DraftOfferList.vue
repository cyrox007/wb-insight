<script setup>
import { nextTick, onBeforeUnmount, ref } from 'vue'
import CatalogServices from '@/API/Dashboard/CatalogServices.js'
import DashboardState from '@/components/DashboardState.vue'
import BaseButton from '@/components/UI/Buttons/BaseButton.vue'

const props = defineProps({ productId: { type: String, required: true } })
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
    const { data } = await CatalogServices.listOffers(props.productId, { limit, offset: nextOffset }, request.signal)
    if (request.signal.aborted) return
    if (!Array.isArray(data?.items) || data.items.some(item =>
      item?.product_id !== props.productId || item.status !== 'draft' || typeof item.sku !== 'string',
    )) throw new Error('Unexpected offer page')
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
  <section ref="results" class="draft-offers" tabindex="-1" aria-label="Торговые предложения черновика" :aria-busy="loading">
    <h3>Торговые предложения</h3>
    <DashboardState v-if="loading" kind="loading" aria-label="Загрузка предложений" />
    <DashboardState v-else-if="error === 'denied'" title="Предложения недоступны" />
    <DashboardState
      v-else-if="error"
      kind="error"
      title="Не удалось загрузить предложения"
      action-label="Повторить"
      @retry="load(requestedOffset)"
    />
    <BaseButton v-else-if="items === null" variant="outline" @click="load(0)">Показать SKU</BaseButton>
    <template v-else>
      <p v-if="!items.length" role="status">{{ offset ? 'На этой странице нет предложений' : 'В черновике пока нет предложений' }}</p>
      <ul v-else aria-label="SKU предложений">
        <li v-for="item in items" :key="item.id">SKU: {{ item.sku }}</li>
      </ul>
      <nav
        v-if="offset || hasMore"
        class="draft-offer-pages"
        aria-label="Страницы предложений"
      >
        <BaseButton variant="outline" :disabled="!offset" @click="load(offset - limit)">Назад</BaseButton>
        <span aria-live="polite">Страница {{ Math.floor(offset / limit) + 1 }}</span>
        <BaseButton variant="outline" :disabled="!hasMore || offset + limit > maxOffset" @click="load(offset + limit)">Далее</BaseButton>
      </nav>
    </template>
  </section>
</template>

<style scoped>
.draft-offers { margin-block: 8px; min-width: 0; }
.draft-offers:focus-visible { outline: 2px solid var(--secondary-color); outline-offset: 3px; }
.draft-offers ul { padding-inline-start: 24px; overflow-wrap: anywhere; }
.draft-offers li { display: list-item; border: 0; padding: 2px 0; }
.draft-offer-pages { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
</style>
