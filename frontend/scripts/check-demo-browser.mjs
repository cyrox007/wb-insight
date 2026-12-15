import assert from 'node:assert/strict'
import { chromium, expect } from 'playwright/test'
import { preview } from 'vite'
import { checkSeller } from './seller-browser-scenario.mjs'
import { checkRegistration } from './registration-browser-scenario.mjs'
import { checkUsers } from './users-browser-scenario.mjs'
import { checkProfile } from './profile-browser-scenario.mjs'
import { checkMail } from './mail-browser-scenario.mjs'

const sellerOnly = process.argv.includes('--seller')
const registrationOnly = process.argv.includes('--registration')
const usersOnly = process.argv.includes('--users')
const profileOnly = process.argv.includes('--profile')
const mailOnly = process.argv.includes('--mail')
// Сценарии продавца, регистрации, пользователей, профиля и почты используют только подставные ответы.
const upstream = sellerOnly || registrationOnly || usersOnly || profileOnly || mailOnly ? undefined : process.env.WB_DEMO_BROWSER_API
if (upstream && (process.env.APP_ENV !== 'test' || !/^http:\/\/127\.0\.0\.1:\d+$/.test(upstream))) {
    throw new Error('The live demo smoke requires APP_ENV=test and a loopback API.')
}
const fixtureToken = 'local-browser-fixture'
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
const sections = ['Обзор', 'Юнит-экономика', 'Цены', 'Остатки', 'Финансы', 'Реклама']

async function check(browser, origin, width, leaveLauncher = false) {
    const context = await browser.newContext({ viewport: { width, height: 900 }, reducedMotion: 'reduce' })
    try {
        let releaseOverview
        const overviewMayFinish = new Promise(resolve => { releaseOverview = resolve })
        let releasePeriod
        const periodMayFinish = new Promise(resolve => { releasePeriod = resolve })
        const observed = []
        const observedRanges = []
        const unexpected = []
        await context.route('**/*', async route => {
            const req = route.request()
            const url = new URL(req.url())
            if (url.origin !== origin) return route.abort()
            if (!url.pathname.startsWith('/api/')) return route.continue()
            const endpoint = req.method() + ' ' + url.pathname
            if (endpoint === 'POST /api/auth/refresh') {
                return upstream ? route.continue() : route.fulfill({ status: 401 })
            }
            observed.push(endpoint)
            if (req.method() === 'GET') observedRanges.push({ path: url.pathname, period: {
                start_date: url.searchParams.get('start_date'), end_date: url.searchParams.get('end_date'),
            } })
            if (leaveLauncher && endpoint === 'GET /api/dashboard/') await overviewMayFinish
            if (endpoint === 'GET /api/dashboard/' && url.searchParams.has('start_date')) await periodMayFinish
            if (upstream) return route.continue()
            const json = payload => route.fulfill({ json: { status: 'success', meta, ...payload } })
            if (endpoint === 'POST /api/demo/start') return json({ access_token: fixtureToken, expires_in: 1800 })
            if (req.method() === 'GET' && req.headers().authorization === 'Bearer ' + fixtureToken) {
                if (url.pathname === '/api/dashboard/') return json({ stats })
                const period = {
                    start_date: url.searchParams.get('start_date') || meta.date_from,
                    end_date: url.searchParams.get('end_date') || meta.date_to,
                }
                if (url.pathname === '/api/dashboard/finance/') return json({ data: {
                    ...period, period_basis: 'overlapping_reports', balances: [],
                    summary: { for_pay: 123, bank_payment: null, balance_current: null, for_withdraw: null,
                        partial_reports: 1, mismatch_reports: 0 },
                    reports: [{ token_id: 'fixture', report_id: 1, date_from: period.start_date,
                        date_to: period.end_date, for_pay: 123, bank_payment: null, reconciliation_status: 'partial' }],
                } })
                if (url.pathname === '/api/dashboard/ads/') return json({ data: {
                    period, spend_only: true, conversions: { expenses: 12 },
                    funnel: { total_orders: 3, total_orders_amount: 123, ad_orders: null },
                    dynamics_chart: [{ date: period.start_date, amount: 12, views: null }],
                    articles_table: [{ nm_id: 101, product_name: 'Тестовый товар', expenses: 12, total_orders: 3 }],
                } })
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
        const overviewStarted = leaveLauncher ? page.waitForRequest(request =>
            request.method() === 'GET' && request.url() === origin + '/api/dashboard/') : null
        const opened = page.waitForResponse(response =>
            response.request().method() === 'POST' && response.url() === origin + '/api/demo/start')
        await launch.press('Enter')
        const start = await opened
        assert.equal(start.status(), 200)
        const { access_token: token, expires_in: expiresIn } = await start.json()
        assert.ok(typeof token === 'string' && token.length > 0)
        assert.equal(expiresIn, 1800)
        const outside = page.getByRole('link', { name: 'Посмотреть демо', exact: true })
        if (leaveLauncher) {
            try {
                await overviewStarted
                await outside.focus()
                await expect(outside).toBeFocused()
            } finally {
                releaseOverview()
            }
        }
        const nav = panel.getByRole('navigation', { name: 'Разделы демонстрации' })
        await expect(nav.getByRole('button')).toHaveText(sections)
        await expect(leaveLauncher ? outside : panel.getByRole('heading', { name: 'Обзор' })).toBeFocused()
        await expect(panel.getByText('Прибыль после налога', { exact: true })).toBeVisible()
        if (!leaveLauncher) {
            const filter = panel.getByRole('form', { name: 'Период демо' })
            const apply = filter.getByRole('button')
            const from = filter.getByLabel('Начало периода')
            const to = filter.getByLabel('Конец периода')
            // Проверяем Enter из поля даты и отдельно с кнопки отправки.
            const trigger = width === 390 ? from : apply
            await from.fill('2026-09-01')
            await expect(apply).toBeEnabled()
            const periodRequested = page.waitForRequest(request =>
                new URL(request.url()).searchParams.get('start_date') === '2026-09-01')
            try {
                await trigger.press('Enter')
                const request = await periodRequested
                assert.equal(request.method(), 'GET')
                assert.equal(new URL(request.url()).searchParams.get('end_date'), '2026-11-22')
                await expect(apply).toHaveText('Обновляем…')
                await expect(trigger).toBeFocused({ timeout: 1800 })
                await expect(from).not.toBeEditable()
                await expect(to).not.toBeEditable()
                await page.keyboard.press('Enter')
            } finally {
                releasePeriod()
            }
            await expect(panel.getByText('Период: 2026-09-01 — 2026-11-22.', { exact: false })).toBeVisible()
            await expect(apply).toBeDisabled()
            await expect(trigger).toBeFocused()
            await expect(from).toBeEditable()
            await expect(to).toBeEditable()
            await page.keyboard.press('Enter')
        }
        for (const [section, caption] of [
            ['Юнит-экономика', 'Прибыль по товарам'],
            ['Цены', 'Цены товаров'],
            ['Остатки', 'Остатки по товарам'],
            ['Финансы', 'Финансовые отчёты'],
            ['Реклама', 'Расходы по товарам'],
        ]) {
            const button = nav.getByRole('button', { name: section, exact: true })
            await button.press('Enter')
            await expect(button).toHaveAttribute('aria-pressed', 'true')
            const table = panel.getByRole('table', { name: caption })
            await expect(table).toBeVisible()
            if (upstream) await expect(table.locator('tbody tr')).toHaveCount(
                section === 'Финансы' ? (leaveLauncher ? 13 : 12) : 8)
            if (section === 'Финансы' || section === 'Реклама') {
                const expectedFrom = leaveLauncher ? meta.date_from : '2026-09-01'
                const endpoint = section === 'Финансы' ? '/api/dashboard/finance/' : '/api/dashboard/ads/'
                const request = observedRanges.find(entry => entry.path === endpoint)
                assert.deepEqual(request?.period, { start_date: expectedFrom, end_date: meta.date_to })
                const unknownLabel = section === 'Финансы' ? 'Банковское перечисление' : 'Заказы из рекламы'
                await expect(panel.locator('.demo-metrics > div').filter({
                    has: page.getByText(unknownLabel, { exact: true }),
                }).locator('dd')).toHaveText('—')
                if (section === 'Финансы') {
                    await expect(panel.getByText('Сверено частично', { exact: true }).first()).toBeVisible()
                    if (upstream && leaveLauncher) {
                        await expect(panel.locator('.demo-metrics > div').filter({
                            has: page.getByText('Расчётная выплата', { exact: true }),
                        }).locator('dd')).toHaveText(/10\s902\s769,52 ₽/)
                    }
                } else {
                    await expect(panel.getByRole('heading', { name: 'Динамика рекламных расходов' })).toBeVisible()
                    if (upstream && leaveLauncher) {
                        await expect(panel.locator('.demo-metrics > div').filter({
                            has: page.getByText('Расходы на рекламу', { exact: true }),
                        }).locator('dd')).toHaveText(/213\s963,57 ₽/)
                    }
                }
            }
        }
        await exit.press('Enter')
        await expect(launch).toBeFocused()
        await expect(nav).toHaveCount(0)
        await expect(exit).toHaveCount(0)
        assert.deepEqual(observed, [
            'POST /api/demo/start', 'GET /api/dashboard/',
            ...(!leaveLauncher ? ['GET /api/dashboard/'] : []), 'GET /api/dashboard/unity/',
            'GET /api/dashboard/prices/', 'GET /api/dashboard/stocks/',
            'GET /api/dashboard/finance/', 'GET /api/dashboard/ads/',
        ])
        assert.deepEqual(unexpected, [])
        assert.deepEqual(await context.cookies(), [])
        const storage = await page.evaluate(() => [localStorage, sessionStorage].flatMap(s => Object.values(s)))
        assert.equal(storage.some(value => value.includes(token)), false)
        console.log(`${width}px (${upstream ? 'real API' : 'fixture'}): шесть разделов, выход с клавиатуры, токен не сохранён; фокус ${leaveLauncher ? 'stayed outside' : 'moved to overview'}`)
        return token
    } finally {
        await context.close()
    }
}

// The default smoke is self-contained; CI supplies a real loopback API and seeded test database.
const proxy = upstream ? { '/api/': { target: upstream, rewrite: path => path.slice(4) } } : undefined
const server = await preview({ configFile: false, preview: { host: '127.0.0.1', port: 0, proxy } })
let browser
try {
    const origin = 'http://127.0.0.1:' + server.httpServer.address().port
    browser = await chromium.launch({ executablePath: process.env.WB_QA_BROWSER || undefined })
    if (mailOnly) {
        await checkMail(browser, origin, 390)
        await checkMail(browser, origin, 1440)
    } else if (profileOnly) {
        await checkProfile(browser, origin, 390)
        await checkProfile(browser, origin, 1440)
    } else if (usersOnly) {
        await checkUsers(browser, origin, 390)
        await checkUsers(browser, origin, 1440)
    } else if (registrationOnly) {
        await checkRegistration(browser, origin, 390)
        await checkRegistration(browser, origin, 1440)
    } else if (sellerOnly) {
        await checkSeller(browser, origin, 390)
        await checkSeller(browser, origin, 1440)
    } else {
        const mobileToken = await check(browser, origin, 390)
        const desktopToken = await check(browser, origin, 1440)
        const mobileMovedToken = await check(browser, origin, 390, true)
        const desktopMovedToken = await check(browser, origin, 1440, true)
        if (upstream) assert.equal(new Set([mobileToken, desktopToken, mobileMovedToken, desktopMovedToken]).size, 4,
            'Browser sessions must have distinct credentials.')
    }
} finally {
    try { await browser?.close() } finally { await server.close() }
}
