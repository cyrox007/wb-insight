import assert from 'node:assert/strict'
import { expect } from 'playwright/test'

const token = 'users-browser-fixture'
const actor = { id: 'admin-fixture', full_name: 'Тестовый администратор', email: 'admin@example.invalid', roles: ['admin'] }
const users = Array.from({ length: 26 }, (_, index) => {
    const number = String(index + 1).padStart(2, '0')
    return {
        id: 'user-fixture-' + number, full_name: 'Пользователь ' + number,
        email: 'user' + number + '@example.invalid', phone: null,
        entity_type: 'individual', roles: [{ role: 'user' }],
        is_active: index !== 25, email_verified_at: index === 25 ? null : '2026-09-01T00:00:00Z',
        created_at: '2026-09-' + number + 'T00:00:00Z',
    }
})

function listResponse(params) {
    const limit = Number(params.get('limit'))
    const offset = Number(params.get('offset'))
    const sort = params.get('sort_by')
    const order = params.get('sort_order')
    if (![25, 50, 100, 200].includes(limit) || !Number.isInteger(offset) || offset < 0 ||
        !['created_at', 'email'].includes(sort) || !['asc', 'desc'].includes(order)) return null
    const search = params.get('search') || ''
    const active = params.get('active')
    const filtered = users.filter(user =>
        (!search || [user.full_name, user.email].some(value => value.toLowerCase().includes(search.toLowerCase()))) &&
        (active === null || String(user.is_active) === active))
    filtered.sort((a, b) => a[sort].localeCompare(b[sort]) * (order === 'asc' ? 1 : -1))
    return { status: 'success', user_list: filtered.slice(offset, offset + limit), total: filtered.length, limit, offset }
}

function fixtureResponse(method, path, authorization, params) {
    if (method === 'POST' && path === '/api/auth/refresh') return { access_token: token, user: actor }
    if (method !== 'GET' || authorization !== 'Bearer ' + token) return null
    if (path === '/api/control-panel/') return {
        status: 'success', user_count: users.length, permissions: ['control_panel:access', 'users:read'],
    }
    if (path === '/api/control-panel/users/') return listResponse(params)
    return null
}

export async function checkUsers(browser, origin, width, capture = null) {
    const context = await browser.newContext({
        viewport: { width, height: 900 }, reducedMotion: 'reduce', serviceWorkers: 'block',
    })
    let releaseInitial
    const initialMayFinish = new Promise(resolve => { releaseInitial = resolve })
    try {
        const observed = []
        const unexpected = []
        const pageErrors = []
        let first = true
        let failOnce = true
        await context.route('**/*', async route => {
            const req = route.request()
            const url = new URL(req.url())
            if (url.origin !== origin) return route.abort()
            if (!url.pathname.startsWith('/api/')) return route.continue()
            const method = req.method()
            const payload = fixtureResponse(method, url.pathname, req.headers().authorization, url.searchParams)
            observed.push({ method, path: url.pathname, params: Object.fromEntries(url.searchParams) })
            if (!payload) {
                unexpected.push(method + ' ' + url.pathname)
                return route.fulfill({ status: 501, json: { status: 'error' } })
            }
            if (url.pathname === '/api/control-panel/users/') {
                if (first) {
                    first = false
                    await initialMayFinish
                }
                if (url.searchParams.get('search') === 'ошибка' && failOnce) {
                    failOnce = false
                    return route.fulfill({ status: 503, json: { status: 'error', error: { message: 'Тестовый сбой списка' } } })
                }
            }
            return route.fulfill({ json: payload })
        })

        const page = await context.newPage()
        if (capture) await page.clock.setFixedTime(new Date('2026-12-15T12:00:00Z'))
        page.on('pageerror', error => pageErrors.push(error.message))
        await page.goto(origin + '/control-panel/users')
        const view = page.locator('.cp-page').filter({ has: page.getByRole('heading', { name: 'Пользователи', exact: true }) })
        await expect(view.getByText('Загружаем пользователей…', { exact: true })).toBeVisible()
        releaseInitial()
        const rows = view.locator('.users-table tbody tr')
        const count = view.locator('.cp-table__count')
        const meta = view.locator('.user-pagination__meta')
        const next = view.getByRole('button', { name: 'Дальше', exact: true })
        const back = view.getByRole('button', { name: 'Назад', exact: true })
        const search = view.getByRole('searchbox')
        const reset = view.getByRole('button', { name: 'Сбросить', exact: true })
        const emailSort = view.locator('.sort-button').filter({ hasText: 'Email' })
        const request = expected => expect.poll(() => observed.some(entry =>
            entry.path === '/api/control-panel/users/' &&
            Object.entries(expected).every(([key, value]) => entry.params[key] === String(value)))).toBe(true)
        await expect(rows).toHaveCount(26)
        await expect(rows.first()).toContainText('user26@example.invalid')
        await expect(count).toHaveText('1–26 из 26')
        await expect(back).toBeDisabled()
        await expect(next).toBeDisabled()
        await request({ limit: 50, offset: 0, sort_by: 'created_at', sort_order: 'desc' })
        if (capture) await capture(page, 'users', width, view)

        await view.locator('.user-page-size select').selectOption('25')
        await expect(rows).toHaveCount(25)
        await expect(meta).toHaveText('Страница 1 из 2')
        await expect(next).toBeEnabled()
        await request({ limit: 25, offset: 0 })
        await next.press('Enter')
        await expect(rows).toHaveCount(1)
        await expect(rows.first()).toContainText('user01@example.invalid')
        await expect(count).toHaveText('26–26 из 26')
        await expect(meta).toHaveText('Страница 2 из 2')
        await expect(next).toBeDisabled()
        await request({ limit: 25, offset: 25 })
        await back.press('Enter')
        await expect(rows).toHaveCount(25)
        await expect(meta).toHaveText('Страница 1 из 2')

        await emailSort.press('Enter')
        await expect(emailSort).toContainText('↑')
        await expect(rows.first()).toContainText('user01@example.invalid')
        await request({ sort_by: 'email', sort_order: 'asc', offset: 0 })
        await emailSort.press('Enter')
        await expect(emailSort).toContainText('↓')
        await expect(rows.first()).toContainText('user26@example.invalid')
        await request({ sort_by: 'email', sort_order: 'desc', offset: 0 })

        await expect(next).toBeEnabled()
        await next.press('Enter')
        await expect(meta).toHaveText('Страница 2 из 2')
        await search.fill('  user26  ')
        await expect(rows).toHaveCount(1)
        await expect(rows.first()).toContainText('user26@example.invalid')
        await expect(count).toHaveText('1–1 из 1')
        await expect(meta).toHaveText('Страница 1 из 1')
        await request({ search: 'user26', offset: 0 })
        const activity = view.locator('label.cp-field-label').filter({
            has: page.locator('span').filter({ hasText: /^Активность$/ }),
        }).locator('select')
        await expect(activity).toHaveCount(1)
        await activity.selectOption('true')
        await expect(view.getByText('По выбранным условиям пользователей не найдено.')).toBeVisible()
        await request({ search: 'user26', active: 'true', offset: 0 })
        await reset.click()
        await expect(search).toHaveValue('')
        await expect(rows).toHaveCount(25)
        await expect(count).toHaveText('1–25 из 26')
        assert.equal(observed.filter(entry => entry.path === '/api/control-panel/users/').at(-1).params.active, undefined)
        assert.equal(observed.filter(entry => entry.path === '/api/control-panel/users/').at(-1).params.search, undefined)

        await search.fill('ошибка')
        await expect(view.getByRole('alert')).toContainText('Тестовый сбой списка')
        await view.getByRole('button', { name: 'Повторить', exact: true }).click()
        await expect(view.getByText('По выбранным условиям пользователей не найдено.')).toBeVisible()
        await expect(view.getByRole('alert')).toHaveCount(0)
        assert.equal(observed.filter(entry => entry.path === '/api/control-panel/users/' &&
            entry.params.search === 'ошибка').length, 2)
        await reset.click()
        await expect(rows).toHaveCount(25)
        await expect(count).toHaveText('1–25 из 26')

        assert.deepEqual(observed.filter(entry => entry.method !== 'GET').map(entry => entry.method + ' ' + entry.path),
            ['POST /api/auth/refresh'])
        assert.deepEqual(unexpected, [])
        assert.deepEqual(pageErrors, [])
        console.log(width + 'px: список пользователей, загрузка, сортировка, фильтры, страницы и повтор после ошибки')
    } finally {
        releaseInitial()
        await context.close()
    }
}
