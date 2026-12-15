import assert from 'node:assert/strict'
import { expect } from 'playwright/test'

const token = 'seller-browser-fixture'
const user = { id: 'seller-fixture', full_name: 'Тестовый продавец', email: 'seller@example.invalid', roles: ['user'] }
const profile = {
    user,
    tokens: [{ id: 'account-fixture', marketplace: 'wildberries', connection_status: 'active', label: 'Тестовый кабинет' }],
}
const sync = { complete: true, is_syncing: false, ready_entities: 10, total_entities: 10, entities: [] }
const selectedPeriod = { start_date: '2026-09-01', end_date: '2026-09-07' }
const firstStats = {
    ordered_amount: { value: 100, change_percent: 5 }, ordered_units: { value: 2 },
    revenue: { value: 80, change_percent: -2 }, sold_units: { value: 1 },
    profit: { value: -10, change_percent: 0, complete: false, cost_coverage_percent: 50, missing_cost_operations: 1 },
    to_pay: { value: 50 }, buyout_rate: { value: 50 }, avg_price: { value: 50 },
}
const secondStats = {
    ordered_amount: { value: 0, change_percent: 0 }, ordered_units: { value: 0 },
    revenue: { value: null }, profit: { value: 0, complete: true },
    to_pay: { value: null }, buyout_rate: { value: 0 }, avg_price: { value: null },
}
const samePeriod = (a, b) => a.start_date === b.start_date && a.end_date === b.end_date

function fixtureResponse(method, path, authorization, period) {
    if (method === 'POST' && path === '/api/auth/refresh') {
        return { access_token: token, user }
    }
    if (method !== 'GET' || authorization !== 'Bearer ' + token) return null
    if (path === '/api/dashboard/profile/') return { status: 'success', ...profile }
    if (path === '/api/dashboard/sync-status') return { status: 'success', sync_status: sync }
    if (path === '/api/cost-prices/products') return { status: 'success', data: { total: 1, items: [] } }
    if (path === '/api/dashboard/') return {
        status: 'success', stats: samePeriod(period, selectedPeriod) ? secondStats : firstStats,
        sync_status: sync, is_synced: true, is_syncing: false, initial_sync: false,
    }
    if (path === '/api/dashboard/charts') return {
        status: 'success', chartData: [], warehouseData: [], categoryData: [], abcAnalysis: [],
    }
    return null
}

async function checkKpis(page, expected) {
    const cards = page.locator('.kpi-grid .kpi-card')
    await expect(cards).toHaveCount(expected.length)
    for (const [index, [label, value, change, tone]] of expected.entries()) {
        const card = cards.nth(index)
        await expect(card).toBeVisible()
        await expect(card.locator('.kpi-card__topline > span').first()).toHaveText(label)
        await expect(card.locator('.kpi-card__value')).toHaveText(value)
        const badge = card.locator('.change-badge')
        if (change === null) {
            await expect(badge).toHaveCount(0)
            continue
        }
        await expect(badge).toHaveText(change)
        await expect(badge).toHaveClass('change-badge change-badge--' + tone)
    }
}

export async function checkSeller(browser, origin, width, capture = null) {
    const context = await browser.newContext({
        viewport: { width, height: 900 }, reducedMotion: 'reduce', serviceWorkers: 'block',
    })
    try {
        const unexpected = []
        const observed = []
        const pageErrors = []
        await context.route('**/*', async route => {
            const req = route.request()
            const url = new URL(req.url())
            if (url.origin !== origin) return route.abort()
            if (!url.pathname.startsWith('/api/')) return route.continue()
            const period = {
                start_date: url.searchParams.get('start_date'),
                end_date: url.searchParams.get('end_date'),
            }
            const method = req.method()
            const payload = fixtureResponse(method, url.pathname, req.headers().authorization, period)
            observed.push({ method, path: url.pathname, period })
            if (!payload) {
                unexpected.push(method + ' ' + url.pathname)
                return route.fulfill({ status: 501, json: { status: 'error' } })
            }
            return route.fulfill({ json: payload })
        })

        const page = await context.newPage()
        if (capture) await page.clock.setFixedTime(new Date('2026-12-15T12:00:00Z'))
        page.on('pageerror', error => pageErrors.push(error.message))
        await page.goto(origin + '/dashboard')
        await expect(page.getByRole('heading', { name: 'Обзор бизнеса' })).toBeVisible()
        await expect(page.getByText('Себестоимость добавлена', { exact: true })).toBeVisible()
        const periodForm = page.locator('.period-filter')
        const from = periodForm.locator('input[type=date]').nth(0)
        const to = periodForm.locator('input[type=date]').nth(1)
        const apply = periodForm.getByRole('button', { name: 'Применить' })
        await expect(apply).toBeEnabled()
        const initial = { start_date: await from.inputValue(), end_date: await to.inputValue() }
        assert.match(initial.start_date, /^\d{4}-\d{2}-\d{2}$/)
        assert.match(initial.end_date, /^\d{4}-\d{2}-\d{2}$/)
        assert.ok(initial.start_date <= initial.end_date)
        assert.ok(!samePeriod(initial, selectedPeriod))
        const hasRequest = (path, period) => observed.some(entry => entry.method === 'GET' &&
            entry.path === path && samePeriod(entry.period, period))
        await expect.poll(() => hasRequest('/api/dashboard/', initial)).toBe(true)
        await expect.poll(() => hasRequest('/api/dashboard/charts', initial)).toBe(true)
        await checkKpis(page, [
            ['Заказано', '100 ₽', '+5%', 'positive'],
            ['Выручка', '80 ₽', /^(?:-|−)2%$/, 'negative'],
            ['Прибыль', /^(?:-|−)10 ₽$/, '0%', 'neutral'],
            ['К выплате', '50 ₽', null],
            ['Выкуп', '50%', null],
            ['Средняя цена заказа', '50 ₽', null],
        ])
        await expect(page.getByText('Прибыль рассчитана не полностью.', { exact: true })).toBeVisible()
        await expect(page.locator('.status-banner--error')).toContainText('Покрытие себестоимостью: 50%')
        await expect(page.locator('.status-banner--error')).toContainText('без себестоимости: 1 операций')
        if (capture) await capture(page, 'seller', width, page.locator('.kpi-grid'))

        await from.fill('')
        await expect(apply).toBeDisabled()
        await from.fill(selectedPeriod.start_date)
        await to.fill(selectedPeriod.end_date)
        await expect(apply).toBeEnabled()
        await apply.press('Enter')
        await checkKpis(page, [
            ['Заказано', '0 ₽', '0%', 'neutral'],
            ['Выручка', '—', null],
            ['Прибыль', '0 ₽', null],
            ['К выплате', '—', null],
            ['Выкуп', '0%', null],
            ['Средняя цена заказа', '—', null],
        ])
        await expect(page.getByText('Прибыль рассчитана не полностью.', { exact: true })).toHaveCount(0)
        await expect.poll(() => hasRequest('/api/dashboard/', selectedPeriod)).toBe(true)
        await expect.poll(() => hasRequest('/api/dashboard/charts', selectedPeriod)).toBe(true)
        await expect(apply).toBeEnabled()
        await expect(from).toHaveValue(selectedPeriod.start_date)
        await expect(to).toHaveValue(selectedPeriod.end_date)

        assert.deepEqual(observed.filter(entry => entry.method !== 'GET').map(entry => entry.method + ' ' + entry.path),
            ['POST /api/auth/refresh'])
        assert.deepEqual(unexpected, [])
        assert.deepEqual(pageErrors, [])
        const storage = await page.evaluate(() => [localStorage, sessionStorage].flatMap(s => Object.values(s)))
        assert.equal(storage.some(value => value.includes(token)), false)
        console.log(width + 'px: кабинет продавца, шесть KPI, неполная прибыль, период и изоляция запросов')
    } finally {
        await context.close()
    }
}
