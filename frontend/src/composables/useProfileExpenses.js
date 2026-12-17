import { computed, reactive, ref } from 'vue'

// Доступные кабинеты передаются из профиля; состояние не хранится глобально.
export function useProfileExpenses({ SellerInputsService, notify, inputDate, money, availableTokens }) {
  const expenses = ref([])
  const isExpensesLoading = ref(false)
  const isExpenseSaving = ref(false)
  const expenseFilterTokenId = ref('')
  const expensePeriodStart = ref('')
  const expensePeriodEnd = ref('')
  const editingExpenseId = ref(null)
  const expenseForm = reactive({
    token_id: '',
    date: '',
    category: '',
    amount: '',
    nm_id: '',
    description: '',
  })

  const totalExpenses = computed(() => expenses.value.reduce(
    (sum, item) => sum + Number(item.amount || 0),
    0,
  ))

  function resetExpenseForm() {
    editingExpenseId.value = null
    expenseForm.token_id = availableTokens.value[0]?.id || ''
    expenseForm.date = inputDate(new Date())
    expenseForm.category = ''
    expenseForm.amount = ''
    expenseForm.nm_id = ''
    expenseForm.description = ''
  }

  async function loadExpenses() {
    isExpensesLoading.value = true
    try {
      const params = {
        start_date: expensePeriodStart.value,
        end_date: expensePeriodEnd.value,
      }
      if (expenseFilterTokenId.value) params.token_id = expenseFilterTokenId.value

      const response = await SellerInputsService.getExpenses(params)
      const result = response.data
      if (result.status === 'error') throw new Error(result.error?.message || 'Не удалось загрузить расходы')
      expenses.value = result.data?.items || []
    } catch (error) {
      notify.error(error.response?.data?.error?.message || error.message || 'Не удалось загрузить расходы')
    } finally {
      isExpensesLoading.value = false
    }
  }

  function editExpense(item) {
    editingExpenseId.value = item.id
    expenseForm.token_id = item.token_id
    expenseForm.date = item.date
    expenseForm.category = item.category
    expenseForm.amount = item.amount
    expenseForm.nm_id = item.nm_id || ''
    expenseForm.description = item.description || ''
    document.querySelector('.expense-form')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  async function saveExpense() {
    const amount = Number(expenseForm.amount)
    if (!expenseForm.token_id) {
      notify.error('Выберите кабинет Wildberries')
      return
    }
    if (!expenseForm.date || !expenseForm.category.trim()) {
      notify.error('Укажите дату и категорию расхода')
      return
    }
    if (!Number.isFinite(amount) || amount <= 0) {
      notify.error('Сумма расхода должна быть больше нуля')
      return
    }

    const nmId = expenseForm.nm_id === '' ? null : Number(expenseForm.nm_id)
    if (nmId !== null && (!Number.isInteger(nmId) || nmId <= 0)) {
      notify.error('nmId должен быть положительным числом')
      return
    }

    const payload = {
      token_id: expenseForm.token_id,
      date: expenseForm.date,
      category: expenseForm.category.trim(),
      amount,
      currency: 'RUB',
      nm_id: nmId,
      description: expenseForm.description.trim() || null,
    }

    isExpenseSaving.value = true
    try {
      const response = editingExpenseId.value
        ? await SellerInputsService.updateExpense(editingExpenseId.value, payload)
        : await SellerInputsService.createExpense(payload)
      if (response.data.status === 'error') {
        notify.error(response.data.error?.message || 'Не удалось сохранить расход')
        return
      }
      notify.success(editingExpenseId.value ? 'Расход обновлён' : 'Расход добавлен')
      resetExpenseForm()
      await loadExpenses()
    } catch (error) {
      notify.error(error.response?.data?.error?.message || 'Не удалось сохранить расход')
    } finally {
      isExpenseSaving.value = false
    }
  }

  async function deleteExpense(item) {
    if (!confirm(`Удалить расход «${item.category}» на ${money(item.amount)}?`)) return
    try {
      const response = await SellerInputsService.deleteExpense(item.id)
      if (response.data.status === 'error') {
        notify.error(response.data.error?.message || 'Не удалось удалить расход')
        return
      }
      if (editingExpenseId.value === item.id) resetExpenseForm()
      notify.success('Расход удалён')
      await loadExpenses()
    } catch (error) {
      notify.error(error.response?.data?.error?.message || 'Не удалось удалить расход')
    }
  }

  return {
    expenses, isExpensesLoading, isExpenseSaving, expenseFilterTokenId, expensePeriodStart, expensePeriodEnd, editingExpenseId, expenseForm, totalExpenses, resetExpenseForm, loadExpenses, editExpense, saveExpense, deleteExpense,
  }
}
