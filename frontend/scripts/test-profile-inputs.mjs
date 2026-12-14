import test from 'node:test'
import assert from 'node:assert/strict'
import { ref } from 'vue'
import { useProfileCosts } from '../src/composables/useProfileCosts.js'
import { useProfileExpenses } from '../src/composables/useProfileExpenses.js'
import { useProfileSettings } from '../src/composables/useProfileSettings.js'
import { useProfileConnections } from '../src/composables/useProfileConnections.js'

const ok = (data = {}) => ({ data: { status: 'success', data } })
const inputDate = () => '2026-11-22'
const money = String

function harness() {
  const calls = []
  const notices = []
  const notify = {
    error: message => notices.push(['error', message]),
    success: message => notices.push(['success', message]),
  }
  const SellerInputsService = Object.fromEntries(
    ['getCostProducts', 'saveCostPrices', 'uploadCostPrices', 'deleteCostPrice',
      'getExpenses', 'createExpense', 'updateExpense', 'deleteExpense'].map(name =>
      [name, async (...args) => { calls.push([name, ...args]); return ok({ items: [], uploaded_count: 1 }) }]),
  )
  return { calls, notices, notify, SellerInputsService, inputDate, money, availableTokens: ref([{ id: 'cabinet-1' }]) }
}

test('Себестоимость: нулевая цена, историческая дата, загрузка CSV и изоляция экземпляров', async () => {
  const h = harness()
  const a = useProfileCosts(h)
  const b = useProfileCosts(h)
  a.resetCostForm()
  await a.saveCost()
  assert.equal(h.calls.length, 0)
  assert.equal(h.notices[0][0], 'error')
  Object.assign(a.costForm, { nm_id: '123', cost_price: '0', effective_from: '2026-09-01', comment: 'Партия' })
  await a.saveCost()
  assert.deepEqual(h.calls[0], ['saveCostPrices', [{
    nm_id: 123, seller_sku: null, product_name: null, cost_price: 0,
    effective_from: '2026-09-01', comment: 'Партия', currency: 'RUB',
  }]])
  assert.equal(a.costForm.nm_id, '')
  assert.equal(b.costForm.effective_from, '')
  assert.equal(a.isCostSaving.value, false)
  const file = { name: 'cost.csv' }
  const event = { target: { files: [file], value: 'cost.csv' } }
  await a.uploadCosts(event)
  assert.ok(h.calls.some(([name, value]) => name === 'uploadCostPrices' && value === file))
  assert.equal(event.target.value, '')
})

test('Расходы: кабинет, фильтрация, создание и обновление без потери привязки', async () => {
  const h = harness()
  const a = useProfileExpenses(h)
  a.resetExpenseForm()
  assert.equal(a.expenseForm.token_id, 'cabinet-1')
  await a.saveExpense()
  assert.equal(h.calls.length, 0)
  Object.assign(a.expenseForm, { amount: '50.25', category: ' Упаковка ', nm_id: '', description: ' ' })
  await a.saveExpense()
  assert.deepEqual(h.calls[0], ['createExpense', {
    token_id: 'cabinet-1', date: inputDate(), category: 'Упаковка',
    amount: 50.25, currency: 'RUB', nm_id: null, description: null,
  }])
  a.editingExpenseId.value = 'expense-1'
  Object.assign(a.expenseForm, { amount: '12', category: 'Доставка', nm_id: '123' })
  await a.saveExpense()
  assert.ok(h.calls.some(([name, id, payload]) =>
    name === 'updateExpense' && id === 'expense-1' && payload.nm_id === 123))
  assert.equal(a.editingExpenseId.value, null)
  a.expenseFilterTokenId.value = 'cabinet-1'
  a.expensePeriodStart.value = '2026-11-01'
  a.expensePeriodEnd.value = inputDate()
  await a.loadExpenses()
  assert.deepEqual(h.calls.at(-1), ['getExpenses', {
    start_date: '2026-11-01', end_date: inputDate(), token_id: 'cabinet-1',
  }])
  a.expenses.value = [{ amount: '12.25' }, { amount: 1 }]
  assert.equal(a.totalExpenses.value, 13.25)
  assert.equal(a.isExpenseSaving.value, false)
})

test('Ошибки API: формы сохраняются, индикаторы сбрасываются', async () => {
  const h = harness()
  h.SellerInputsService.saveCostPrices = async () => { throw new Error('Сбой') }
  h.SellerInputsService.createExpense = async () => ({ data: { status: 'error', error: { message: 'Отказ' } } })
  const a = useProfileCosts(h)
  Object.assign(a.costForm, { nm_id: '123', cost_price: '20', effective_from: inputDate() })
  await a.saveCost()
  assert.equal(a.costForm.cost_price, '20')
  assert.equal(a.isCostSaving.value, false)
  const b = useProfileExpenses(h)
  b.resetExpenseForm()
  Object.assign(b.expenseForm, { category: 'Упаковка', amount: '20' })
  await b.saveExpense()
  assert.equal(b.expenseForm.amount, '20')
  assert.equal(b.isExpenseSaving.value, false)
  assert.equal(h.notices.filter(([kind]) => kind === 'error').length, 2)
})

function settingsHarness() {
  const calls = []
  const notices = []
  const storage = new Map([['user', JSON.stringify({ id: 'user-1', roles: ['user'] })]])
  const isStaff = ref(false)
  const ProfileServices = {
    updateProfile: async payload => {
      calls.push(['profile', payload])
      return { data: { status: 'success', user: { ...payload, id: 'user-1' } } }
    },
    requestEmailChange: async email => {
      calls.push(['email', email])
      return { data: { status: 'success', pending_email: email } }
    },
    cancelEmailChange: async () => {
      calls.push(['cancel-email'])
      return ok()
    },
  }
  return {
    calls, notices, ProfileServices, isStaff,
    authStore: { login: user => calls.push(['login', user]) },
    notify: {
      error: message => notices.push(['error', message]),
      success: message => notices.push(['success', message]),
    },
    getStorage: () => ({ getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) }),
    confirmAction: () => true,
    storage,
  }
}

test('Персональные настройки: налог 0%, валидация и отсутствие налога у сотрудника', async () => {
  const h = settingsHarness()
  const a = useProfileSettings(h)
  const b = useProfileSettings(h)
  a.user.value = { full_name: 'Продавец', tax_rate: 0, timezone: 'UTC' }
  a.syncProfileForm()
  assert.equal(a.profileForm.tax_percent, 0)
  assert.equal(b.profileForm.full_name, '')
  a.profileForm.tax_percent = ''
  await a.saveProfile()
  assert.equal(h.calls.length, 0)
  a.profileForm.tax_percent = 0
  await a.saveProfile()
  assert.deepEqual(h.calls[0], ['profile', { full_name: 'Продавец', timezone: 'UTC', tax_rate: 0 }])
  assert.deepEqual(JSON.parse(h.storage.get('user')).roles, ['user'])
  h.isStaff.value = true
  a.profileForm.tax_percent = 101
  await a.saveProfile()
  assert.deepEqual(h.calls[2], ['profile', { full_name: 'Продавец', timezone: 'UTC' }])
  assert.equal(a.isSavingProfile.value, false)
})

test('Email: подтверждение нового адреса, отмена и ошибка без потери действующего адреса', async () => {
  const h = settingsHarness()
  const a = useProfileSettings(h)
  a.user.value = { email: 'old@example.invalid', pending_email: null }
  a.openEmailChange()
  a.emailChangeValue.value = 'не адрес'
  await a.requestEmailChange()
  assert.equal(h.calls.length, 0)
  a.emailChangeValue.value = ' NEW@EXAMPLE.INVALID '
  await a.requestEmailChange()
  assert.deepEqual(h.calls[0], ['email', 'new@example.invalid'])
  assert.equal(a.user.value.email, 'old@example.invalid')
  assert.equal(a.user.value.pending_email, 'new@example.invalid')
  assert.equal(a.showEmailChange.value, false)
  h.ProfileServices.cancelEmailChange = async () => { throw new Error('Сбой') }
  await a.cancelPendingEmailChange()
  assert.equal(a.user.value.pending_email, 'new@example.invalid')
  assert.equal(a.isEmailChangeCancelling.value, false)
  h.ProfileServices.cancelEmailChange = async () => ok()
  await a.cancelPendingEmailChange()
  assert.equal(a.user.value.pending_email, null)
  assert.equal(a.user.value.email, 'old@example.invalid')
})

function connectionsHarness() {
  const calls = []
  const notices = []
  return {
    calls, notices, user: ref({ id: 'user-1' }), tokens: ref([{ id: 'cabinet-1' }, { id: 'cabinet-2' }]),
    notify: Object.fromEntries(['error', 'info', 'success'].map(kind =>
      [kind, message => notices.push([kind, message])])),
    ProfileServices: {
      checkTokenPermission: async id => { calls.push(['permission', id]); return ok() },
      check_user_token: async id => { calls.push(['check', id]); return ok({ valid: true }) },
      delete_user_token: async id => { calls.push(['delete', id]); return ok() },
    },
    loadProfile: async () => calls.push(['profile']),
    refreshDashboardAccounts: async options => calls.push(['refresh', options]),
    onTokenDeleted: id => calls.push(['reset-expense', id]),
    confirmAction: () => true,
  }
}

test('Подключения: тарифный лимит, добавление и обновление списка кабинетов', async () => {
  const h = connectionsHarness()
  const a = useProfileConnections(h)
  const b = useProfileConnections(h)
  h.ProfileServices.checkTokenPermission = async () => {
    throw { response: { status: 403, data: { error: { code: 'TOKEN_LIMIT_EXCEEDED', message: 'Лимит' } } } }
  }
  await a.openAddTokenModal()
  assert.equal(a.showTariffModal.value, true)
  assert.equal(a.showAddTokenModal.value, false)
  assert.equal(b.showTariffModal.value, false)
  assert.equal(a.addBtnLoading.value, false)
  h.ProfileServices.checkTokenPermission = async id => { h.calls.push(['permission', id]); return ok() }
  await a.openAddTokenModal()
  assert.equal(a.showAddTokenModal.value, true)
  await a.handleTokenAdded()
  assert.deepEqual(h.calls, [['permission', 'user-1'], ['profile'], ['refresh', { force: true }]])
  assert.equal(a.showAddTokenModal.value, false)
})

test('Подключения: параллельная проверка блокируется, удаление обновляет расходы и кэш', async () => {
  const h = connectionsHarness()
  const a = useProfileConnections(h)
  let finish
  h.ProfileServices.check_user_token = async id => {
    h.calls.push(['check', id])
    return new Promise(resolve => { finish = resolve })
  }
  const pending = a.checkToken('cabinet-1')
  await a.checkToken('cabinet-2')
  assert.deepEqual(h.calls, [['check', 'cabinet-1']])
  finish(ok({ valid: false }))
  await pending
  assert.equal(a.checkingTokenId.value, '')
  assert.equal(h.notices[0][0], 'info')
  await a.deleteToken('cabinet-1')
  assert.deepEqual(h.tokens.value, [{ id: 'cabinet-2' }])
  assert.deepEqual(h.calls.slice(-3), [['delete', 'cabinet-1'], ['reset-expense', 'cabinet-1'], ['refresh', { force: true }]])
  h.ProfileServices.delete_user_token = async () => ({ data: { status: 'error' } })
  await a.deleteToken('cabinet-2')
  assert.deepEqual(h.tokens.value, [{ id: 'cabinet-2' }])
})
