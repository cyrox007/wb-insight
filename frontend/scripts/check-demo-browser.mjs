import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { resolve, join } from 'node:path'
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
const visualOnly = process.argv.includes('--visual')
// Сценарии продавца, регистрации, пользователей, профиля и почты используют только подставные ответы.
const upstream = sellerOnly || registrationOnly || usersOnly || profileOnly || mailOnly || visualOnly ? undefined : process.env.WB_DEMO_BROWSER_API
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

async function check(browser, origin, width, leaveLauncher = false, capture = null) {
    const context = await browser.newContext({ viewport: { width, height: 900 }, reducedMotion: 'reduce', ...(capture ? { serviceWorkers: 'block' } : {}) })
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
        if (capture) await page.clock.setFixedTime(new Date('2026-12-15T12:00:00Z'))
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
        if (capture) await capture(page, 'showcase', width, panel)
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

// Сравниваем декодированные пиксели, а не сжатые байты PNG. Различия не маскируются.
async function compareImages(page, before, after) {
    return page.evaluate(async ({ before, after }) => {
        const decode = async base64 => {
            const image = new Image()
            image.src = 'data:image/png;base64,' + base64
            await image.decode()
            const canvas = document.createElement('canvas')
            canvas.width = image.width
            canvas.height = image.height
            const ctx = canvas.getContext('2d')
            ctx.drawImage(image, 0, 0)
            return { canvas, ctx, pixels: ctx.getImageData(0, 0, image.width, image.height) }
        }
        const a = await decode(before)
        const b = await decode(after)
        const sizeA = [a.canvas.width, a.canvas.height]
        const sizeB = [b.canvas.width, b.canvas.height]
        if (sizeA.some((size, index) => size !== sizeB[index])) return { sizeA, sizeB, different: null }
        let different = 0
        let maxChannelDelta = 0
        const bounds = [sizeA[0], sizeA[1], -1, -1]
        for (let i = 0; i < a.pixels.data.length; i += 4) {
            const delta = Math.max(...[0, 1, 2, 3].map(offset => Math.abs(a.pixels.data[i + offset] - b.pixels.data[i + offset])))
            if (delta !== 0) {
                different++
                maxChannelDelta = Math.max(maxChannelDelta, delta)
                const x = (i / 4) % sizeA[0]
                const y = Math.floor(i / 4 / sizeA[0])
                bounds[0] = Math.min(bounds[0], x)
                bounds[1] = Math.min(bounds[1], y)
                bounds[2] = Math.max(bounds[2], x)
                bounds[3] = Math.max(bounds[3], y)
                a.pixels.data.set([255, 0, 0, 255], i)
            } else {
                a.pixels.data[i + 3] = 90
            }
        }
        if (!different) return { sizeA, sizeB, different }
        a.ctx.putImageData(a.pixels, 0, 0)
        return { sizeA, sizeB, different, maxChannelDelta, bounds, diff: a.canvas.toDataURL('image/png').split(',')[1] }
    }, { before: before.toString('base64'), after: after.toString('base64') })
}

// Снимок принимается только после двух последовательных побайтно одинаковых кадров.
// Не подбираем кадр по исходной версии: стабилизация каждой сборки независима.
async function stableScreenshot(takeScreenshot) {
    let previous = await takeScreenshot()
    for (let attempt = 1; attempt < 3; attempt++) {
        const current = await takeScreenshot()
        if (previous.equals(current)) return current
        previous = current
    }
    throw new Error('Не удалось получить два одинаковых последовательных снимка за три попытки')
}

async function runVisual(browser, currentOrigin) {
    assert.ok(process.env.WB_VISUAL_BASELINE, 'Укажите каталог frontend исходной сборки')
    assert.ok(process.env.WB_VISUAL_OUTPUT, 'Укажите каталог результатов визуальной проверки')
    const output = resolve(process.env.WB_VISUAL_OUTPUT)
    const baseline = resolve(process.env.WB_VISUAL_BASELINE)
    assert.notEqual(baseline, resolve('.'), 'Исходная сборка должна быть отдельной')
    await mkdir(output, { recursive: true })
    await readFile(join(baseline, 'dist/index.html'))
    const baselineServer = await preview({
        root: baseline, configFile: false, preview: { host: '127.0.0.1', port: 0 },
    })
    const scenarios = [
        ['showcase', (b, o, w, c) => check(b, o, w, false, c)],
        ['seller', checkSeller], ['registration', checkRegistration], ['users', checkUsers],
        ['profile', checkProfile], ['mail', checkMail],
    ]
    const labels = ['showcase', 'seller', 'registration-person', 'registration-company', 'users',
        'profile', 'profile-connections', 'profile-costs', 'profile-expenses', 'mail']
    const widths = [390, 1440]
    const failures = []
    const results = []
    const expected = widths.flatMap(width => labels.map(label => label + '-' + width))
    const capture = variant => async (page, label, width, target) => {
        const stabilization = await page.addStyleTag({ content: `
            *, *::before, *::after {
                animation: none !important;
                transition: none !important;
                caret-color: transparent !important;
                scroll-behavior: auto !important;
            }
        ` })
        try {
            await page.evaluate(() => document.fonts.ready)
            for (const frame of page.frames()) await frame.evaluate(() => document.fonts.ready)
            await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
            const path = join(output, variant, label + '-' + width + '.png')
            if (label === 'users' && width === 390) {
                // На длинной мобильной таблице locator.screenshot повторно прокручивает
                // документ. Снимаем тот же полный прямоугольник без автопрокрутки.
                await page.evaluate(() => window.scrollTo(0, 0))
                await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
                const box = await target.boundingBox()
                assert.ok(box && box.width > 0 && box.height > 0, 'Нет видимой таблицы пользователей')
                const x = Math.floor(box.x)
                const y = Math.floor(box.y)
                const clip = {
                    x, y, width: Math.ceil(box.x + box.width) - x,
                    height: Math.ceil(box.y + box.height) - y, scale: 1,
                }
                const cdp = await page.context().newCDPSession(page)
                try {
                    const screenshot = async () => {
                        const { data } = await cdp.send('Page.captureScreenshot', {
                            format: 'png', fromSurface: true, captureBeyondViewport: true, clip,
                        })
                        return Buffer.from(data, 'base64')
                    }
                    await writeFile(path, await stableScreenshot(screenshot))
                } finally {
                    await cdp.detach()
                }
                return
            }
            await writeFile(path, await stableScreenshot(() =>
                target.screenshot({ animations: 'disabled', caret: 'hide', scale: 'css' })))
        } finally {
            await stabilization.evaluate(node => node.remove())
        }
    }
    try {
        const baselineOrigin = 'http://127.0.0.1:' + baselineServer.httpServer.address().port
        for (const [variant, origin] of [['before', baselineOrigin], ['after', currentOrigin]]) {
            await mkdir(join(output, variant), { recursive: true })
            // Раздельные экземпляры исключают влияние накопленного состояния
            // растеризации первой сборки на вторую. Сравнение пикселей остаётся строгим.
            const variantBrowser = await chromium.launch({
                executablePath: process.env.WB_QA_BROWSER || undefined,
                // Повторная растеризация границ длинной таблицы меняла оттенки
                // пикселей сглаживания. Обе сборки снимаем полным программным кадром.
                args: ['--disable-gpu-rasterization', '--disable-partial-raster', '--run-all-compositor-stages-before-draw'],
            })
            try {
                for (const width of widths) {
                    for (const [name, scenario] of scenarios) {
                        try {
                            await scenario(variantBrowser, origin, width, capture(variant))
                        } catch (error) {
                            failures.push({ variant, name, width, error: String(error) })
                        }
                    }
                }
            } finally {
                await variantBrowser.close()
            }
        }
        const page = await browser.newPage()
        try {
            await mkdir(join(output, 'diff'), { recursive: true })
            for (const name of expected) {
                try {
                    const before = await readFile(join(output, 'before', name + '.png'))
                    const after = await readFile(join(output, 'after', name + '.png'))
                    const { diff, ...comparison } = await compareImages(page, before, after)
                    results.push({ name, ...comparison })
                    if (diff) await writeFile(join(output, 'diff', name + '.png'), Buffer.from(diff, 'base64'))
                } catch (error) {
                    failures.push({ name, error: String(error) })
                }
            }
        } finally {
            await page.close()
        }
        await writeFile(join(output, 'report.json'), JSON.stringify({ expected, results, failures }, null, 2))
        const mismatches = results.filter(result => result.different !== 0)
        console.log('Визуальная проверка: совпало ' + (results.length - mismatches.length) + ' из ' + expected.length)
        assert.deepEqual(failures, [], 'Ошибки сценариев или отсутствующие скриншоты')
        assert.equal(results.length, expected.length, 'Получены не все пары')
        assert.deepEqual(mismatches, [], 'Обнаружены визуальные различия')
    } finally {
        await baselineServer.close()
    }
}

// The default smoke is self-contained; CI supplies a real loopback API and seeded test database.
const proxy = upstream ? { '/api/': { target: upstream, rewrite: path => path.slice(4) } } : undefined
const server = await preview({ configFile: false, preview: { host: '127.0.0.1', port: 0, proxy } })
let browser
try {
    const origin = 'http://127.0.0.1:' + server.httpServer.address().port
    browser = await chromium.launch({
        executablePath: process.env.WB_QA_BROWSER || undefined,
        // В парном режиме используем программную отрисовку, одинаковую для обеих сборок.
        ...(visualOnly ? { args: ['--disable-gpu'] } : {}),
    })
    if (visualOnly) {
        await runVisual(browser, origin)
    } else if (mailOnly) {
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
