<script setup>
import { computed, nextTick, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import CatalogServices from '@/API/Dashboard/CatalogServices.js'
import BaseButton from '@/components/UI/Buttons/BaseButton.vue'
import FormMessage from '@/components/UI/FormMessage.vue'

const props = defineProps({
  draft: Object,
  createKind: { type: String, default: 'simple', validator: kind => ['simple', 'variable', 'fixed_bundle', 'variable_bundle'].includes(kind) },
})
const emit = defineEmits(['cancel', 'created'])
const baseline = ref(props.draft)
const draftKind = props.draft?.kind ?? props.createKind
const headings = {
  simple: { create: 'Новый простой товар', edit: 'Редактирование черновика' },
  variable: { create: 'Новая группа ТП', edit: 'Основные данные группы ТП' },
  fixed_bundle: { create: 'Новый фиксированный комплект', edit: 'Основные данные комплекта' },
  variable_bundle: { create: 'Новый вариативный комплект', edit: 'Основные данные вариативного комплекта' },
}
const heading = computed(() => headings[draftKind]?.[props.draft ? 'edit' : 'create'])
const title = ref(props.draft?.title ?? '')
const form = ref(null)
const optionalFields = [
  { key: 'description', label: 'Описание', max: 32000, multiline: true },
  { key: 'brand', label: 'Бренд', max: 255 },
  { key: 'manufacturer', label: 'Производитель', max: 255 },
]
const fields = [{ key: 'title', label: 'Название товара' }, ...optionalFields]
const details = ref(Object.fromEntries(optionalFields.map(({ key }) => [key, props.draft?.[key] ?? ''])))
const conflict = ref(null)
const conflictPending = ref(false)
const comparison = ref(null)
const conflictHeading = ref(null)
const normalized = (key, value) => (value ?? '').trim() || (key === 'title' ? '' : null)
const local = key => key === 'title' ? title.value : details.value[key]
const changedFields = computed(() => fields.filter(({ key }) =>
  normalized(key, local(key)) !== normalized(key, baseline.value?.[key]),
))
const differences = computed(() => changedFields.value.filter(({ key }) =>
  normalized(key, local(key)) !== normalized(key, conflict.value?.[key]),
))
const saving = ref(false)
const uncertain = ref(false)
const denied = ref(false)
const invalidField = ref('')
const error = ref('')
const dirty = computed(() => changedFields.value.length > 0)
const unavailable = computed(() => saving.value || uncertain.value || denied.value || conflictPending.value)
const focusField = name => form.value?.elements.namedItem(name)?.focus()
function clearFieldError(name) {
  if (invalidField.value === name) {
    invalidField.value = ''
    error.value = ''
  }
}
let current

const needsDiscardConfirmation = computed(() => dirty.value && !uncertain.value)
const discard = () => !needsDiscardConfirmation.value || window.confirm('Уйти без сохранения черновика?')
function warnBeforeUnload(event) {
  event.preventDefault()
  event.returnValue = true
}
watch(needsDiscardConfirmation, warn => {
  // Register only while necessary; a permanent listener can disable browser back/forward caching.
  if (warn) window.addEventListener('beforeunload', warnBeforeUnload)
  else window.removeEventListener('beforeunload', warnBeforeUnload)
}, { flush: 'sync' })
function cancel() {
  if (!saving.value && discard()) emit('cancel', { refreshDrafts: uncertain.value })
}

onBeforeRouteLeave(() => !saving.value && discard())
onMounted(() => focusField('title'))
onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', warnBeforeUnload)
  current?.abort()
})

function reviewLatest() {
  if (!conflict.value) return
  const edited = new Set(changedFields.value.map(({ key }) => key))
  const latest = conflict.value
  for (const { key } of fields) {
    if (edited.has(key)) continue
    if (key === 'title') title.value = latest.title
    else details.value[key] = latest[key] ?? ''
  }
  baseline.value = latest
  conflict.value = null
  conflictPending.value = false
  error.value = ''
  nextTick(() => focusField('title'))
}

async function readConflict(signal) {
  try {
    const { data } = await CatalogServices.detail(baseline.value.id, signal)
    if (signal.aborted) return
    if (data?.id === baseline.value.id && data.status === 'draft' && data.kind === draftKind
        && Number.isInteger(data.version) && data.version > baseline.value.version) {
      conflict.value = data
    } else {
      error.value = 'Нельзя обновить этот черновик. Введённые данные оставлены в форме.'
    }
  } catch {
    if (!signal.aborted) error.value = 'Не удалось загрузить актуальную версию. Введённые данные оставлены в форме.'
  }
}

async function save() {
  if (unavailable.value || (baseline.value && !dirty.value)) return
  const name = title.value.trim()
  if (!name || name.length > 255) {
    invalidField.value = 'title'
    error.value = 'Введите название товара длиной до 255 символов.'
    await nextTick()
    focusField('title')
    return
  }

  const payload = { kind: draftKind, title: name }
  for (const field of optionalFields) {
    const value = details.value[field.key].trim()
    if (value.length > field.max) {
      invalidField.value = field.key
      error.value = `Сократите поле «${field.label}» до ${field.max} символов.`
      await nextTick()
      focusField(field.key)
      return
    }
    if (value) payload[field.key] = value
  }
  const draft = baseline.value
  const update = draft && {
    expected_version: draft.version,
    ...Object.fromEntries(changedFields.value.map(({ key }) => [key, normalized(key, local(key))])),
  }
  if (!window.confirm('Сохранить локальный черновик? Товар не будет опубликован.')) return

  const request = new AbortController()
  current = request
  saving.value = true
  error.value = ''
  invalidField.value = ''
  try {
    const { data } = update
      ? await CatalogServices.updateDraft(draft.id, update, request.signal)
      : await CatalogServices.createDraft(payload, request.signal)
    if (request.signal.aborted) return
    if (!data?.id || data.kind !== draftKind || data.status !== 'draft' || (draft && data.id !== draft.id)) throw new Error('Unexpected response')
    title.value = ''
    details.value = { description: '', brand: '', manufacturer: '' }
    emit('created', data.title)
  } catch (failure) {
    if (request.signal.aborted) return
    const status = failure.response?.status
    if ([401, 403, 404].includes(status)) {
      denied.value = true
      error.value = 'Черновик недоступен. Вернитесь к списку и проверьте доступ.'
    } else if (draft && status === 409) {
      conflictPending.value = true
      error.value = 'Черновик изменился. Сохранение остановлено, ваши правки не потеряны.'
      await readConflict(request.signal)
    } else if (status === 422) {
      const issues = failure.response?.data?.detail
      const field = fields.find(({ key }) => Array.isArray(issues) && issues.some(issue =>
        Array.isArray(issue?.loc) && issue.loc[0] === 'body' && issue.loc[1] === key,
      ))
      invalidField.value = field?.key ?? 'title'
      error.value = field
        ? `Черновик не сохранён. Проверьте поле «${field.label}».`
        : 'Черновик не сохранён. Проверьте введённые данные.'
    } else {
      uncertain.value = true
      error.value = 'Не удалось подтвердить сохранение. Проверьте актуальные сведения в списке черновиков.'
    }
  } finally {
    if (!request.signal.aborted) {
      saving.value = false
      if (invalidField.value) {
        await nextTick()
        focusField(invalidField.value)
      } else if (conflictPending.value) {
        await nextTick()
        if (conflict.value) conflictHeading.value?.focus()
        else comparison.value?.focus()
      }
    }
  }
}
</script>

<template>
  <form ref="form" class="simple-draft-form" aria-labelledby="simple-draft-title" @submit.prevent="save">
    <h2 id="simple-draft-title">{{ heading }}</h2>
    <p v-if="draftKind === 'variable'">Здесь сохраняются только общие данные черновика. Оси и комбинации не настраиваются в этой форме.</p>
    <p v-if="draftKind === 'fixed_bundle'">Здесь сохраняются только общие данные черновика. Состав комплекта не настраивается в этой форме.</p>
    <p v-if="draftKind === 'variable_bundle'">Здесь сохраняются только общие данные черновика. Слоты, допустимые предложения и комбинации не настраиваются в этой форме.</p>
    <label for="simple-draft-name">Название товара</label>
    <input
      id="simple-draft-name"
      name="title"
      v-model="title"
      maxlength="255"
      required
      :disabled="unavailable"
      :aria-invalid="invalidField === 'title' || undefined"
      :aria-describedby="invalidField === 'title' ? 'simple-draft-error' : undefined"
      @input="clearFieldError('title')"
    />
    <template v-for="field in optionalFields" :key="field.key">
      <label :for="'simple-draft-' + field.key">{{ field.label }} (необязательно)</label>
      <textarea
        v-if="field.multiline"
        :id="'simple-draft-' + field.key"
        v-model="details[field.key]"
        :name="field.key"
        :maxlength="field.max"
        :disabled="unavailable"
        :aria-invalid="invalidField === field.key || undefined"
        :aria-describedby="invalidField === field.key ? 'simple-draft-error' : undefined"
        rows="4"
        @input="clearFieldError(field.key)"
      />
      <input
        v-else
        :id="'simple-draft-' + field.key"
        v-model="details[field.key]"
        :name="field.key"
        :maxlength="field.max"
        :disabled="unavailable"
        :aria-invalid="invalidField === field.key || undefined"
        :aria-describedby="invalidField === field.key ? 'simple-draft-error' : undefined"
        @input="clearFieldError(field.key)"
      />
    </template>
    <div v-if="error" ref="comparison" tabindex="-1">
      <FormMessage id="simple-draft-error" message-type="error" :message="error" />
    </div>
    <section v-if="conflict" class="draft-conflict" aria-labelledby="draft-conflict-title">
      <h3 id="draft-conflict-title" ref="conflictHeading" tabindex="-1">Сравнение изменений</h3>
      <dl v-if="differences.length">
        <template v-for="field in differences" :key="field.key">
          <dt>{{ field.label }}</dt>
          <dd>Сейчас на сервере: {{ conflict[field.key] || 'Не указано' }}</dd>
          <dd>Ваше значение: {{ local(field.key) || 'Не указано' }}</dd>
        </template>
      </dl>
      <p v-else>На сервере уже сохранены введённые вами значения.</p>
      <BaseButton variant="outline" :disabled="saving" @click="reviewLatest">
        Продолжить с актуальной версией
      </BaseButton>
    </section>
    <div class="simple-draft-actions">
      <BaseButton type="submit" :loading="saving" :disabled="unavailable || (Boolean(draft) && !dirty)">Сохранить черновик</BaseButton>
      <BaseButton variant="outline" :disabled="saving" @click="cancel">
        {{ uncertain || denied ? 'Вернуться к списку' : 'Отмена' }}
      </BaseButton>
    </div>
  </form>
</template>

<style scoped>
.simple-draft-form { max-width: 540px; margin-block: 20px; display: grid; gap: 8px; }
.simple-draft-form :is(input, textarea) {
  min-width: 0; min-height: 40px; padding: 8px;
  border: 1px solid var(--border-color); border-radius: 9px;
  font: inherit; color: var(--text-color); background: var(--card-bg);
}
.simple-draft-form textarea { resize: vertical; }
.draft-conflict dd { overflow-wrap: anywhere; white-space: pre-wrap; }
.simple-draft-actions { display: flex; flex-wrap: wrap; gap: 8px; }
</style>
