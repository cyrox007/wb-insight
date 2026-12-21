<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import CatalogServices from '@/API/Dashboard/CatalogServices.js'
import BaseButton from '@/components/UI/Buttons/BaseButton.vue'
import FormMessage from '@/components/UI/FormMessage.vue'

import { attributeTypes as types, formatAttribute, validEffectiveAttribute } from './attribute-values.js'

const props = defineProps({
  product: { type: Object, required: true },
  offer: { type: Object, default: null },
  blocked: Boolean,
})
const emit = defineEmits(['saving', 'saved', 'needs-reload', 'dirty', 'reloaded'])
const pageSize = 100
const maxOffset = 10000
const opened = ref(false)
const opening = ref(null)
const selector = ref(null)
const saveButton = ref(null)
const definitions = ref([])
const definitionsMore = ref(true)
const options = ref([])
const optionsMore = ref(false)
const optionOffset = ref(0)
const attributeId = ref('')
const axisIds = ref(new Set())
const selected = computed(() => definitions.value.find(item => item.id === attributeId.value))
const available = computed(() => definitions.value.filter(item => !props.offer
  || (!axisIds.value.has(item.id) && (item.allow_offer_override || legacyIds.value.has(item.id)))))
const usesOptions = computed(() => ['enum', 'color'].includes(selected.value?.type))
const rows = ref([])
const working = ref(false)
const saving = ref(false)
const ready = ref(false)
const error = ref('')
const success = ref('')
const loadedVersion = ref(null)
const target = ref(null)
const inherited = ref([])
const legacyIds = ref(new Set())
const reviewNeeded = ref(false)
const openingFailed = ref(false)
const storedOfferRows = ref(null)
const initial = ref('')
const conflict = ref(false)
const comparison = ref(null)
const snapshotMismatch = 'Данные товара или ТП изменились во время чтения. Обновите данные редактора.'
let counter = 0
let definitionOffset = 0
let request
const policyConflict = computed(() => props.offer && selected.value && !selected.value.allow_offer_override)
const dirty = computed(() => ready.value && JSON.stringify(commandValues()) !== initial.value)
watch(dirty, flag => emit('dirty', flag), { flush: 'sync' })

function page(data, offset, valid) {
  if (!Array.isArray(data?.items) || data.items.length > pageSize || !data.items.every(valid)
    || data.limit !== pageSize || data.offset !== offset || typeof data.has_more !== 'boolean'
    || (data.has_more && data.items.length === 0)) throw new Error('Некорректная страница характеристик')
  return data
}

function startRequest() {
  request?.abort()
  request = new AbortController()
  return request.signal
}

function addRow({ value = '', label = '' } = {}) {
  rows.value.push({ key: ++counter, value, label })
}

function validDefinition(item) {
  return typeof item?.id === 'string' && item.id !== '' && typeof item.slug === 'string' && item.slug !== ''
    && Object.hasOwn(types, item.type) && typeof item.multiple === 'boolean'
    && typeof item.required === 'boolean' && typeof item.allow_custom === 'boolean'
    && (!props.offer || typeof item.allow_offer_override === 'boolean')
}

async function moreDefinitions() {
  if (working.value || saving.value || !definitionsMore.value || props.blocked) return
  const signal = startRequest()
  working.value = true
  error.value = ''
  try {
    const { data } = await CatalogServices.listAttributeDefinitions({ limit: pageSize, offset: definitionOffset }, signal)
    if (signal.aborted) return
    const result = page(data, definitionOffset, validDefinition)
    definitions.value.push(...result.items)
    definitionOffset += pageSize
    definitionsMore.value = result.has_more && definitionOffset <= maxOffset
  } catch {
    if (!signal.aborted) error.value = 'Не удалось прочитать справочник. Повторите загрузку.'
  } finally {
    if (!signal.aborted) working.value = false
  }
}

async function readAll(read, signal, valid) {
  const values = []
  for (let offset = 0; offset <= maxOffset; offset += pageSize) {
    const { data } = await read({ limit: pageSize, offset }, signal)
    if (signal.aborted) return []
    const result = page(data, offset, valid)
    values.push(...result.items)
    if (!result.has_more) return values
  }
  throw new Error('В источнике слишком много значений')
}

async function currentVersions(signal) {
  const productId = props.product.id
  const { data: product } = await CatalogServices.detail(productId, signal)
  if (signal.aborted) return null
  if (product?.id !== productId || product.kind !== props.product.kind || product.status !== 'draft'
    || !Number.isInteger(product.version) || product.version < 1) throw new Error('Карточка недоступна')
  if (!props.offer) return { product: product.version }
  for (let offset = 0; offset <= maxOffset; offset += pageSize) {
    const { data } = await CatalogServices.listOffers(productId, { limit: pageSize, offset }, signal)
    if (signal.aborted) return null
    const result = page(data, offset, row => row?.product_id === productId
      && typeof row.id === 'string' && Number.isInteger(row.version) && row.version > 0)
    const offer = result.items.find(row => row.id === props.offer.id)
    if (offer?.status === 'draft') return { product: product.version, offer: offer.version }
    if (offer || !result.has_more) break
  }
  throw new Error('Предложение недоступно')
}

function sameVersions(expected, actual) {
  return expected.product === actual.product && expected.offer === actual.offer
}

async function readConsistently(signal, read, expected = null) {
  const before = await currentVersions(signal)
  if (signal.aborted) return null
  if (expected && !sameVersions(expected, before)) throw new Error(snapshotMismatch)
  const data = await read()
  if (signal.aborted) return null
  const after = await currentVersions(signal)
  if (signal.aborted) return null
  if (!sameVersions(before, after)) throw new Error(snapshotMismatch)
  return { version: after, data }
}

async function prepareOffer() {
  const signal = startRequest()
  working.value = true
  openingFailed.value = false
  error.value = ''
  try {
    const productId = props.product.id
    const snapshot = await readConsistently(signal, () => Promise.all([
      props.product.kind === 'variable' ? readAll(
        (params, abort) => CatalogServices.listVariantAxes(productId, params, abort),
        signal, row => typeof row?.attribute_id === 'string',
      ) : [],
      readAll(
        (params, abort) => CatalogServices.listOfferAttributes(productId, props.offer.id, params, abort),
        signal, row => typeof row?.attribute_id === 'string',
      ),
    ]))
    if (signal.aborted) return
    const [axes, rows] = snapshot.data
    target.value = snapshot.version
    axisIds.value = new Set(axes.map(row => row.attribute_id))
    storedOfferRows.value = rows
    legacyIds.value = new Set(rows.map(row => row.attribute_id))
    reviewNeeded.value = false
    return true
  } catch (failure) {
    if (!signal.aborted) {
      openingFailed.value = true
      request.abort()
      working.value = false
      error.value = [403, 404].includes(failure.response?.status) ? 'Редактирование предложения недоступно.'
        : failure.message === snapshotMismatch ? snapshotMismatch
          : 'Не удалось подготовить редактор ТП. Повторите загрузку.'
    }
  } finally {
    if (!signal.aborted) working.value = false
  }
}

async function prepare() {
  if (props.offer && !(await prepareOffer())) return false
  if (!opened.value || openingFailed.value) return false
  if (definitions.value.length === 0) await moreDefinitions()
  if (selected.value && available.value.includes(selected.value)) await readSelection()
  else if (attributeId.value) attributeId.value = ''
  await nextTick()
  if (!opened.value || request?.signal.aborted) return false
  if (document.activeElement === document.body) selector.value?.focus()
  return !error.value && !openingFailed.value
}

async function retryPrepare() {
  if (working.value || saving.value || props.blocked) return
  if (props.offer && dirty.value && !window.confirm('Отменить несохранённые изменения характеристики?')) return
  if (await prepare() && props.offer) emit('reloaded')
}

async function open() {
  if (props.blocked || opened.value) return
  opened.value = true
  await prepare()
}

function close() {
  if (saving.value) return
  if (dirty.value && !window.confirm('Отменить несохранённые изменения характеристики?')) return
  request?.abort()
  working.value = false
  opened.value = false
  attributeId.value = ''
  selectedReset()
  nextTick(() => opening.value?.$el.focus())
}

function selectedReset() {
  rows.value = []
  inherited.value = []
  options.value = []
  optionOffset.value = 0
  ready.value = false
  error.value = ''
  success.value = ''
  loadedVersion.value = null
  conflict.value = false
  comparison.value = null
}

async function readOptions(id, signal) {
  const offset = optionOffset.value
  const { data } = await CatalogServices.listAttributeOptions(id, { limit: pageSize, offset }, signal)
  if (signal.aborted) return
  const result = page(data, offset, row => typeof row?.id === 'string' && typeof row.label === 'string')
  options.value.push(...result.items)
  optionOffset.value += pageSize
  optionsMore.value = result.has_more && optionOffset.value <= maxOffset
}

async function moreOptions() {
  if (working.value || saving.value || !usesOptions.value || !optionsMore.value || props.blocked) return
  const signal = startRequest()
  working.value = true
  error.value = ''
  try {
    await readOptions(attributeId.value, signal)
  } catch {
    if (!signal.aborted) error.value = 'Не удалось загрузить варианты.'
  } finally {
    if (!signal.aborted) working.value = false
  }
}

async function readStoredValues(productId, choice, signal, kind = 'product') {
  if (kind === 'offer-cache' && storedOfferRows.value) {
    return storedValues(storedOfferRows.value.filter(row => row.attribute_id === choice.id), choice)
  }
  let offset = 0
  const saved = []
  do {
    const params = { limit: pageSize, offset }
    const { data } = kind === 'product' ? await CatalogServices.listProductAttributes(productId, params, signal)
      : await (kind === 'effective' ? CatalogServices.listEffectiveOfferAttributes : CatalogServices.listOfferAttributes)(
        productId, props.offer.id, params, signal,
      )
    if (signal.aborted) return []
    const result = page(data, offset, kind === 'effective' ? validEffectiveAttribute : row => typeof row?.attribute_id === 'string')
    saved.push(...result.items.filter(row => row.attribute_id === choice.id))
    // API отдаёт позиции одной характеристики подряд; после её группы читать дальше не нужно.
    if (!result.has_more || (saved.length && result.items.at(-1)?.attribute_id !== choice.id)) break
    offset += pageSize
    if (offset > maxOffset) throw new Error('Сохранённые характеристики выходят за пределы доступного диапазона')
  } while (true)
  return storedValues(saved, choice)
}

function storedValues(saved, choice) {
  const hasOptions = ['enum', 'color'].includes(choice.type)
  if (saved.length > 100 || (!choice.multiple && saved.length > 1)) throw new Error('Недопустимое количество сохранённых значений')
  return saved.map((row, position) => {
    if (row.type !== choice.type || row.position !== position) throw new Error('Некорректная сохранённая характеристика')
    const namedOption = hasOptions && typeof row.value?.id === 'string' && typeof row.value?.label === 'string'
    if (!namedOption && (row.type === 'boolean' ? typeof row.value !== 'boolean'
      : row.type === 'enum' || typeof row.value !== 'string')) throw new Error('Некорректное сохранённое значение характеристики')
    return namedOption ? { value: 'option:' + row.value.id, label: row.value.label } : { value: row.value }
  })
}

function changeSelection(event) {
  if (props.offer && dirty.value && !window.confirm('Отменить правки текущей характеристики?')) {
    event.target.value = attributeId.value
    return
  }
  attributeId.value = event.target.value
  readSelection()
}

async function readSelection() {
  selectedReset()
  optionsMore.value = false
  const choice = selected.value
  if (!choice || props.blocked) return
  const originVersion = props.offer ? target.value?.offer : props.product.version
  const signal = startRequest()
  working.value = true
  try {
    const read = async () => {
      if (usesOptions.value) await readOptions(choice.id, signal)
      if (signal.aborted) return null
      return Promise.all([
        readStoredValues(props.product.id, choice, signal, props.offer ? 'offer-cache' : 'product'),
        props.offer ? readStoredValues(props.product.id, choice, signal) : [],
      ])
    }
    const snapshot = props.offer ? await readConsistently(signal, read, target.value) : null
    const data = props.offer ? snapshot?.data : await read()
    if (signal.aborted) return
    const [saved, parent] = data
    inherited.value = parent
    saved.forEach(addRow)
    loadedVersion.value = originVersion
    initial.value = JSON.stringify(commandValues())
    ready.value = true
  } catch (failure) {
    if (signal.aborted) return
    if (failure.message === snapshotMismatch) {
      openingFailed.value = true
      error.value = snapshotMismatch
    } else {
      error.value = 'Не удалось прочитать сохранённые значения. Повторите загрузку.'
    }
  } finally {
    if (!signal.aborted) working.value = false
  }
}

function choiceOptions(row) {
  if (!row.label || typeof row.value !== 'string' || !row.value.startsWith('option:')) return options.value
  const id = row.value.slice(7)
  return options.value.some(option => option.id === id) ? options.value : [{ id, label: row.label }, ...options.value]
}

function commandValues() {
  return rows.value.map(row => {
    if (typeof row.value === 'boolean') return row.value
    if (usesOptions.value && row.value.startsWith('option:')) return { option_id: row.value.slice(7) }
    const value = row.value.trim()
    return selected.value?.type === 'number' ? value.replace(',', '.')
      : selected.value?.type === 'color' ? value.toUpperCase() : value
  })
}

function comparisonLabel(row) {
  if (typeof row.value === 'boolean') return formatAttribute({ type: 'boolean', value: row.value })
  return choiceOptions(row).find(option => 'option:' + option.id === row.value)?.label ?? row.value
}

async function compareWithServer() {
  const choice = selected.value
  if (!conflict.value || working.value || saving.value || !choice) return
  const { id } = props.product
  const signal = startRequest()
  working.value = true
  error.value = ''
  comparison.value = null
  try {
    const snapshot = await readConsistently(signal, () => Promise.all([
      readStoredValues(id, choice, signal, props.offer ? 'offer' : 'product'),
      props.offer ? readStoredValues(id, choice, signal, 'effective') : [],
    ]))
    if (signal.aborted) return
    if (!props.offer && snapshot.version.product <= loadedVersion.value) throw new Error('Версия не изменилась')
    const [saved, effective] = snapshot.data
    comparison.value = {
      local: rows.value.map(comparisonLabel),
      remote: saved.map(comparisonLabel),
      effective: effective.map(comparisonLabel),
    }
  } catch {
    if (!signal.aborted) error.value = 'Не удалось сверить значения. Ваши правки остались в открытой форме. Повторите сверку.'
  } finally {
    if (!signal.aborted) working.value = false
  }
}

function moveRow(index, delta) {
  const moved = rows.value.splice(index, 1)
  rows.value.splice(index + delta, 0, ...moved)
}

async function save({ reset = false } = {}) {
  if (!ready.value || working.value || saving.value || props.blocked || !selected.value
      || (!props.offer && props.product.version !== loadedVersion.value)
      || (props.offer && (reviewNeeded.value || !target.value || (policyConflict.value && !reset)))) return
  const values = reset ? [] : commandValues()
  error.value = ''
  success.value = ''
  if ((!props.offer && selected.value.required && values.length === 0) || values.some(value => value === '')) {
    error.value = 'Заполните все добавленные значения. Ненужную строку можно удалить.'
    return
  }
  if (JSON.stringify(values) === initial.value) {
    success.value = 'Значения не изменились.'
    return
  }
  const signal = startRequest()
  const version = loadedVersion.value
  const hadFocus = saveButton.value?.$el === document.activeElement
  saving.value = true
  emit('saving', true)
  try {
    const productId = props.product.id
    const { data } = props.offer
      ? await CatalogServices.setOfferAttribute(productId, props.offer.id, attributeId.value, {
        expected_version: version, expected_product_version: target.value.product, values,
      }, signal)
      : await CatalogServices.setProductAttribute(productId, attributeId.value, {
        expected_version: version, values,
      }, signal)
    if (signal.aborted) return
    if (data?.id !== (props.offer?.id ?? productId)
      || (props.offer ? data.product_id !== productId : data.kind !== props.product.kind)
      || data.status !== 'draft' || ![version, version + 1].includes(data.version)) {
      throw new Error('Неожиданный ответ при сохранении')
    }
    loadedVersion.value = data.version
    initial.value = JSON.stringify(values)
    if (props.offer) {
      storedOfferRows.value = null
      target.value = { ...target.value, offer: data.version }
      if (!values.length) {
        rows.value = []
        legacyIds.value.delete(attributeId.value)
        if (policyConflict.value) {
          attributeId.value = ''
          selectedReset()
        }
      } else {
        legacyIds.value.add(attributeId.value)
      }
    }
    emit('saved', data)
    success.value = 'Характеристика сохранена.'
  } catch (failure) {
    if (signal.aborted) return
    const status = failure.response?.status
    if (status === 422) {
      const message = failure.response?.data?.error?.message
      error.value = props.offer && typeof message === 'string' ? message : 'Проверьте тип, количество и варианты значений.'
    } else if (props.offer && [403, 404].includes(status)) {
      error.value = status === 403 ? 'Изменение этой характеристики недоступно.' : 'Торговое предложение недоступно.'
    } else {
      conflict.value = status === 409
      if (props.offer) {
        reviewNeeded.value = true
      } else {
        emit('needs-reload')
      }
      error.value = status === 409
        ? 'Черновик изменился. Значения не отправлены повторно. Сверьте их с сервером.'
        : 'Не удалось подтвердить сохранение. Закройте и снова откройте сведения перед повтором.'
    }
  } finally {
    if (!signal.aborted) {
      saving.value = false
      emit('saving', false)
      await nextTick()
      if (hadFocus && document.activeElement === document.body && !props.blocked) saveButton.value?.$el.focus()
    }
  }
}

onBeforeUnmount(() => request?.abort())
</script>

<template>
  <section class="attribute-editor" :aria-label="offer ? 'Редактирование характеристик ТП: ' + offer.sku : 'Редактирование характеристик карточки'">
    <BaseButton v-if="!opened" ref="opening" variant="outline" :disabled="blocked" @click="open">
      {{ offer ? 'Изменить характеристику ТП' : 'Изменить характеристику' }}
    </BaseButton>
    <template v-else>
      <BaseButton variant="outline" :disabled="saving" @click="close">Закрыть редактор характеристики</BaseButton>
      <form class="attribute-form" :aria-busy="working || saving" @submit.prevent="save()">
        <label>
          Характеристика
          <select ref="selector" aria-label="Характеристика" :value="attributeId" :disabled="working || saving || blocked || reviewNeeded || openingFailed" @change="changeSelection">
            <option value="">Выберите характеристику</option>
            <option v-for="definition in available" :key="definition.id" :value="definition.id">
              {{ definition.slug }} · {{ types[definition.type] }}{{ definition.unit ? ' · ' + definition.unit : '' }}
            </option>
          </select>
        </label>
        <BaseButton v-if="definitionsMore && !blocked && !openingFailed && !reviewNeeded" variant="outline" :disabled="working || saving" @click="moreDefinitions">
          {{ definitions.length ? 'Ещё характеристики' : 'Загрузить характеристики' }}
        </BaseButton>
        <p v-if="!definitions.length && !definitionsMore && !working">В справочнике пока нет характеристик.</p>
        <BaseButton v-if="openingFailed" variant="outline" :disabled="working || blocked" @click="retryPrepare">Повторить загрузку редактора</BaseButton>
        <p v-if="offer && !available.length && !definitionsMore && !working">Нет обычных характеристик, доступных для изменения.</p>
        <p v-if="offer && dirty" role="status">Есть несохранённые изменения.</p>
        <p v-if="working" role="status">Загрузка характеристик…</p>
        <FormMessage v-if="error" message-type="error" :message="error" />
        <FormMessage v-if="success" message-type="success" :message="success" />
        <BaseButton v-if="conflict" variant="outline" :disabled="working" @click="compareWithServer">
          Сверить с сервером
        </BaseButton>
        <div v-if="comparison" role="group" aria-label="Сверка значений" aria-live="polite">
          <dl class="comparison">
            <template v-for="part in [{ title: 'Ваши значения', items: comparison.local },
              { title: 'Сохранено на сервере', items: comparison.remote },
              ...(offer ? [{ title: 'Итоговые значения на сервере', items: comparison.effective }] : [])]" :key="part.title">
              <dt>{{ part.title }}</dt>
              <dd>
                <ol v-if="part.items.length">
                  <li v-for="(value, index) in part.items" :key="index">{{ value }}</li>
                </ol>
                <span v-else>Значений нет.</span>
              </dd>
            </template>
          </dl>
          <p>Чтобы снова редактировать, {{ offer ? 'закройте и откройте редактор ТП' : 'закройте и откройте сведения о черновике' }}. Текущие правки не перенесутся.</p>
        </div>
        <BaseButton v-if="selected && !ready && !working && !blocked && !openingFailed" variant="outline" @click="readSelection">
          Повторить загрузку значений
        </BaseButton>
        <fieldset v-if="selected && ready" :disabled="working || saving || blocked">
          <legend>{{ offer ? 'Индивидуальные значения ТП' : 'Явные значения карточки' }}</legend>
          <p v-if="offer">Значение товара: {{ inherited.length ? inherited.map(comparisonLabel).join('; ') : 'Не заполнено' }}</p>
          <p v-if="policyConflict">Конфликт политики: можно только вернуть значение товара.</p>
          <p v-if="rows.length === 0">Значений нет.</p>
          <div v-for="(row, index) in rows" v-show="!policyConflict" :key="row.key" class="attribute-row">
            <label>
              Значение {{ index + 1 }}
              <select v-if="selected.type === 'boolean'" :aria-label="'Значение ' + (index + 1)" v-model="row.value">
                <option value="">Выберите</option><option :value="true">Да</option><option :value="false">Нет</option>
              </select>
              <select v-else-if="selected.type === 'enum' || (selected.type === 'color' && !selected.allow_custom)"
                :aria-label="'Значение ' + (index + 1)" v-model="row.value">
                <option value="">Выберите вариант</option>
                <option v-for="option in choiceOptions(row)" :key="option.id" :value="'option:' + option.id">{{ option.label }}</option>
              </select>
              <input v-else-if="selected.type === 'date'" v-model="row.value" type="date" />
              <input v-else-if="selected.type === 'color'" :value="row.value.startsWith('option:') ? '' : row.value"
                type="text" maxlength="7" placeholder="#123ABC" @input="row.value = $event.target.value" />
              <input v-else v-model="row.value" type="text" :maxlength="selected.type === 'string' ? 512 : 36"
                :inputmode="selected.type === 'number' ? 'decimal' : undefined" />
            </label>
            <label v-if="selected.type === 'color' && selected.allow_custom">
              Или вариант цвета из справочника
              <select :aria-label="'Вариант цвета ' + (index + 1)" :value="row.value.startsWith('option:') ? row.value : ''" @change="row.value = $event.target.value">
                <option value="">Свободный HEX</option>
                <option v-for="option in choiceOptions(row)" :key="option.id" :value="'option:' + option.id">{{ option.label }}</option>
              </select>
            </label>
            <BaseButton v-if="offer && selected.multiple && index > 0" variant="outline"
              :aria-label="'Поднять значение ' + (index + 1)" :disabled="reviewNeeded" @click="moveRow(index, -1)">Поднять</BaseButton>
            <BaseButton v-if="offer && selected.multiple && index + 1 < rows.length" variant="outline"
              :aria-label="'Опустить значение ' + (index + 1)" :disabled="reviewNeeded" @click="moveRow(index, 1)">Опустить</BaseButton>
            <BaseButton variant="outline" :aria-label="'Удалить значение ' + (index + 1)" @click="rows.splice(index, 1)">
              Удалить значение
            </BaseButton>
          </div>
          <BaseButton v-if="!policyConflict && !reviewNeeded && usesOptions && optionsMore" variant="outline" @click="moreOptions">Ещё варианты</BaseButton>
          <BaseButton v-if="!policyConflict && !reviewNeeded && rows.length < (selected.multiple ? 100 : 1)" variant="outline" @click="addRow()">
            Добавить значение
          </BaseButton>
          <BaseButton v-if="offer && initial !== '[]'" variant="outline" :disabled="reviewNeeded"
            @click="save({ reset: true })">Вернуть значение товара</BaseButton>
          <BaseButton v-if="!policyConflict" ref="saveButton" type="submit" :disabled="reviewNeeded">{{ saving ? 'Сохранение…' : 'Сохранить характеристику' }}</BaseButton>
        </fieldset>
      </form>
    </template>
  </section>
</template>

<style scoped>
.attribute-editor, .attribute-form, fieldset, .attribute-row { display: grid; gap: .55rem; min-width: 0; }
.attribute-form { margin-top: .55rem; overflow-wrap: anywhere; }
fieldset { margin: 0; border: 1px solid var(--border-color); border-radius: 8px; padding: .6rem; }
label { display: grid; gap: .25rem; min-width: 0; }
input, select { box-sizing: border-box; width: 100%; min-width: 0; color: var(--text-color); background: var(--medium-bg);
  border: 1px solid var(--border-color); border-radius: 8px; padding: .55rem; }
.attribute-row { padding-block: .35rem; }
.comparison { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: .35rem; }
.comparison dt { font-weight: 600; }
.comparison dd { margin: 0; min-width: 0; }
.comparison ol { margin: 0; padding-inline-start: 1.25rem; }
</style>
