<script setup>
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import CatalogServices from '@/API/Dashboard/CatalogServices.js'
import BaseButton from '@/components/UI/Buttons/BaseButton.vue'
import FormMessage from '@/components/UI/FormMessage.vue'

const props = defineProps({ product: { type: Object, required: true }, blocked: Boolean })
const emit = defineEmits(['saving', 'saved', 'needs-reload'])
const types = { string: 'Текст', enum: 'Список', number: 'Число', boolean: 'Да/нет', color: 'Цвет', date: 'Дата' }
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
const selected = computed(() => definitions.value.find(item => item.id === attributeId.value))
const usesOptions = computed(() => ['enum', 'color'].includes(selected.value?.type))
const rows = ref([])
const working = ref(false)
const saving = ref(false)
const ready = ref(false)
const error = ref('')
const success = ref('')
const loadedVersion = ref(null)
const initial = ref('')
const conflict = ref(false)
const comparison = ref(null)
let counter = 0
let definitionOffset = 0
let request

function page(data, offset, valid) {
  if (!Array.isArray(data?.items) || data.items.length > pageSize || !data.items.every(valid)
    || data.limit !== pageSize || data.offset !== offset || typeof data.has_more !== 'boolean'
    || (data.has_more && data.items.length === 0)) throw new Error('Invalid attribute page')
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

async function open() {
  if (props.blocked || opened.value) return
  opened.value = true
  if (definitions.value.length === 0) await moreDefinitions()
  await nextTick()
  if (opened.value && document.activeElement === document.body) selector.value?.focus()
}

function close() {
  if (saving.value) return
  request?.abort()
  working.value = false
  opened.value = false
  attributeId.value = ''
  selectedReset()
  nextTick(() => opening.value?.$el.focus())
}

function selectedReset() {
  rows.value = []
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

async function readStoredValues(productId, choice, signal) {
  const hasOptions = ['enum', 'color'].includes(choice.type)
  let offset = 0
  const saved = []
  do {
    const { data } = await CatalogServices.listProductAttributes(productId, { limit: pageSize, offset }, signal)
    if (signal.aborted) return []
    const result = page(data, offset, row => typeof row?.attribute_id === 'string')
    saved.push(...result.items.filter(row => row.attribute_id === choice.id))
    // The API groups each attribute's positions consecutively. Stop after the chosen group.
    if (!result.has_more || (saved.length && result.items.at(-1)?.attribute_id !== choice.id)) break
    offset += pageSize
    if (offset > maxOffset) throw new Error('Saved attributes exceed the readable range')
  } while (true)
  if (saved.length > 100 || (!choice.multiple && saved.length > 1)) throw new Error('Unsupported value count')
  return saved.map((row, position) => {
    if (row.type !== choice.type || row.position !== position) throw new Error('Invalid stored attribute')
    const namedOption = hasOptions && typeof row.value?.id === 'string' && typeof row.value?.label === 'string'
    if (!namedOption && (row.type === 'boolean' ? typeof row.value !== 'boolean'
      : row.type === 'enum' || typeof row.value !== 'string')) throw new Error('Invalid stored attribute value')
    return namedOption ? { value: 'option:' + row.value.id, label: row.value.label } : { value: row.value }
  })
}

async function readSelection() {
  selectedReset()
  optionsMore.value = false
  const choice = selected.value
  if (!choice || props.blocked) return
  const originVersion = props.product.version
  const signal = startRequest()
  working.value = true
  try {
    if (usesOptions.value) await readOptions(choice.id, signal)
    if (signal.aborted) return
    const saved = await readStoredValues(props.product.id, choice, signal)
    if (signal.aborted) return
    saved.forEach(addRow)
    loadedVersion.value = originVersion
    initial.value = JSON.stringify(commandValues())
    ready.value = true
  } catch {
    if (!signal.aborted) error.value = 'Не удалось прочитать сохранённые значения. Повторите загрузку.'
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
  if (typeof row.value === 'boolean') return row.value ? 'Да' : 'Нет'
  return choiceOptions(row).find(option => 'option:' + option.id === row.value)?.label ?? row.value
}

async function compareWithServer() {
  const choice = selected.value
  if (!conflict.value || working.value || saving.value || !choice) return
  const { id, kind } = props.product
  const signal = startRequest()
  working.value = true
  error.value = ''
  comparison.value = null
  try {
    async function readVersion() {
      const { data } = await CatalogServices.detail(id, signal)
      if (data?.id !== id || data.kind !== kind || data.status !== 'draft'
        || !Number.isInteger(data.version) || data.version <= loadedVersion.value) {
        throw new Error('Invalid comparison version')
      }
      return data.version
    }
    const version = await readVersion()
    if (signal.aborted) return
    const saved = await readStoredValues(id, choice, signal)
    if (signal.aborted) return
    if (await readVersion() !== version) throw new Error('Draft changed during comparison')
    if (signal.aborted) return
    comparison.value = {
      local: rows.value.map(comparisonLabel),
      remote: saved.map(row => row.label ?? comparisonLabel(row)),
    }
  } catch {
    if (!signal.aborted) error.value = 'Не удалось сверить значения. Ваши правки остались в открытой форме. Повторите сверку.'
  } finally {
    if (!signal.aborted) working.value = false
  }
}

async function save() {
  if (!ready.value || working.value || saving.value || props.blocked || !selected.value
      || props.product.version !== loadedVersion.value) return
  const values = commandValues()
  error.value = ''
  success.value = ''
  if ((selected.value.required && values.length === 0) || values.some(value => value === '')) {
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
    const { data } = await CatalogServices.setProductAttribute(
      props.product.id, attributeId.value, { expected_version: version, values }, signal,
    )
    if (signal.aborted) return
    if (data?.id !== props.product.id || data.kind !== props.product.kind || data.status !== 'draft'
      || ![version, version + 1].includes(data.version)) throw new Error('Unexpected attribute write response')
    loadedVersion.value = data.version
    initial.value = JSON.stringify(values)
    emit('saved', data)
    success.value = 'Характеристика сохранена.'
  } catch (failure) {
    if (signal.aborted) return
    const status = failure.response?.status
    if (status === 422) {
      error.value = 'Проверьте тип, количество и варианты значений.'
    } else {
      conflict.value = status === 409
      emit('needs-reload')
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
  <section class="attribute-editor" aria-label="Редактирование характеристик карточки">
    <BaseButton v-if="!opened" ref="opening" variant="outline" :disabled="blocked" @click="open">
      Изменить характеристику
    </BaseButton>
    <template v-else>
      <BaseButton variant="outline" :disabled="saving" @click="close">Закрыть редактор характеристики</BaseButton>
      <form class="attribute-form" :aria-busy="working || saving" @submit.prevent="save">
        <label>
          Характеристика
          <select ref="selector" aria-label="Характеристика" v-model="attributeId" :disabled="working || saving || blocked" @change="readSelection">
            <option value="">Выберите характеристику</option>
            <option v-for="definition in definitions" :key="definition.id" :value="definition.id">
              {{ definition.slug }} · {{ types[definition.type] }}{{ definition.unit ? ' · ' + definition.unit : '' }}
            </option>
          </select>
        </label>
        <BaseButton v-if="definitionsMore && !blocked" variant="outline" :disabled="working || saving" @click="moreDefinitions">
          {{ definitions.length ? 'Ещё характеристики' : 'Загрузить характеристики' }}
        </BaseButton>
        <p v-if="!definitions.length && !definitionsMore && !working">В справочнике пока нет характеристик.</p>
        <p v-if="working" role="status">Загрузка характеристик…</p>
        <FormMessage v-if="error" message-type="error" :message="error" />
        <FormMessage v-if="success" message-type="success" :message="success" />
        <BaseButton v-if="conflict" variant="outline" :disabled="working" @click="compareWithServer">
          Сверить с сервером
        </BaseButton>
        <div v-if="comparison" role="group" aria-label="Сверка значений" aria-live="polite">
          <dl class="comparison">
            <template v-for="part in [{ title: 'Ваши значения', items: comparison.local },
              { title: 'Сохранено на сервере', items: comparison.remote }]" :key="part.title">
              <dt>{{ part.title }}</dt>
              <dd>
                <ol v-if="part.items.length">
                  <li v-for="(value, index) in part.items" :key="index">{{ value }}</li>
                </ol>
                <span v-else>Значений нет.</span>
              </dd>
            </template>
          </dl>
          <p>Чтобы снова редактировать, закройте и откройте сведения о черновике. Текущие правки не перенесутся.</p>
        </div>
        <BaseButton v-if="selected && !ready && !working && !blocked" variant="outline" @click="readSelection">
          Повторить загрузку значений
        </BaseButton>
        <fieldset v-if="selected && ready" :disabled="working || saving || blocked">
          <legend>Явные значения карточки</legend>
          <p v-if="rows.length === 0">Значений нет.</p>
          <div v-for="(row, index) in rows" :key="row.key" class="attribute-row">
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
            <BaseButton variant="outline" :aria-label="'Удалить значение ' + (index + 1)" @click="rows.splice(index, 1)">
              Удалить значение
            </BaseButton>
          </div>
          <BaseButton v-if="usesOptions && optionsMore" variant="outline" @click="moreOptions">Ещё варианты</BaseButton>
          <BaseButton v-if="rows.length < (selected.multiple ? 100 : 1)" variant="outline" @click="addRow()">
            Добавить значение
          </BaseButton>
          <BaseButton ref="saveButton" type="submit">{{ saving ? 'Сохранение…' : 'Сохранить характеристику' }}</BaseButton>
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
.comparison dt { grid-row: 1; font-weight: 600; }
.comparison dd { grid-row: 2; margin: 0; min-width: 0; }
.comparison ol { margin: 0; padding-inline-start: 1.25rem; }
</style>
