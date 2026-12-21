<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import CatalogServices from '@/API/Dashboard/CatalogServices.js'
import DraftRecordList from '@/components/catalog/DraftRecordList.vue'
import DraftAttributeForm from '@/components/catalog/DraftAttributeForm.vue'
import DraftBasicsForm from '@/components/catalog/DraftBasicsForm.vue'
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
const dependencyPreviewLabels = {
  archive: {
    region: 'Предварительная проверка архива',
    check: 'Проверить перед архивированием',
    refresh: 'Обновить проверку архива',
    summary: 'Только предварительная проверка. Черновик не перенесён в архив.',
  },
  delete: {
    region: 'Предварительная проверка удаления',
    check: 'Проверить перед удалением',
    refresh: 'Обновить проверку удаления',
    summary: 'Только предварительная проверка. Черновик не удалён. Физическое удаление недоступно.',
  },
}
const offerStates = ['draft', 'active', 'archived', 'deleted']
const deletionBlockerLabels = new Map([
  ['PRIOR_LOCAL_ACTIVATION', 'Черновик ранее активировался'],
  ['LOCAL_OFFER_DEPENDENCIES', 'Есть локальные предложения или их история'],
  ['DEPENDENCIES_UNVERIFIED', 'Не все зависимости проверены'],
])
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
const draftPreview = ref(null)
const previewType = ref('')
const lifecycleStatus = ref('')
const previewLoading = ref(false)
const lifecycleSaving = ref(false)
const attributeSaving = ref(false)
const openedOfferId = ref('')
const offerDirty = ref(false)

function warnBeforeUnload(event) {
  event.preventDefault()
  event.returnValue = true
}

watch(offerDirty, dirty => {
  // Подписка нужна только при правках: постоянный обработчик мешает кешу переходов.
  if (dirty) window.addEventListener('beforeunload', warnBeforeUnload)
  else window.removeEventListener('beforeunload', warnBeforeUnload)
}, { flush: 'sync' })

onBeforeRouteLeave(() => !attributeSaving.value && confirmDiscardOfferChanges())
const offerRevisions = ref({})
const offerOpener = ref(null)
const draftBusy = computed(() => lifecycleSaving.value || attributeSaving.value)
const lifecycleNeedsReload = ref(false)
const creating = ref(null)
const editing = ref(null)
const confirmation = ref('')
const createSimpleAction = ref(null)
const createGroupAction = ref(null)
const createFixedBundleAction = ref(null)
const createVariableBundleAction = ref(null)
const basicDraftKinds = ['simple', 'variable', 'fixed_bundle', 'variable_bundle']
const editLabels = {
  simple: 'Редактировать черновик',
  variable: 'Редактировать данные группы',
  fixed_bundle: 'Редактировать данные комплекта',
  variable_bundle: 'Редактировать данные вариативного комплекта',
}
const canEditDraft = computed(() => {
  const draft = draftDetails.value
  return canOpenDraft.value && draft?.status === 'draft' && basicDraftKinds.includes(draft.kind)
    && Number.isInteger(draft.version) && draft.version > 0
})

function startCreate(draftKind) {
  if (draftBusy.value || !canOpenDraft.value || loading.value || failure.value || !discardOfferChanges()) return
  if (!basicDraftKinds.includes(draftKind)) return
  closeDraft()
  confirmation.value = ''
  creating.value = draftKind
}

function startEdit() {
  if (draftBusy.value || lifecycleNeedsReload.value || !canEditDraft.value || !discardOfferChanges()) return
  editing.value = draftDetails.value
  confirmation.value = ''
  closeDraft()
}

async function finishCreate(title, { refreshDrafts = false } = {}) {
  const cancelledEdit = title === undefined && !refreshDrafts ? editing.value : null
  const createAction = {
    simple: createSimpleAction,
    variable: createGroupAction,
    fixed_bundle: createFixedBundleAction,
    variable_bundle: createVariableBundleAction,
  }[editing.value?.kind ?? creating.value]
  creating.value = null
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
  if (document.activeElement !== document.body) return
  if (cancelledEdit) {
    // The edit control was inside the collapsed detail, so return to its row's opener.
    const controls = CSS.escape(`draft-details-${cancelledEdit.id}`)
    const opener = results.value?.querySelector(`button[aria-controls="${controls}"]`)
    const target = opener ?? results.value ?? pageTitle.value
    target?.focus()
  } else {
    createAction?.value?.$el.focus()
  }
}

function supportsDraftPreview(product, type) {
  return product?.status === 'draft' && Number.isInteger(product.version) && product.version > 0
    && (product.kind === 'simple' || (type === 'activation' && product.kind === 'variable')
      || (type === 'delete' && basicDraftKinds.includes(product.kind)))
}

async function loadDraftPreview(type) {
  const product = draftDetails.value
  const signal = detailRequest?.signal
  if (!canOpenDraft.value || !supportsDraftPreview(product, type) || !signal || signal.aborted || previewLoading.value
      || draftBusy.value || lifecycleNeedsReload.value) return
  previewType.value = type
  draftPreview.value = null
  lifecycleStatus.value = 'Загрузка предварительной проверки…'
  previewLoading.value = true
  try {
    const activate = type === 'activation'
    const read = activate ? CatalogServices.activationPreview
      : type === 'delete' ? CatalogServices.deletePreview : CatalogServices.archivePreview
    const { data } = await read(product.id, signal)
    if (signal.aborted || !canOpenDraft.value) return
    if (data.product_id !== product.id || data.product_version !== product.version) {
      lifecycleStatus.value = 'Черновик изменился. Закройте и снова откройте сведения.'
      return
    }
    if (activate && (data.kind !== product.kind || data.marketplace_operation_performed !== false
        || !Array.isArray(data.issues) || !data.issues.every(issue => typeof issue?.message === 'string')
        || data.ready_for_local_activation !== (data.issues.length === 0))) {
      throw new Error('Unexpected activation preview')
    }
    if (type === 'delete' && (data.hard_delete_allowed !== false || data.soft_delete_effect !== 'LOCAL_ONLY'
        || data.marketplace_sales_checked !== false || !Array.isArray(data.blockers)
        || data.blockers.length === 0 || !data.blockers.every(code => typeof code === 'string')
        || !Array.isArray(data.unchecked_dependencies)
        || !data.unchecked_dependencies.every(key => typeof key === 'string')
        || [...offerStates.map(key => data.offers_by_status?.[key]), data.product_revisions, data.offer_revisions]
          .some(count => !Number.isInteger(count) || count < 0))) {
      throw new Error('Unexpected deletion preview')
    }
    draftPreview.value = data
    lifecycleStatus.value = activate
      ? (data.ready_for_local_activation
          ? 'Черновик готов к локальной активации по результатам проверки.'
          : 'Черновик пока не готов к локальной активации.')
      : 'Предварительная проверка загружена.'
  } catch (error) {
    if (signal.aborted) return
    lifecycleStatus.value = [401, 403, 404].includes(error.response?.status)
      ? 'Предварительная проверка недоступна. Обновите список.'
      : 'Не удалось загрузить предварительную проверку. Попробуйте ещё раз.'
  } finally {
    if (!signal.aborted) previewLoading.value = false
  }
}

function archiveDraft() {
  return changeDraftLifecycle('archive')
}

function restoreDraft() {
  return changeDraftLifecycle('restore')
}

async function changeDraftLifecycle(operation) {
  const restoring = operation === 'restore'
  const originalStatus = restoring ? 'archived' : 'draft'
  const targetStatus = restoring ? 'draft' : 'archived'
  const product = draftDetails.value
  const preview = previewType.value === 'archive' ? draftPreview.value : null
  const signal = detailRequest?.signal
  if (draftBusy.value || previewLoading.value || lifecycleNeedsReload.value
      || !canOpenDraft.value || product?.kind !== 'simple' || product.status !== originalStatus
      || !Number.isInteger(product.version) || product.version < 1 || !signal || signal.aborted
      || (!restoring && (!preview || preview.product_id !== product.id || preview.product_version !== product.version))) return
  const question = restoring ? 'Вернуть товар из локального архива в черновики?' : 'Перенести этот черновик в локальный архив?'
  if (!window.confirm(question + ' Предложения и продажи на площадках не изменятся.')) return
  lifecycleSaving.value = true
  confirmation.value = ''
  lifecycleStatus.value = restoring ? 'Восстановление черновика…' : 'Перенос черновика в локальный архив…'
  try {
    const command = { expected_version: product.version }
    const { data } = restoring
      ? await CatalogServices.restoreDraft(product.id, command, signal)
      : await CatalogServices.archiveDraft(product.id, command, signal)
    if (signal.aborted || !canOpenDraft.value) return
    if (data?.id !== product.id || data.status !== targetStatus || data.version !== product.version + 1
        || (restoring ? data.kind !== 'simple' : data.marketplace_operation_performed !== false)) {
      throw new Error('Unexpected catalog lifecycle response')
    }
    const result = restoring ? 'Черновик восстановлен: ' : 'Черновик перенесён в локальный архив: '
    confirmation.value = result + (product.title || 'Без названия')
  } catch (error) {
    if (signal.aborted) return
    draftPreview.value = null
    lifecycleNeedsReload.value = true
    const code = error.response?.status
    lifecycleStatus.value = restoring && error.response?.data?.error?.code === 'PRODUCT_NOT_RESTORABLE'
      ? 'История не подтверждает, что товар можно вернуть в черновики.'
      : code === 409
        ? 'Черновик изменился. Закройте сведения и обновите список перед новой проверкой.'
        : [401, 403, 404].includes(code)
          ? 'Черновик недоступен. Обновите список.'
          : 'Не удалось подтвердить ' + (restoring ? 'восстановление' : 'перенос')
            + '. Сверьте списки «Черновики» и «Архив»; повтор не отправлен.'
    return
  } finally {
    lifecycleSaving.value = false
  }
  await load(0, { restoreFocus: true })
}

function toggleOffer(offer, event) {
  if (draftBusy.value || !discardOfferChanges()) return
  const wasOpen = openedOfferId.value === offer.id
  openedOfferId.value = wasOpen ? '' : offer.id
  offerOpener.value = wasOpen ? null : event.currentTarget
}

function confirmDiscardOfferChanges() {
  return !offerDirty.value || window.confirm('Отменить несохранённые изменения ТП?')
}

function discardOfferChanges() {
  if (!confirmDiscardOfferChanges()) return false
  offerDirty.value = false
  return true
}

function beforeOfferPage() {
  if (draftBusy.value || !discardOfferChanges()) return false
  openedOfferId.value = ''
  return true
}

function refreshOfferAttributes(offer) {
  if (openedOfferId.value !== offer.id || draftDetails.value?.id !== offer.product_id) return
  offerRevisions.value[offer.id] = (offerRevisions.value[offer.id] ?? 0) + 1
}

function savedOfferAttribute(offer) {
  offerDirty.value = false
  refreshOfferAttributes(offer)
  draftPreview.value = null
  previewType.value = ''
}

function closeOffer() {
  if (!beforeOfferPage()) return
  const opener = offerOpener.value
  offerOpener.value = null
  nextTick(() => opener?.focus())
}

function closeDraft() {
  detailRequest?.abort()
  openedDraftId.value = null
  draftDetails.value = null
  draftError.value = ''
  draftPreview.value = null
  previewType.value = ''
  lifecycleStatus.value = ''
  previewLoading.value = false
  lifecycleNeedsReload.value = false
  attributeSaving.value = false
  openedOfferId.value = ''
  offerDirty.value = false
  offerRevisions.value = {}
  offerOpener.value = null
}

function attributeSaved(product) {
  if (openedDraftId.value !== product.id || !draftDetails.value) return
  draftDetails.value = product
  items.value = items.value.map(item => item.id === product.id ? { ...item, version: product.version } : item)
  draftPreview.value = null
  previewType.value = ''
  lifecycleStatus.value = ''
}

function attributeNeedsReload() {
  draftPreview.value = null
  previewType.value = ''
  lifecycleNeedsReload.value = true
}

async function toggleDraft(item) {
  if (draftBusy.value || !discardOfferChanges()) return
  const alreadyOpened = openedDraftId.value === item.id
  closeDraft()
  const archived = item.status === 'archived' && item.kind === 'simple'
  if (alreadyOpened || (!archived && item.status !== 'draft') || !canOpenDraft.value) return

  const current = new AbortController()
  detailRequest = current
  openedDraftId.value = item.id
  try {
    const { data } = await CatalogServices.detail(item.id, current.signal)
    if (current.signal.aborted || !canOpenDraft.value) return
    if (data.id === item.id && data.status === item.status && (!archived || data.kind === 'simple')) {
      draftDetails.value = data
    } else {
      draftError.value = archived ? 'Статус товара изменился. Обновите список.'
        : 'Этот товар больше не является черновиком. Обновите список.'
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
    creating.value = null
    editing.value = null
    confirmation.value = ''
  }
}, { flush: 'sync' })

async function load(nextOffset, { refreshProfile = false, restoreFocus = false, filters } = {}) {
  if (draftBusy.value || !discardOfferChanges()) return
  if (filters) appliedFilters = filters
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
        // Вернуть потерянный фокус, только если пользователь ещё не перенёс его сам.
        if (request === current && !current.signal.aborted && document.activeElement === document.body) {
          const target = results.value ?? pageTitle.value
          target?.focus()
        }
      }
    }
  }
}

function applyFilters() {
  const filters = {
    status: status.value,
    ...(kind.value ? { kind: kind.value } : {}),
    ...(query.value.trim() ? { q: query.value.trim() } : {}),
  }
  return load(0, { restoreFocus: true, filters })
}

onMounted(() => load(0, { refreshProfile: true }))
onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', warnBeforeUnload)
  request?.abort()
  closeDraft()
})
</script>

<template>
  <section ref="pageRoot" class="catalog-page dashboard-page">
    <header>
      <h1 ref="pageTitle" tabindex="-1">Товары</h1>
      <p>Ваш каталог. Здесь можно просматривать товары и сохранять локальные черновики.</p>
      <div v-if="canOpenDraft && !failure" v-show="!creating && !editing" class="catalog-create-actions">
        <BaseButton ref="createSimpleAction" :disabled="loading" @click="startCreate('simple')">Создать простой товар</BaseButton>
        <BaseButton ref="createGroupAction" variant="outline" :disabled="loading" @click="startCreate('variable')">Создать группу ТП</BaseButton>
        <BaseButton ref="createFixedBundleAction" variant="outline" :disabled="loading" @click="startCreate('fixed_bundle')">Создать фиксированный комплект</BaseButton>
        <BaseButton ref="createVariableBundleAction" variant="outline" :disabled="loading" @click="startCreate('variable_bundle')">Создать вариативный комплект</BaseButton>
      </div>
    </header>

    <FormMessage v-if="confirmation" message-type="success" :message="confirmation" />
    <DraftBasicsForm
      v-if="(creating || editing) && canOpenDraft"
      :draft="editing ?? undefined"
      :create-kind="creating ?? undefined"
      @cancel="options => finishCreate(undefined, options)"
      @created="finishCreate"
    />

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
            <template v-if="canOpenDraft && (item.status === 'draft' || (item.status === 'archived' && item.kind === 'simple'))">
              <BaseButton
                type="button"
                variant="outline"
                class="draft-toggle"
                :aria-label="`Сведения о ${item.status === 'archived' ? 'товаре в архиве' : 'черновике'}: ${item.title || 'Без названия'}`"
                :aria-expanded="openedDraftId === item.id"
                :aria-controls="`draft-details-${item.id}`"
                @click="toggleDraft(item)"
              >{{ item.status === 'archived' ? 'Сведения об архивном товаре' : 'Сведения о черновике' }}</BaseButton>
              <div :id="`draft-details-${item.id}`" v-show="openedDraftId === item.id">
                <template v-if="openedDraftId === item.id">
                  <dl v-if="draftDetails" class="draft-details" aria-label="Сведения о черновике">
                    <dt>Описание</dt><dd>{{ draftDetails.description || 'Не указано' }}</dd>
                    <dt>Бренд</dt><dd>{{ draftDetails.brand || 'Не указан' }}</dd>
                    <dt>Производитель</dt><dd>{{ draftDetails.manufacturer || 'Не указан' }}</dd>
                  </dl>
                  <BaseButton
                    v-if="canEditDraft"
                    variant="outline"
                    :disabled="draftBusy || lifecycleNeedsReload"
                    @click="startEdit"
                  >{{ editLabels[draftDetails.kind] }}</BaseButton>
                  <DraftRecordList v-if="canEditDraft" :key="'attributes-' + draftDetails.version" :product-id="item.id" attributes />
                  <DraftAttributeForm
                    v-if="canEditDraft"
                    :product="draftDetails"
                    :blocked="lifecycleSaving || previewLoading || lifecycleNeedsReload"
                    @saving="attributeSaving = $event"
                    @saved="attributeSaved"
                    @needs-reload="attributeNeedsReload"
                  />
                  <DraftRecordList
                    v-if="draftDetails?.kind === 'variable' && draftDetails.status === 'draft'"
                    :product-id="item.id"
                    variant-axes
                  />
                  <DraftRecordList
                    v-if="draftDetails?.kind === 'simple' || (draftDetails?.kind === 'variable' && draftDetails.status === 'draft')"
                    :product-id="item.id"
                    :before-page="beforeOfferPage"
                  >
                    <template #offer-actions="{ offer }">
                      <BaseButton
                        variant="outline"
                        :disabled="draftBusy"
                        :aria-expanded="openedOfferId === offer.id"
                        :aria-controls="'offer-effective-' + offer.id"
                        :aria-label="'Итоговые характеристики: ' + offer.sku"
                        @click="toggleOffer(offer, $event)"
                      >Итоговые характеристики</BaseButton>
                      <div v-if="openedOfferId === offer.id" :id="'offer-effective-' + offer.id">
                        <DraftRecordList
                          :product-id="item.id" :offer-id="offer.id" :offer-sku="offer.sku"
                          :refresh-key="offerRevisions[offer.id] ?? 0" attributes effective
                        />
                        <DraftAttributeForm
                          v-if="canEditDraft && offer.status === 'draft'"
                          :product="draftDetails" :offer="offer"
                          :blocked="lifecycleSaving || previewLoading || lifecycleNeedsReload"
                          @saving="attributeSaving = $event"
                          @dirty="offerDirty = $event"
                          @saved="savedOfferAttribute"
                          @reloaded="refreshOfferAttributes(offer)"
                        />
                        <BaseButton variant="outline" :disabled="draftBusy" @click="closeOffer">Закрыть итоговые характеристики</BaseButton>
                      </div>
                      <DraftRecordList
                        v-if="draftDetails"
                        :product-id="item.id"
                        :offer-id="offer.id"
                        :offer-sku="offer.sku"
                        :refresh-key="offerRevisions[offer.id] ?? 0"
                        attributes
                      />
                      <DraftRecordList
                        :product-id="item.id"
                        :offer-id="offer.id"
                        :offer-sku="offer.sku"
                      />
                    </template>
                  </DraftRecordList>
                  <DraftRecordList
                    v-if="draftDetails && (draftDetails.kind === 'simple' || draftDetails.status === 'draft')"
                    :key="'history-' + draftDetails.version"
                    :product-id="item.id"
                    history
                  />
                  <template v-for="(labels, type) in dependencyPreviewLabels" :key="type">
                    <section v-if="supportsDraftPreview(draftDetails, type)" :aria-label="labels.region">
                      <BaseButton
                        variant="outline"
                        :aria-disabled="previewLoading || draftBusy || lifecycleNeedsReload"
                        @click="loadDraftPreview(type)"
                      >{{ previewType === type && draftPreview ? labels.refresh : labels.check }}</BaseButton>
                      <p v-if="previewType === type && lifecycleStatus" role="status">{{ lifecycleStatus }}</p>
                      <div v-if="previewType === type && draftPreview">
                        <p>{{ labels.summary }}</p>
                        <dl class="draft-details">
                          <dt>Предложения (черновики / активные / архив / удалённые)</dt>
                          <dd>{{ offerStates.map(key => draftPreview.offers_by_status[key]).join(' / ') }}</dd>
                          <dt>Записей в истории товара</dt><dd>{{ draftPreview.product_revisions }}</dd>
                          <dt>Записей в истории предложений</dt><dd>{{ draftPreview.offer_revisions }}</dd>
                          <dt>Зависимости, которые эта проверка не охватывает</dt>
                          <dd>{{ draftPreview.unchecked_dependencies.map(key => dependencyLabels[key] ?? 'Другая зависимость').join(', ') || 'Нет в ответе сервера' }}</dd>
                        </dl>
                        <ul v-if="type === 'delete'" aria-label="Что мешает физическому удалению">
                          <li v-for="(code, index) in draftPreview.blockers" :key="index">
                            {{ deletionBlockerLabels.get(code) ?? 'Другое ограничение сервера' }}
                          </li>
                        </ul>
                        <p>Данные о продажах на площадках не проверены.</p>
                        <BaseButton
                          v-if="type === 'archive'"
                          variant="outline"
                          :aria-disabled="draftBusy"
                          @click="archiveDraft"
                        >В локальный архив</BaseButton>
                      </div>
                    </section>
                  </template>
                  <section
                    v-if="supportsDraftPreview(draftDetails, 'activation')"
                    aria-label="Готовность к локальной активации"
                  >
                    <BaseButton
                      variant="outline"
                      :aria-disabled="previewLoading || draftBusy || lifecycleNeedsReload"
                      @click="loadDraftPreview('activation')"
                    >{{ previewType === 'activation' && draftPreview ? 'Обновить проверку готовности' : 'Проверить готовность' }}</BaseButton>
                    <p v-if="previewType === 'activation' && lifecycleStatus" role="status">{{ lifecycleStatus }}</p>
                    <div v-if="previewType === 'activation' && draftPreview">
                      <ul v-if="draftPreview.issues.length" aria-label="Что мешает локальной активации">
                        <li v-for="(issue, index) in draftPreview.issues" :key="index">{{ issue.message }}</li>
                      </ul>
                      <p>Проверка не меняет статус черновика и ничего не отправляет на площадки.</p>
                    </div>
                  </section>
                  <section
                    v-if="draftDetails?.status === 'archived' && Number.isInteger(draftDetails.version) && draftDetails.version > 0"
                    aria-label="Восстановление из архива"
                  >
                    <p>Товар вернётся в локальные черновики без публикации.</p>
                    <BaseButton
                      variant="outline"
                      :aria-disabled="draftBusy || lifecycleNeedsReload"
                      @click="restoreDraft"
                    >Восстановить в черновики</BaseButton>
                    <p v-if="lifecycleStatus" role="status">{{ lifecycleStatus }}</p>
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
.catalog-create-actions { display: flex; flex-wrap: wrap; gap: 8px; }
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
