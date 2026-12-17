import { reactive, ref } from 'vue'

// Персональные настройки и подтверждение email принадлежат экземпляру профиля.
export function useProfileSettings({
  ProfileServices, notify, authStore, isStaff,
  getStorage = () => localStorage,
  confirmAction = message => confirm(message),
}) {
  const user = ref({})
  const isSavingProfile = ref(false)
  const isEmailChangeSaving = ref(false)
  const isEmailChangeCancelling = ref(false)
  const showEmailChange = ref(false)
  const emailChangeValue = ref('')

  const profileForm = reactive({
    full_name: '',
    tax_percent: 0,
    timezone: 'Europe/Moscow',
  })

  function syncProfileForm() {
    profileForm.full_name = user.value.full_name || ''
    profileForm.tax_percent = Number((Number(user.value.tax_rate ?? 0) * 100).toPrecision(15))
    profileForm.timezone = user.value.timezone || 'Europe/Moscow'
  }

  async function saveProfile() {
    const rawTaxPercent = String(profileForm.tax_percent ?? '').trim()
    const taxPercent = rawTaxPercent === '' ? NaN : Number(rawTaxPercent)
    if (!profileForm.full_name.trim()) {
      notify.error(isStaff.value ? 'Укажите имя' : 'Укажите имя или название компании')
      return
    }
    if (!isStaff.value && (!Number.isFinite(taxPercent) || taxPercent < 0 || taxPercent > 100)) {
      notify.error('Налоговая ставка должна быть от 0 до 100%')
      return
    }

    isSavingProfile.value = true
    try {
      const payload = {
        full_name: profileForm.full_name.trim(),
        timezone: profileForm.timezone,
      }
      if (!isStaff.value) {
        payload.tax_rate = taxPercent / 100
      }

      const response = await ProfileServices.updateProfile(payload)
      const result = response.data
      if (result.status === 'error') {
        notify.error(result.error?.message || 'Не удалось сохранить настройки')
        return
      }

      user.value = result.user
      const storage = getStorage()
      const storedUser = JSON.parse(storage.getItem('user') || '{}')
      const nextStoredUser = { ...storedUser, ...result.user }
      storage.setItem('user', JSON.stringify(nextStoredUser))
      authStore.login(nextStoredUser)
      syncProfileForm()
      notify.success('Настройки сохранены')
    } catch (error) {
      notify.error(error.response?.data?.error?.message || 'Не удалось сохранить настройки')
    } finally {
      isSavingProfile.value = false
    }
  }

  function openEmailChange() {
    emailChangeValue.value = user.value.pending_email || ''
    showEmailChange.value = true
  }

  function closeEmailChange() {
    showEmailChange.value = false
    emailChangeValue.value = ''
  }

  async function cancelPendingEmailChange() {
    if (!user.value.pending_email || isEmailChangeCancelling.value) return
    if (!confirmAction('Отменить смену email? Отправленные ранее ссылки подтверждения перестанут действовать.')) return

    isEmailChangeCancelling.value = true
    try {
      const response = await ProfileServices.cancelEmailChange()
      const result = response.data || {}
      if (result.status === 'error') {
        notify.error(result.error?.message || 'Не удалось отменить смену email')
        return
      }

      user.value = {
        ...user.value,
        pending_email: null,
      }
      closeEmailChange()
      notify.success(result.message || 'Смена email отменена')
    } catch (error) {
      notify.error(
        error.response?.data?.error?.message ||
        'Не удалось отменить смену email'
      )
    } finally {
      isEmailChangeCancelling.value = false
    }
  }

  async function requestEmailChange() {
    const email = emailChangeValue.value.trim().toLowerCase()
    if (!email || email.length > 254 || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      notify.error('Укажите корректный email')
      return
    }

    isEmailChangeSaving.value = true
    try {
      const response = await ProfileServices.requestEmailChange(email)
      const result = response.data || {}
      if (result.status === 'error') {
        notify.error(result.error?.message || 'Не удалось запросить смену email')
        return
      }

      user.value = {
        ...user.value,
        pending_email: result.pending_email || email,
      }
      notify.success(
        result.message ||
        'Письмо подтверждения поставлено в очередь. Текущий email действует до подтверждения нового адреса.'
      )
      closeEmailChange()
    } catch (error) {
      notify.error(
        error.response?.data?.error?.message ||
        'Не удалось запросить смену email'
      )
    } finally {
      isEmailChangeSaving.value = false
    }
  }

  return {
    user, profileForm, isSavingProfile, isEmailChangeSaving, isEmailChangeCancelling, showEmailChange, emailChangeValue, syncProfileForm, saveProfile, openEmailChange, closeEmailChange, cancelPendingEmailChange, requestEmailChange,
  }
}
