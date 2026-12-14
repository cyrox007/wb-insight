import { ref } from 'vue'

// Профиль передаёт общий список кабинетов и координирует обновление зависимых данных.
export function useProfileConnections({
  ProfileServices, notify, user, tokens, loadProfile, refreshDashboardAccounts, onTokenDeleted,
  confirmAction = message => confirm(message),
}) {
  const addBtnLoading = ref(false)
  const checkingTokenId = ref('')
  const showAddTokenModal = ref(false)
  const showTariffModal = ref(false)

  async function openAddTokenModal() {
    addBtnLoading.value = true
    try {
      const response = await ProfileServices.checkTokenPermission(user.value.id)
      if (response.data.status === 'error') {
        notify.error(response.data.error?.message || 'Достигнут лимит кабинетов')
        return
      }
      showAddTokenModal.value = true
    } catch (error) {
      const status = error.response?.status
      const code = error.response?.data?.error?.code
      const message = error.response?.data?.error?.message || 'Не удалось проверить лимит кабинетов'

      if (status === 403 && (code === 'TOKEN_LIMIT_EXCEEDED' || code === 'TARIFF_LIMIT_EXCEEDED')) {
        notify.info(message)
        showTariffModal.value = true
        return
      }

      notify.error(message)
    } finally {
      addBtnLoading.value = false
    }
  }

  async function handleTokenAdded() {
    await Promise.all([
      loadProfile(),
      refreshDashboardAccounts({ force: true }),
    ])
    showAddTokenModal.value = false
  }

  async function checkToken(id) {
    if (checkingTokenId.value) return

    checkingTokenId.value = id
    try {
      const response = await ProfileServices.check_user_token(id)
      const result = response.data || {}
      if (result.status === 'error') {
        notify.error(result.error?.message || 'Не удалось проверить подключение Wildberries')
        return
      }

      if (result.data?.valid === false) {
        notify.info(result.message || 'Подключение Wildberries требует замены')
      } else {
        notify.success(result.message || 'Подключение Wildberries активно')
      }
    } catch (error) {
      notify.error(
        error.response?.data?.error?.message ||
        'Не удалось проверить подключение Wildberries'
      )
    } finally {
      await Promise.all([
        loadProfile(),
        refreshDashboardAccounts({ force: true }),
      ])
      checkingTokenId.value = ''
    }
  }

  async function deleteToken(id) {
    if (!confirmAction('Удалить подключение Wildberries? Это действие нельзя отменить.')) return
    try {
      const response = await ProfileServices.delete_user_token(id)
      if (response.data.status === 'error') {
        notify.error(response.data.error?.message || 'Не удалось удалить подключение')
        return
      }
      tokens.value = tokens.value.filter(token => token.id !== id)
      onTokenDeleted(id)
      await refreshDashboardAccounts({ force: true })
      notify.success('Подключение удалено')
    } catch (error) {
      notify.error(error.response?.data?.error?.message || 'Не удалось удалить подключение')
    }
  }

  return {
    addBtnLoading, checkingTokenId, showAddTokenModal, showTariffModal, openAddTokenModal, handleTokenAdded, checkToken, deleteToken,
  }
}
