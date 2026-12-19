<script setup>
import { computed, nextTick, onMounted, onBeforeUnmount, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import CatalogServices from '@/API/Dashboard/CatalogServices.js'
import BaseButton from '@/components/UI/Buttons/BaseButton.vue'
import FormMessage from '@/components/UI/FormMessage.vue'

const emit = defineEmits(['cancel', 'created'])
const title = ref('')
const input = ref(null)
const saving = ref(false)
const uncertain = ref(false)
const denied = ref(false)
const invalidTitle = ref(false)
const error = ref('')
const dirty = computed(() => Boolean(title.value))
let current

const discard = () => !dirty.value || uncertain.value || window.confirm('Уйти без сохранения черновика?')
function cancel() {
  if (!saving.value && discard()) emit('cancel', { refreshDrafts: uncertain.value })
}

onBeforeRouteLeave(() => !saving.value && discard())
onMounted(() => input.value?.focus())
onBeforeUnmount(() => current?.abort())

async function save() {
  if (saving.value || uncertain.value || denied.value) return
  const name = title.value.trim()
  invalidTitle.value = !name || name.length > 255
  if (invalidTitle.value) {
    error.value = 'Введите название товара длиной до 255 символов.'
    await nextTick()
    input.value?.focus()
    return
  }
  if (!window.confirm('Сохранить локальный черновик? Товар не будет опубликован.')) return

  const request = new AbortController()
  current = request
  saving.value = true
  error.value = ''
  try {
    const { data } = await CatalogServices.createDraft({ kind: 'simple', title: name }, request.signal)
    if (request.signal.aborted) return
    if (!data?.id || data.kind !== 'simple' || data.status !== 'draft') throw new Error('Unexpected response')
    title.value = ''
    emit('created', data.title)
  } catch (failure) {
    if (request.signal.aborted) return
    const status = failure.response?.status
    if ([401, 403, 404].includes(status)) {
      denied.value = true
      error.value = 'Создание черновиков недоступно. Вернитесь к списку и проверьте доступ.'
    } else if (status === 422) {
      error.value = 'Черновик не сохранён. Проверьте название товара.'
      invalidTitle.value = true
    } else {
      uncertain.value = true
      error.value = 'Не удалось подтвердить сохранение. Проверьте список черновиков, прежде чем создавать товар повторно.'
    }
  } finally {
    if (!request.signal.aborted) {
      saving.value = false
      if (invalidTitle.value) {
        await nextTick()
        input.value?.focus()
      }
    }
  }
}
</script>

<template>
  <form class="simple-draft-form" aria-labelledby="simple-draft-title" @submit.prevent="save">
    <h2 id="simple-draft-title">Новый простой товар</h2>
    <label for="simple-draft-name">Название товара</label>
    <input
      id="simple-draft-name"
      ref="input"
      v-model="title"
      maxlength="255"
      required
      :disabled="saving || uncertain || denied"
      :aria-invalid="invalidTitle || undefined"
      :aria-describedby="error ? 'simple-draft-error' : undefined"
      @input="invalidTitle = false; error = ''"
    />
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
.simple-draft-form input {
  min-width: 0; min-height: 40px; padding: 8px;
  border: 1px solid var(--border-color); border-radius: 9px;
  color: var(--text-color); background: var(--card-bg);
}
.simple-draft-actions { display: flex; flex-wrap: wrap; gap: 8px; }
</style>
