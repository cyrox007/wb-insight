<script setup>
import { computed, nextTick, onMounted, onBeforeUnmount, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import CatalogServices from '@/API/Dashboard/CatalogServices.js'
import BaseButton from '@/components/UI/Buttons/BaseButton.vue'
import FormMessage from '@/components/UI/FormMessage.vue'

const emit = defineEmits(['cancel', 'created'])
const title = ref('')
const form = ref(null)
const optionalFields = [
  { key: 'description', label: 'Описание', max: 32000, multiline: true },
  { key: 'brand', label: 'Бренд', max: 255 },
  { key: 'manufacturer', label: 'Производитель', max: 255 },
]
const details = ref({ description: '', brand: '', manufacturer: '' })
const saving = ref(false)
const uncertain = ref(false)
const denied = ref(false)
const invalidField = ref('')
const error = ref('')
const dirty = computed(() => Boolean(title.value) || optionalFields.some(({ key }) => details.value[key]))
const unavailable = computed(() => saving.value || uncertain.value || denied.value)
const focusField = name => form.value?.elements.namedItem(name)?.focus()
function clearFieldError(name) {
  if (invalidField.value === name) {
    invalidField.value = ''
    error.value = ''
  }
}
let current

const discard = () => !dirty.value || uncertain.value || window.confirm('Уйти без сохранения черновика?')
function cancel() {
  if (!saving.value && discard()) emit('cancel', { refreshDrafts: uncertain.value })
}

onBeforeRouteLeave(() => !saving.value && discard())
onMounted(() => focusField('title'))
onBeforeUnmount(() => current?.abort())

async function save() {
  if (saving.value || uncertain.value || denied.value) return
  const name = title.value.trim()
  if (!name || name.length > 255) {
    invalidField.value = 'title'
    error.value = 'Введите название товара длиной до 255 символов.'
    await nextTick()
    focusField('title')
    return
  }

  const payload = { kind: 'simple', title: name }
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
  if (!window.confirm('Сохранить локальный черновик? Товар не будет опубликован.')) return

  const request = new AbortController()
  current = request
  saving.value = true
  error.value = ''
  invalidField.value = ''
  try {
    const { data } = await CatalogServices.createDraft(payload, request.signal)
    if (request.signal.aborted) return
    if (!data?.id || data.kind !== 'simple' || data.status !== 'draft') throw new Error('Unexpected response')
    title.value = ''
    details.value = { description: '', brand: '', manufacturer: '' }
    emit('created', data.title)
  } catch (failure) {
    if (request.signal.aborted) return
    const status = failure.response?.status
    if ([401, 403, 404].includes(status)) {
      denied.value = true
      error.value = 'Создание черновиков недоступно. Вернитесь к списку и проверьте доступ.'
    } else if (status === 422) {
      const issues = failure.response?.data?.detail
      const fields = [{ key: 'title', label: 'Название товара' }, ...optionalFields]
      const field = fields.find(({ key }) => Array.isArray(issues) && issues.some(issue =>
        Array.isArray(issue?.loc) && issue.loc[0] === 'body' && issue.loc[1] === key,
      ))
      invalidField.value = field?.key ?? 'title'
      error.value = field
        ? `Черновик не сохранён. Проверьте поле «${field.label}».`
        : 'Черновик не сохранён. Проверьте введённые данные.'
    } else {
      uncertain.value = true
      error.value = 'Не удалось подтвердить сохранение. Проверьте список черновиков, прежде чем создавать товар повторно.'
    }
  } finally {
    if (!request.signal.aborted) {
      saving.value = false
      if (invalidField.value) {
        await nextTick()
        focusField(invalidField.value)
      }
    }
  }
}
</script>

<template>
  <form ref="form" class="simple-draft-form" aria-labelledby="simple-draft-title" @submit.prevent="save">
    <h2 id="simple-draft-title">Новый простой товар</h2>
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
    <FormMessage v-if="error" id="simple-draft-error" message-type="error" :message="error" />
    <div class="simple-draft-actions">
      <BaseButton type="submit" :loading="saving" :disabled="uncertain || denied">Сохранить черновик</BaseButton>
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
.simple-draft-actions { display: flex; flex-wrap: wrap; gap: 8px; }
</style>
