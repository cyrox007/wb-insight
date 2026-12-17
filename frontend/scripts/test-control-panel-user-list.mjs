import test from 'node:test'
import assert from 'node:assert/strict'
import { useControlPanelUserList } from '../src/composables/useControlPanelUserList.js'

function harness() {
  const calls = []
  const pending = new Map()
  let seq = 0
  let response = { data: { status: 'success', user_list: [], total: 0 } }
  const timers = {
    setTimeout(fn, delay) {
      assert.equal(delay, 300)
      pending.set(++seq, fn)
      return seq
    },
    clearTimeout(id) { pending.delete(id) },
  }
  const CP_Users = { getUserList(params) {
    calls.push(params)
    return typeof response === 'function' ? response() : Promise.resolve(response)
  } }
  const list = useControlPanelUserList({ CP_Users, timers })
  return { ...list, calls, pending, setResponse(value) { response = value }, async flush() {
    const tasks = [...pending.values()]
    pending.clear()
    for (const fn of tasks) await fn()
  } }
}

const ok = (users, total, extra = {}) => ({ data: { status: 'success', user_list: users, total, ...extra } })

test('Параметры запроса, нормализация фильтров и независимость экземпляров', async () => {
  const a = harness()
  const b = harness()
  await a.loadUsers()
  assert.deepEqual(a.calls[0], { limit: 50, offset: 0, sort_by: 'created_at', sort_order: 'desc' })
  Object.assign(a.filters, { search: '  тест  ', active: 'false', verified: 'true', staff: 'false', entity_type: 'legal_entity', role: 'manager' })
  await a.loadUsers()
  assert.deepEqual(a.calls[1], { limit: 50, offset: 0, sort_by: 'created_at', sort_order: 'desc', search: 'тест', active: false, verified: true, staff: false, entity_type: 'legal_entity', role: 'manager' })
  assert.equal(a.hasFilters.value, true)
  assert.equal(b.hasFilters.value, false)
  a.resetFilters()
  assert.equal(a.hasFilters.value, false)
})

test('Задержка фильтрации, сброс страницы и отмена таймера', async () => {
  const a = harness()
  a.offset.value = 100
  a.filters.search = 'первый'
  a.scheduleFilterReload()
  a.filters.search = 'второй'
  a.scheduleFilterReload()
  assert.equal(a.pending.size, 1)
  assert.equal(a.calls.length, 0)
  await a.flush()
  assert.equal(a.calls[0].search, 'второй')
  assert.equal(a.calls[0].offset, 0)
  a.scheduleFilterReload()
  a.cancelFilterReload()
  await a.flush()
  assert.equal(a.calls.length, 1)
})

test('Сортировка в обе стороны и отмена отложенного фильтра', async () => {
  const a = harness()
  a.offset.value = 50
  a.scheduleFilterReload()
  a.toggleSort('email')
  assert.equal(a.pending.size, 0)
  assert.equal(a.sortIndicator('email'), '↑')
  assert.equal(a.sortIndicator('created_at'), '↕')
  assert.deepEqual(a.calls[0], { limit: 50, offset: 0, sort_by: 'email', sort_order: 'asc' })
  await Promise.resolve()
  a.toggleSort('email')
  assert.equal(a.calls[1].sort_order, 'desc')
  await Promise.resolve()
  a.toggleSort('created_at')
  assert.equal(a.calls[2].sort_order, 'desc')
  assert.equal(a.sortIndicator('created_at'), '↓')
  await Promise.resolve()
})

test('Пагинация: границы, диапазон и параметры сервера', async () => {
  const a = harness()
  const rows = Array.from({ length: 10 }, (_, id) => ({ id }))
  a.setResponse(ok(rows, 21, { limit: 10, offset: 0 }))
  await a.loadUsers()
  assert.equal(a.pageCount.value, 3)
  assert.equal(a.visibleRange.value, '1–10 из 21')
  await a.previousPage()
  assert.equal(a.calls.length, 1)
  a.setResponse(ok(rows, 21))
  await a.nextPage()
  assert.equal(a.calls[1].offset, 10)
  assert.equal(a.currentPage.value, 2)
  assert.equal(a.visibleRange.value, '11–20 из 21')
  a.setResponse(ok([{ id: 20 }], 21))
  await a.nextPage()
  assert.equal(a.visibleRange.value, '21–21 из 21')
  assert.equal(a.canGoForward.value, false)
  await a.nextPage()
  assert.equal(a.calls.length, 3)
  a.setResponse(ok(rows, 21))
  await a.previousPage()
  assert.equal(a.calls[3].offset, 10)
})

test('Поздний ответ и поздняя ошибка не заменяют актуальные данные', async () => {
  const a = harness()
  let resolveOld, rejectOld
  a.setResponse(() => new Promise(resolve => { resolveOld = resolve }))
  const first = a.loadUsers()
  a.setResponse(ok([{ id: 'новый' }], 1))
  await a.loadUsers()
  resolveOld(ok([{ id: 'старый' }], 99))
  await first
  assert.deepEqual(a.users.value, [{ id: 'новый' }])
  assert.equal(a.total.value, 1)
  a.setResponse(() => new Promise((resolve, reject) => { rejectOld = reject }))
  const stale = a.loadUsers()
  a.setResponse(ok([{ id: 'последний' }], 1))
  await a.loadUsers()
  rejectOld(new Error('Устаревший запрос'))
  await stale
  assert.equal(a.loadError.value, '')
  assert.equal(a.isLoading.value, false)
  assert.deepEqual(a.users.value, [{ id: 'последний' }])
})

test('Ошибки API и повторная загрузка, блокировка страниц при загрузке', async () => {
  const a = harness()
  a.setResponse(ok([{ id: 1 }], 100))
  await a.loadUsers()
  let reject
  a.setResponse(() => new Promise((resolve, fail) => { reject = fail }))
  const loading = a.loadUsers()
  await a.nextPage()
  assert.equal(a.calls.length, 2)
  reject({ response: { data: { error: { message: 'Тестовый сбой' } } } })
  await loading
  assert.equal(a.loadError.value, 'Тестовый сбой')
  assert.deepEqual(a.users.value, [])
  assert.equal(a.total.value, 0)
  assert.equal(a.visibleRange.value, '0')
  a.setResponse({ data: { status: 'success', user_list: null } })
  await a.loadUsers()
  assert.equal(a.loadError.value, 'Не удалось загрузить список пользователей. Проверьте API панели управления.')
  a.setResponse(ok([{ id: 2 }], 1))
  await a.loadUsers()
  assert.equal(a.loadError.value, '')
  assert.equal(a.isLoading.value, false)
  assert.deepEqual(a.users.value, [{ id: 2 }])
})
