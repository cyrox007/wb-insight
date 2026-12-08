import assert from 'node:assert/strict'
import { chromium, expect } from 'playwright/test'
import { preview } from 'vite'

const token = 'local-browser-fixture'
const meta = { demo: true, read_only: true, fixture_version: 'browser-fixture',
    date_from: '2026-08-25', date_to: '2026-11-22' }
const stats = { revenue: { value: 123 }, profit: { value: 42, complete: true } }
const data = {
    '/api/dashboard/unity/': { summary: { tax: 6, profit: 42 }, table: [{ wb_article: 101, profit: 42 }] },
    '/api/dashboard/prices/': { summary: {}, recent_changes: [],
        products: [{ nm_id: 101, product_name: 'Тестовый товар', currency: 'RUB' }] },
    '/api/dashboard/stocks/': { summary: { stock_units: 9 },
        period: { start_date: meta.date_from, end_date: meta.date_to },
        items: [{ nm_id: 101, product_name: 'Тестовый товар', stock_units: 9 }] },
}
const sections = ['Обзор', 'Юнит-экономика', 'Цены', 'Остатки']

async function check(browser, origin, width) {
    const context = await browser.newContext({ viewport: { width, height: 900 }, reducedMotion: 'reduce' })
    try {
        const observed = []
        const unexpected = []
        await context.route('**/*', async route => {
            const req = route.request()
            const url = new URL(req.url())
            if (url.origin !== origin) return route.abort()
            if (!url.pathname.startsWith('/api/')) return route.continue()
            const endpoint = req.method() + ' ' + url.pathname
            if (endpoint === 'POST /api/auth/refresh') return route.fulfill({ status: 401 })
            observed.push(endpoint)
            const json = payload => route.fulfill({ json: { status: 'success', meta, ...payload } })
            if (endpoint === 'POST /api/demo/start') return json({ access_token: token, expires_in: 1800 })
            if (req.method() === 'GET' && req.headers().authorization === 'Bearer ' + token) {
                if (url.pathname === '/api/dashboard/') return json({ stats })
                if (Object.hasOwn(data, url.pathname)) return json({ data: data[url.pathname] })
            }
            unexpected.push(endpoint)
            return route.fulfill({ status: 501 })
        })

        const page = await context.newPage()
        await page.goto(origin)
        const panel = page.getByRole('region', { name: 'Демонстрационный интерфейс WB Insight' })
        const launch = panel.getByRole('button', { name: 'Открыть демо', exact: true })
        const exit = panel.getByRole('button', { name: 'Выйти из демо', exact: true })
        await expect(panel.getByText('Демонстрационные данные', { exact: true })).toBeVisible()
        await expect(launch).toBeVisible()
        assert.deepEqual(observed, [])
        await launch.press('Enter')
        const nav = panel.getByRole('navigation', { name: 'Разделы демонстрации' })
        await expect(nav.getByRole('button')).toHaveText(sections)
        await expect(panel.getByRole('heading', { name: 'Обзор' })).toBeFocused()
        await expect(panel.getByText('Прибыль после налога', { exact: true })).toBeVisible()
        for (const [section, caption] of [
            ['Юнит-экономика', 'Прибыль по товарам'],
            ['Цены', 'Цены товаров'],
            ['Остатки', 'Остатки по товарам'],
        ]) {
            const button = nav.getByRole('button', { name: section, exact: true })
            await button.press('Enter')
            await expect(button).toHaveAttribute('aria-pressed', 'true')
            await expect(panel.getByRole('table', { name: caption })).toBeVisible()
        }
        await exit.press('Enter')
        await expect(launch).toBeFocused()
        await expect(nav).toHaveCount(0)
        await expect(exit).toHaveCount(0)
        assert.deepEqual(observed, [
            'POST /api/demo/start', 'GET /api/dashboard/', 'GET /api/dashboard/unity/',
            'GET /api/dashboard/prices/', 'GET /api/dashboard/stocks/',
        ])
        assert.deepEqual(unexpected, [])
        assert.deepEqual(await context.cookies(), [])
        const storage = await page.evaluate(() => [localStorage, sessionStorage].flatMap(s => Object.values(s)))
        assert.equal(storage.some(value => value.includes(token)), false)
        console.log(`${width}px: entry, all four sections, keyboard exit, no persistent demo credential`)
    } finally {
        await context.close()
    }
}

// Built frontend only; browser requests are confined to loopback, with a synthetic API fixture.
const server = await preview({ configFile: false, preview: { host: '127.0.0.1', port: 0 } })
let browser
try {
    const origin = 'http://127.0.0.1:' + server.httpServer.address().port
    browser = await chromium.launch({ executablePath: process.env.WB_QA_BROWSER || undefined })
    for (const width of [390, 1440]) await check(browser, origin, width)
} finally {
    try { await browser?.close() } finally { await server.close() }
}
