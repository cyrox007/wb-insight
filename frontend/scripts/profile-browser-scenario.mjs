import assert from 'node:assert/strict'
import { expect } from 'playwright/test'

const token = 'profile-browser-fixture'
const user = {
    id: 'seller-profile-fixture', full_name: 'Тестовый продавец', email: 'seller@example.invalid',
    phone: '+79991234567', roles: ['user'], entity_type: 'self_employed',
    tax_rate: 0.075, timezone: 'Europe/Moscow', pending_email: 'pending@example.invalid',
}
const account = { id: 'profile-account', marketplace: 'wildberries', connection_status: 'active', label: 'Тестовый кабинет' }
const profile = { status: 'success', user, tokens: [account], subscription: { tariff_name: 'Тестовый тариф', status: 'active' } }
const product = { nm_id: 123456789, seller_sku: 'TEST-SKU', product_name: 'Тестовый товар', has_cost: true, cost_price: 850, cost_effective_from: '2026-09-01' }
const expense = { id: 'expense-fixture', token_id: account.id, date: '2026-09-02', category: 'Тестовая упаковка', amount: 125, nm_id: null, description: 'Тестовый расход' }
const costPath = '/api/cost-prices/products'
const expensePath = '/api/dashboard/expenses/'
const validPeriod = params => /^\d{4}-\d{2}-\d{2}$/.test(params.start_date || '') &&
    /^\d{4}-\d{2}-\d{2}$/.test(params.end_date || '') && params.start_date <= params.end_date

function fixtureResponse(method, path, authorization, params) {
    if (method === 'POST' && path === '/api/auth/refresh') return { access_token: token, user }
    if (method !== 'GET' || authorization !== 'Bearer ' + token) return null
    if (path === '/api/dashboard/profile/') return profile
    if (path === costPath && validPeriod(params) && params.limit === '200' && params.offset === '0') {
        return { status: 'success', data: { items: [product], total: 1 } }
    }
    if (path === expensePath && validPeriod(params) && (!params.token_id || params.token_id === account.id)) {
        return { status: 'success', data: { items: [expense] } }
    }
    return null
}

export async function checkProfile(browser, origin, width, capture = null) {
    const context = await browser.newContext({
        viewport: { width, height: 900 }, reducedMotion: 'reduce', serviceWorkers: 'block',
    })
    let releaseProfile
    let releaseCosts
    const profileReady = new Promise(resolve => { releaseProfile = resolve })
    const costsReady = new Promise(resolve => { releaseCosts = resolve })
    try {
        const observed = []
        const unexpected = []
        const pageErrors = []
        let costRequests = 0
        await context.route('**/*', async route => {
            const req = route.request()
            const url = new URL(req.url())
            if (url.origin !== origin) return route.abort()
            if (!url.pathname.startsWith('/api/')) return route.continue()
            const method = req.method()
            const params = Object.fromEntries(url.searchParams)
            const payload = fixtureResponse(method, url.pathname, req.headers().authorization, params)
            observed.push({ method, path: url.pathname, params })
            if (!payload) {
                unexpected.push(method + ' ' + url.pathname)
                return route.fulfill({ status: 501, json: { status: 'error' } })
            }
            if (url.pathname === '/api/dashboard/profile/') await profileReady
            if (url.pathname === costPath) {
                costRequests++
                if (costRequests === 1) await costsReady
                if (costRequests === 2) return route.fulfill({
                    status: 503, json: { status: 'error', error: { message: 'Тестовый сбой себестоимости' } },
                })
                if (costRequests === 3) return route.fulfill({ json: { status: 'success', data: { items: [], total: 0 } } })
            }
            return route.fulfill({ json: payload })
        })

        const page = await context.newPage()
        if (capture) await page.clock.setFixedTime(new Date('2026-12-15T12:00:00Z'))
        page.on('pageerror', error => pageErrors.push(error.message))
        await page.goto(origin + '/dashboard/profile', { waitUntil: 'domcontentloaded' })
        const view = page.locator('.settings-page')
        const tabs = view.getByRole('navigation', { name: 'Разделы настроек' })
        const selectTab = async label => {
            const button = tabs.getByRole('button', { name: label, exact: true })
            await button.press('Enter')
            await expect(button).toHaveClass('active')
        }
        await expect(view.getByText('Загружаем настройки…', { exact: true })).toBeVisible()
        releaseProfile()
        await expect(view.getByRole('heading', { name: 'Профиль продавца', exact: true })).toBeVisible()
        await expect(tabs.getByRole('button')).toHaveCount(4)
        const form = view.locator('form.form-grid')
        const name = form.locator('input[autocomplete=name]')
        const tax = form.locator('input[type=number]')
        const timezone = form.locator('select')
        await expect(name).toHaveValue(user.full_name)
        await expect(tax).toHaveValue('7.5')
        await expect(timezone).toHaveValue(user.timezone)
        await expect(view.getByText('Самозанятый', { exact: true })).toBeVisible()
        await expect(view.getByText(user.email, { exact: true })).toBeVisible()
        await expect(view.getByText('Ожидает подтверждения: ' + user.pending_email)).toBeVisible()
        await expect(view.getByText(user.phone, { exact: true })).toBeVisible()
        if (capture) await capture(page, 'profile', width, view)

        await name.fill('Несохранённое имя')
        await tax.fill('8.25')
        await timezone.selectOption('UTC')
        await view.getByRole('button', { name: 'Изменить или отправить снова', exact: true }).click()
        const email = view.getByPlaceholder('Новый email')
        await expect(email).toHaveValue(user.pending_email)
        await email.fill('не email')
        await view.getByRole('button', { name: 'Отправить подтверждение', exact: true }).click()
        await expect(page.locator('.notification.error')).toContainText('Укажите корректный email')
        await view.getByRole('button', { name: 'Отмена', exact: true }).click()
        await expect(email).toHaveCount(0)

        await selectTab('Кабинеты WB')
        await expect(view.getByRole('heading', { name: 'Кабинеты Wildberries' })).toBeVisible()
        const connection = view.locator('.connection-row')
        await expect(connection).toHaveCount(1)
        await expect(connection).toContainText(account.label)
        await expect(connection.locator('.connection-status')).toHaveText('Активен')
        if (capture) await capture(page, 'profile-connections', width, view)
        await selectTab('Профиль и налог')
        await expect(name).toHaveValue('Несохранённое имя')
        await expect(tax).toHaveValue('8.25')
        await expect(timezone).toHaveValue('UTC')

        await selectTab('Себестоимость')
        await expect(view.getByText('Загружаем товары…')).toBeVisible()
        releaseCosts()
        const costRow = view.locator('tbody tr')
        await expect(costRow).toHaveCount(1)
        await expect(costRow).toContainText(product.product_name)
        await expect(costRow).toContainText('850 ₽')
        if (capture) await capture(page, 'profile-costs', width, view)
        await costRow.getByRole('button', { name: 'Изменить', exact: true }).click()
        await expect(view.getByPlaceholder('123456789')).toHaveValue(String(product.nm_id))
        await expect(view.getByPlaceholder('850')).toHaveValue(String(product.cost_price))
        await view.getByRole('button', { name: 'Очистить', exact: true }).click()
        await expect(view.getByPlaceholder('123456789')).toHaveValue('')
        const refresh = view.getByRole('button', { name: 'Обновить', exact: true })
        await refresh.click()
        await expect(page.locator('.notification.error').filter({ hasText: 'Тестовый сбой себестоимости' })).toBeVisible()
        await expect(costRow).toContainText(product.product_name)
        await expect(refresh).toBeEnabled()
        await refresh.click()
        await expect(view.getByText('Товары пока не найдены.', { exact: true })).toBeVisible()
        assert.equal(costRequests, 3)

        await selectTab('Прочие расходы')
        await expect(view.getByRole('heading', { name: 'Учтённые расходы · 125 ₽', exact: true })).toBeVisible()
        await expect(view.locator('tbody tr')).toContainText(expense.category)
        await expect(view.locator('.expense-form select')).toHaveValue(account.id)
        if (capture) await capture(page, 'profile-expenses', width, view)
        const filters = view.locator('.expense-filters')
        await filters.locator('select').selectOption(account.id)
        await filters.locator('input[type=date]').nth(0).fill('2026-09-01')
        await filters.locator('input[type=date]').nth(1).fill('2026-09-07')
        await filters.getByRole('button', { name: 'Показать', exact: true }).click()
        await expect.poll(() => observed.some(entry => entry.path === expensePath &&
            entry.params.start_date === '2026-09-01' && entry.params.end_date === '2026-09-07' &&
            entry.params.token_id === account.id)).toBe(true)
        await expect(view.locator('tbody tr')).toContainText(expense.category)

        await page.goto(origin + '/dashboard/profile?tab=expenses')
        await expect(tabs.getByRole('button', { name: 'Прочие расходы', exact: true })).toHaveClass('active')
        await expect(view.locator('tbody tr')).toContainText(expense.category)
        await selectTab('Профиль и налог')
        await expect(name).toHaveValue(user.full_name)
        await expect(tax).toHaveValue('7.5')
        await expect(timezone).toHaveValue(user.timezone)

        assert.deepEqual(observed.filter(entry => entry.method !== 'GET').map(entry => entry.method + ' ' + entry.path),
            ['POST /api/auth/refresh', 'POST /api/auth/refresh'])
        assert.deepEqual(unexpected, [])
        assert.deepEqual(pageErrors, [])
        const storage = await page.evaluate(() => [localStorage, sessionStorage].flatMap(s => Object.values(s)))
        assert.equal(storage.some(value => value.includes(token)), false)
        console.log(width + 'px: профиль, четыре вкладки, прямая ссылка, ошибки загрузки и отсутствие записей')
    } finally {
        releaseProfile()
        releaseCosts()
        await context.close()
    }
}
