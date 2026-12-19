<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import CatalogServices from '@/API/Dashboard/CatalogServices.js'
import DraftRecordList from '@/components/catalog/DraftRecordList.vue'
import SimpleDraftForm from '@/components/catalog/SimpleDraftForm.vue'
import FormMessage from '@/components/UI/FormMessage.vue'
import DashboardState from '@/components/DashboardState.vue'
import BaseButton from '@/components/UI/Buttons/BaseButton.vue'
import { useDashboardAccount } from '@/composables/dashboardAccount.js'

const kinds = {
  simple: 'Самостоятельный товар',
  variable: 'Группа торговых предложений',
  fixed_bundle: 'Фиксированный комплект',
  variable_bundle: 'Вариативный комплект',
}
const statuses = { draft: 'Черновики', active: 'Активные', archived: 'Архив' }
const statusLabels = { draft: 'Черновик', active: 'Активный', archived: 'Архивный' }
const dependencyLabels = {
  marketplace_bindings: 'Привязки к площадкам',
  bundles: 'Комплекты',
  collections: 'Коллекции',
  costs: 'Себестоимость',
  facts: 'Операции и история продаж',
}
const { loadAccounts, catalogListAvailable, catalogWriteAvailable, accountsError } = useDashboardAccount()
const pageSize = 30
const maxOffset = 10000
const query = ref('')
const kind = ref('')
const status = ref('draft')
const items = ref([])
const offset = ref(0)
const hasMore = ref(false)
const loading = ref(true)
const failure = ref('')
const pageRoot = ref(null)
const pageTitle = ref(null)
const results = ref(null)
let appliedFilters = { status: 'draft' }
let request
let detailRequest
const canOpenDraft = computed(() => catalogListAvailable.value && catalogWriteAvailable.value)
const openedDraftId = ref(null)
const draftDetails = ref(null)
const draftError = ref('')
const archivePreview = ref(null)
const archivePreviewStatus = ref('')
const archivePreviewLoading = ref(false)
const archiveSaving = ref(false)
const archiveNeedsReload = ref(false)
const creating = ref(false)
const editing = ref(null)
const confirmation = ref('')
const createAction = ref(null)

function startCreate() {
  if (archiveSaving.value || !canOpenDraft.value || loading.value || failure.value) return
  closeDraft()
  confirmation.value = ''
  creating.value = true
}

function startEdit() {
  const data = draftDetails.value
  if (archiveSaving.value || !canOpenDraft.value || data?.kind !== 'simple' || !Number.isInteger(data.version) || data.version < 1) return
  editing.value = data
  confirmation.value = ''
  closeDraft()
}

async function finishCreate(title, { refreshDrafts = false } = {}) {
  creating.value = false
  editing.value = null
  if (title !== undefined) {
    confirmation.value = 'Черновик сохранён: ' + title
  }
  if (title !== undefined || refreshDrafts) {
    query.value = ''
    kind.value = ''
    status.value = 'draft'
    await applyFilters()
  }
  await nextTick()
  if (document.activeElement === document.body) createAction.value?.querySelector('button')?.focus()
}

async function loadArchivePreview() {
  const product = draftDetails.value
  const signal = detailRequest?.signal
  if (!canOpenDraft.value || product?.kind !== 'simple' || !Number.isInteger(product.version)
      || product.version < 1 || !signal || signal.aborted || archivePreviewLoading.value
      || archiveSaving.value || archiveNeedsReload.value) return
  archivePreview.value = null
  archivePreviewStatus.value = 'Загрузка предварительной проверки…'
  archivePreviewLoading.value = true
  try {
    const { data } = await CatalogServices.archivePreview(product.id, signal)
    if (signal.aborted || !canOpenDraft.value) return
    if (data.product_id !== product.id || data.product_version !== product.version) {
      archivePreviewStatus.value = 'Черновик изменился. Закройте и снова откройте сведения.'
      return
    }
    archivePreview.value = data
    archivePreviewStatus.value = 'Предварительная проверка загружена.'
  } catch (error) {
    if (signal.aborted) return
    archivePreviewStatus.value = [401, 403, 404].includes(error.response?.status)
      ? 'Предварительная проверка недоступна. Обновите список.'
      : 'Не удалось загрузить предварительную проверку. Попробуйте ещё раз.'
  } finally {
    if (!signal.aborted) archivePreviewLoading.value = false
  }
}

async function archiveDraft() {
  const product = draftDetails.value
  const preview = archivePreview.value
  const signal = detailRequest?.signal
  if (archiveSaving.value || archivePreviewLoading.value || archiveNeedsReload.value
      || !canOpenDraft.value || product?.kind !== 'simple' || !signal || signal.aborted
      || !preview || preview.product_id !== product.id || preview.product_version !== product.version) return
  if (!window.confirm('Перенести этот черновик в локальный архив? Предложения и продажи на площадках не изменятся.')) return
  archiveSaving.value = true
  confirmation.value = ''
  archivePreviewStatus.value = 'Перенос черновика в локальный архив…'
  try {
    const { data } = await CatalogServices.archiveDraft(product.id, { expected_version: product.version }, signal)
    if (signal.aborted || !canOpenDraft.value) return
    if (data?.id !== product.id || data.status !== 'archived' || data.version !== product.version + 1
        || data.marketplace_operation_performed !== false) throw new Error('Unexpected archive response')
    confirmation.value = 'Черновик перенесён в локальный архив: ' + (product.title || 'Без названия')
  } catch (error) {
    if (signal.aborted) return
    archivePreview.value = null
    archiveNeedsReload.value = true
    const code = error.response?.status
    archivePreviewStatus.value = code === 409
      ? 'Черновик изменился. Закройте сведения и обновите список перед новой проверкой.'
      : [401, 403, 404].includes(code)
        ? 'Черновик недоступен. Обновите список.'
        : 'Не удалось подтвердить перенос. Сверьте списки «Черновики» и «Архив»; повтор не отправлен.'
    return
  } finally {
    archiveSaving.value = false
  }
  await load(0, { restoreFocus: true })
}

function closeDraft() {
  detailRequest?.abort()
  openedDraftId.value = null
  draftDetails.value = null
  draftError.value = ''
  archivePreview.value = null
  archivePreviewStatus.value = ''
  archivePreviewLoading.value = false
  archiveNeedsReload.value = false
}

async function toggleDraft(item) {
  if (archiveSaving.value) return
  const alreadyOpened = openedDraftId.value === item.id
  closeDraft()
  if (alreadyOpened || item.status !== 'draft' || !canOpenDraft.value) return

  const current = new AbortController()
  detailRequest = current
  openedDraftId.value = item.id
  try {
    const { data } = await CatalogServices.detail(item.id, current.signal)
    if (current.signal.aborted || !canOpenDraft.value) return
    if (data.id === item.id && data.status === 'draft') {
      draftDetails.value = data
    } else {
      draftError.value = 'Этот товар больше не является черновиком. Обновите список.'
    }
  } catch (error) {
    if (current.signal.aborted) return
    const status = error.response?.status
    draftError.value = [401, 403, 404].includes(status)
      ? 'Черновик недоступен. Обновите список.'
      : 'Не удалось загрузить черновик. Закройте и откройте сведения ещё раз.'
  }
}

watch(canOpenDraft, (allowed) => {
  if (!allowed) {
    closeDraft()
    creating.value = false
    editing.value = null
    confirmation.value = ''
  }
}, { flush: 'sync' })

async function load(nextOffset, { refreshProfile = false, restoreFocus = false } = {}) {
  if (archiveSaving.value) return
  const hadFocus = restoreFocus && pageRoot.value?.contains(document.activeElement)
  request?.abort()
  closeDraft()
  const current = new AbortController()
  request = current
  loading.value = true
  failure.value = ''
  items.value = []
  offset.value = nextOffset

  try {
    await loadAccounts({ force: refreshProfile })
    if (current.signal.aborted) return
    if (accountsError.value) {
      failure.value = 'profile'
      return
    }
    if (!catalogListAvailable.value) {
      failure.value = 'denied'
      return
    }
    const { data } = await CatalogServices.list({
      ...appliedFilters, limit: pageSize, offset: nextOffset,
    }, current.signal)
    if (current.signal.aborted) return
    items.value = data.items
    hasMore.value = data.has_more
  } catch (error) {
    if (current.signal.aborted) return
    failure.value = error.response?.status === 403 ? 'denied' : 'load'
  } finally {
    if (!current.signal.aborted) {
      loading.value = false
      if (hadFocus) {
        await nextTick()
        // A disabled or replaced control may have dropped focus. Do not steal it
        // if the user has already moved to something else during the request.
        if (request === current && !current.signal.aborted && document.activeElement === document.body) {
          const target = results.value ?? pageTitle.value
          target?.focus()
        }
      }
    }
  }
}

function applyFilters() {
  if (archiveSaving.value) return
  appliedFilters = {
    status: status.value,
    ...(kind.value ? { kind: kind.value } : {}),
    ...(query.value.trim() ? { q: query.value.trim() } : {}),
  }
  return load(0, { restoreFocus: true })
}

onMounted(() => load(0, { refreshProfile: true }))
onBeforeUnmount(() => {
  request?.abort()
  closeDraft()
})
</script>

<template>
  <section ref="pageRoot" class="catalog-page dashboard-page">
    <header>
      <h1 ref="pageTitle" tabindex="-1">Товары</h1>
      <p>Ваш каталог. Здесь можно просматривать товары и сохранять локальные черновики.</p>
      <div v-if="canOpenDraft && !failure" ref="createAction">
        <BaseButton v-show="!creating && !editing" :disabled="loading" @click="startCreate">Создать простой товар</BaseButton>
      </div>
    </header>

    <FormMessage v-if="confirmation" message-type="success" :message="confirmation" />
    <SimpleDraftForm v-if="(creating || editing) && canOpenDraft" :draft="editing ?? undefined" @cancel="options => finishCreate(undefined, options)" @created="finishCreate" />

    <DashboardState v-else-if="failure === 'denied'" title="Нет доступа к списку товаров" />
    <DashboardState
      v-else-if="failure === 'profile'"
      kind="error"
      title="Не удалось проверить доступ к каталогу"
      action-label="Повторить"
      @retry="load(offset, { refreshProfile: true, restoreFocus: true })"
    />

    <template v-else>
      <form v-if="catalogListAvailable" class="catalog-filters" aria-label="Фильтры товаров" @submit.prevent="applyFilters">
        <label>
          Название или SKU
          <input v-model="query" type="search" maxlength="128" />
        </label>
        <label>
          Вид товара
          <select v-model="kind">
            <option value="">Все виды</option>
            <option v-for="(label, value) in kinds" :key="value" :value="value">{{ label }}</option>
          </select>
        </label>
        <label>
          Статус
          <select v-model="status">
            <option v-for="(label, value) in statuses" :key="value" :value="value">{{ label }}</option>
          </select>
        </label>
        <BaseButton type="submit" :disabled="loading">Найти</BaseButton>
      </form>

      <section ref="results" class="catalog-results" tabindex="-1" aria-label="Результаты каталога">
        <DashboardState v-if="loading" kind="loading" aria-label="Загрузка товаров" />
        <DashboardState
          v-else-if="failure"
          kind="error"
          title="Не удалось загрузить товары"
          action-label="Повторить"
          @retry="load(offset, { refreshProfile: true, restoreFocus: true })"
        />
        <DashboardState v-else-if="!items.length" title="Товары не найдены" />
        <ul v-else class="catalog-list" aria-label="Список товаров">
          <li v-for="item in items" :key="item.id">
            <strong>{{ item.title || 'Без названия' }}</strong>
            <span>{{ kinds[item.kind] }} · {{ statusLabels[item.status] }}</span>
            <template v-if="canOpenDraft && item.status === 'draft'">
              <BaseButton
                type="button"
                variant="outline"
                class="draft-toggle"
                :aria-label="`Сведения о черновике: ${item.title || 'Без названия'}`"
                :aria-expanded="openedDraftId === item.id"
                :aria-controls="`draft-details-${item.id}`"
                @click="toggleDraft(item)"
              >Сведения о черновике</BaseButton>
              <div :id="`draft-details-${item.id}`" v-show="openedDraftId === item.id">
                <template v-if="openedDraftId === item.id">
                  <dl v-if="draftDetails" class="draft-details" aria-label="Сведения о черновике">
                    <dt>Описание</dt><dd>{{ draftDetails.description || 'Не указано' }}</dd>
                    <dt>Бренд</dt><dd>{{ draftDetails.brand || 'Не указан' }}</dd>
                    <dt>Производитель</dt><dd>{{ draftDetails.manufacturer || 'Не указан' }}</dd>
                  </dl>
                  <BaseButton
                    v-if="draftDetails?.kind === 'simple' && Number.isInteger(draftDetails.version)"
                    variant="outline"
                    @click="startEdit"
                  >Редактировать черновик</BaseButton>
                  <DraftRecordList v-if="draftDetails?.kind === 'simple'" :product-id="item.id" />
                  <DraftRecordList v-if="draftDetails?.kind === 'simple'" :product-id="item.id" history />
                  <section
                    v-if="draftDetails?.kind === 'simple' && Number.isInteger(draftDetails.version) && draftDetails.version > 0"
                    aria-label="Предварительная проверка архива"
                  >
                    <BaseButton
                      variant="outline"
                      :aria-disabled="archivePreviewLoading || archiveSaving || archiveNeedsReload"
                      @click="loadArchivePreview"
                    >{{ archivePreview ? 'Обновить проверку архива' : 'Проверить перед архивированием' }}</BaseButton>
                    <p v-if="archivePreviewStatus" role="status">{{ archivePreviewStatus }}</p>
                    <div v-if="archivePreview">
                      <p>Только предварительная проверка. Черновик не перенесён в архив.</p>
                      <dl class="draft-details">
                        <dt>Предложения (черновики / активные / архив / удалённые)</dt>
                        <dd>{{ ['draft', 'active', 'archived', 'deleted'].map(key => archivePreview.offers_by_status[key]).join(' / ') }}</dd>
                        <dt>Записей в истории товара</dt><dd>{{ archivePreview.product_revisions }}</dd>
                        <dt>Записей в истории предложений</dt><dd>{{ archivePreview.offer_revisions }}</dd>
                        <dt>Зависимости, которые эта проверка не охватывает</dt>
                        <dd>{{ archivePreview.unchecked_dependencies.map(key => dependencyLabels[key] ?? 'Другая зависимость').join(', ') || 'Нет в ответе сервера' }}</dd>
                      </dl>
                      <p>Данные о продажах на площадках не проверены.</p>
                      <BaseButton
                        variant="outline"
                        :aria-disabled="archiveSaving"
                        @click="archiveDraft"
                      >В локальный архив</BaseButton>
                    </div>
                  </section>
                  <p v-if="draftError" role="status">{{ draftError }}</p>
                  <p v-else-if="!draftDetails" role="status">Загрузка сведений…</p>
                </template>
              </div>
            </template>
          </li>
        </ul>
      </section>

      <nav v-if="catalogListAvailable && !failure && (offset || hasMore)" class="catalog-pagination" aria-label="Страницы товаров">
        <BaseButton variant="outline" :disabled="loading || offset === 0" @click="load(offset - pageSize, { restoreFocus: true })">Назад</BaseButton>
        <span aria-live="polite">Страница {{ Math.floor(offset / pageSize) + 1 }}</span>
        <BaseButton variant="outline" :disabled="loading || !hasMore || offset + pageSize > maxOffset" @click="load(offset + pageSize, { restoreFocus: true })">Далее</BaseButton>
      </nav>
    </template>
  </section>
</template>

<style scoped>
.catalog-page {
  width: min(100% - 32px, var(--content-width));
  margin: 24px auto 44px;
}
.catalog-results:focus-visible,
.catalog-page h1:focus-visible {
  outline: 2px solid var(--secondary-color);
  outline-offset: 3px;
}
.catalog-page header p,
.catalog-list li span {
  color: var(--text-muted);
}
.catalog-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: 12px;
  margin-block: 20px;
}
.catalog-filters label {
  min-width: 0;
  flex: 1 1 160px;
  display: grid;
  gap: 6px;
}
.catalog-filters input,
.catalog-filters select {
  min-width: 0;
  width: 100%;
  min-height: 40px;
  border: 1px solid var(--border-color);
  border-radius: 9px;
  padding: 8px;
  color: var(--text-color);
  background: var(--card-bg);
}
.catalog-list {
  margin-block: 16px;
  list-style: none;
  padding: 0;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-lg);
  background: var(--card-bg);
}
.catalog-list li {
  padding: 12px 16px;
  display: grid;
  gap: 4px;
  overflow-wrap: anywhere;
}
.catalog-list li + li {
  border-top: 1px solid var(--border-color);
}
.draft-toggle {
  justify-self: start;
}
.draft-details dd {
  margin: 0 0 8px;
  white-space: pre-wrap;
}
.catalog-pagination {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
</style>
