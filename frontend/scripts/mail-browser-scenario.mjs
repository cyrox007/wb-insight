import assert from 'node:assert/strict'
import { expect } from 'playwright/test'

const token = 'mail-browser-fixture'
const actor = { id: 'mail-admin-fixture', full_name: 'Тестовый администратор', email: 'admin@example.invalid', roles: ['admin'] }
const mailPath = '/api/control-panel/mail'
// Playwright с serviceWorkers: 'block' обращается к Navigator в изолированных iframe.
// Разрешено только это точное сообщение о штатном запрете; прочие ошибки остаются фатальными.
const sandboxServiceWorkerError = "Failed to read the 'serviceWorker' property from 'Navigator': Service worker is disabled because the context is sandboxed and lacks the 'allow-same-origin' flag."
const campaign = {
    id: 'draft-fixture', name: 'Тестовый черновик', subject: 'Тестовая тема', body_html: '<p>Сохранённое письмо</p>',
    status: 'draft', audience_count: 0, sent_count: 0, failed_count: 0, suppressed_count: 0,
    segment: { verified_only: true, active: true, roles: ['user'], tariff_codes: ['demo'], subscription_statuses: ['demo'] },
}
const meta = {
    status: 'success', can_manage: true, roles: ['user', 'manager'],
    tariffs: [{ id: 'tariff-fixture', code: 'demo', name: 'Демо-тариф' }],
    subscription_statuses: ['demo', 'active'], gateway: { provider: 'smtp', ready: false, enabled: false, marketing_ready: false },
}
const preview = { status: 'success', audience_count: 7, deliverable_count: 5, suppressed_count: 2,
    sample: [{ id: 'sample-fixture', email: 'sample@example.invalid' }] }

function fixtureResponse(method, path, authorization, params, body) {
    if (method === 'POST' && path === '/api/auth/refresh') return { access_token: token, user: actor }
    if (authorization !== 'Bearer ' + token) return null
    if (method === 'POST' && path === mailPath + '/audience/preview') {
        const segment = body?.segment
        if (!segment || typeof segment.verified_only !== 'boolean' ||
            !['roles', 'tariff_codes', 'subscription_statuses'].every(key => Array.isArray(segment[key])) ||
            (Object.hasOwn(segment, 'active') && typeof segment.active !== 'boolean')) return null
        return preview
    }
    if (method !== 'GET') return null
    if (path === '/api/control-panel/') return { status: 'success', permissions: ['control_panel:access', 'mail:read', 'mail:manage'] }
    if (path === mailPath + '/meta') return meta
    if (path === mailPath + '/campaigns' && params.limit === '20' && params.offset === '0') {
        return { status: 'success', campaigns: [campaign], total: 1 }
    }
    if (path === mailPath + '/campaigns/' + campaign.id) return { status: 'success', campaign }
    if (path === mailPath + '/campaigns/' + campaign.id + '/messages' && params.limit === '50' && params.offset === '0') {
        return { status: 'success', messages: [], total: 0 }
    }
    return null
}

export async function checkMail(browser, origin, width, capture = null) {
    const context = await browser.newContext({
        viewport: { width, height: 900 }, reducedMotion: 'reduce', serviceWorkers: 'block',
    })
    let releaseList
    const listReady = new Promise(resolve => { releaseList = resolve })
    try {
        const observed = []
        const unexpected = []
        const pageErrors = []
        let previewRequests = 0
        await context.route('**/*', async route => {
            const req = route.request()
            const url = new URL(req.url())
            if (url.origin !== origin) return route.abort()
            if (!url.pathname.startsWith('/api/')) return route.continue()
            const method = req.method()
            const params = Object.fromEntries(url.searchParams)
            const body = req.postData() ? req.postDataJSON() : null
            const payload = fixtureResponse(method, url.pathname, req.headers().authorization, params, body)
            observed.push({ method, path: url.pathname, params, body })
            if (!payload) {
                unexpected.push(method + ' ' + url.pathname)
                return route.fulfill({ status: 501, json: { status: 'error' } })
            }
            if (url.pathname === mailPath + '/campaigns') await listReady
            if (url.pathname === mailPath + '/audience/preview' && ++previewRequests === 2) {
                return route.fulfill({ status: 503, json: { status: 'error', error: { message: 'Тестовый сбой расчёта аудитории' } } })
            }
            return route.fulfill({ json: payload })
        })

        const page = await context.newPage()
        if (capture) await page.clock.setFixedTime(new Date('2026-12-15T12:00:00Z'))
        page.on('pageerror', error => pageErrors.push(error.message))
        await page.goto(origin + '/control-panel/mail', { waitUntil: 'domcontentloaded' })
        const view = page.locator('.mail-page')
        await expect(view.getByRole('status')).toContainText('Загружаем рассылки…')
        releaseList()
        await expect(view.locator('.campaign-row')).toHaveCount(1)
        await expect(view.locator('.campaign-row')).toContainText(campaign.name)
        await view.locator('.campaign-row').click()
        const detail = view.locator('.mail-detail')
        await expect(detail.getByRole('heading', { name: campaign.name, exact: true })).toBeVisible()
        await expect(detail.locator('iframe[title="Предпросмотр кампании"]')).toHaveAttribute('sandbox', '')
        await expect(detail.frameLocator('iframe[title="Предпросмотр кампании"]').getByText('Сохранённое письмо', { exact: true })).toBeVisible()
        await expect(detail.getByText('Сообщений ещё нет.', { exact: true })).toBeVisible()
        await expect.poll(() => observed.some(entry => entry.path === mailPath + '/campaigns/' + campaign.id + '/messages')).toBe(true)
        await expect(detail.getByRole('button', { name: 'Запустить сейчас', exact: true })).toBeDisabled()
        await expect(detail.getByRole('button', { name: 'Запланировать', exact: true })).toBeDisabled()
        await detail.getByPlaceholder('Email для тестового письма').fill('recipient@example.invalid')
        await expect(detail.getByRole('button', { name: 'Отправить тест', exact: true })).toBeDisabled()

        const editor = view.locator('.campaign-editor-card')
        const name = editor.getByPlaceholder('Например: Сентябрьское обновление')
        const subject = editor.getByPlaceholder('Что увидит получатель во входящих')
        const content = editor.locator('.composer-editor')
        const frame = editor.locator('iframe[title="Предпросмотр письма"]')
        const rendered = editor.frameLocator('iframe[title="Предпросмотр письма"]')
        const audience = editor.locator('.audience-builder')
        const create = view.getByRole('button', { name: 'Создать рассылку', exact: true })
        const save = editor.getByRole('button', { name: 'Сохранить черновик', exact: true })
        const close = editor.getByRole('button', { name: 'Закрыть редактор', exact: true })
        const calculate = audience.getByRole('button', { name: 'Рассчитать аудиторию', exact: true })
        await detail.getByRole('button', { name: 'Редактировать', exact: true }).press('Enter')
        await expect(name).toHaveValue(campaign.name)
        await expect(subject).toHaveValue(campaign.subject)
        await expect(content).toHaveText('Сохранённое письмо')
        await expect(audience.locator('input[value="user"]')).toBeChecked()
        await expect(audience.locator('input[value="demo"]')).toHaveCount(2)
        await expect(audience.locator('select')).toHaveValue('active')
        await name.fill('Несохранённая правка')
        await close.click()
        await expect(editor).toHaveCount(0)
        await expect(detail.getByRole('heading', { name: campaign.name, exact: true })).toBeVisible()

        await create.press('Enter')
        await expect(name).toHaveValue('')
        await expect(subject).toHaveValue('')
        await save.click()
        await expect(view.locator('.cp-state--error')).toContainText('Заполните название кампании, тему и содержимое письма.')
        await name.fill('Новый тестовый черновик')
        await editor.getByRole('button', { name: 'Обновление продукта', exact: true }).click()
        await expect(subject).toHaveValue('Что нового в WB Insight')
        await expect(content.getByRole('heading', { name: 'WB Insight стал удобнее' })).toBeVisible()
        await expect(rendered.getByRole('heading', { name: 'WB Insight стал удобнее' })).toBeVisible()
        await expect(frame).toHaveAttribute('sandbox', '')
        if (capture) await capture(page, 'mail', width, editor)
        await editor.getByRole('button', { name: 'Mobile', exact: true }).press('Enter')
        await expect(frame).toHaveClass('is-mobile')
        await editor.getByRole('button', { name: 'Desktop', exact: true }).press('Enter')
        await expect(frame).not.toHaveClass('is-mobile')
        await subject.fill('Изменённая тема')
        await content.fill('Локальное содержание письма')
        await expect(rendered.getByText('Локальное содержание письма', { exact: true })).toBeVisible()
        await audience.locator('input[value="manager"]').check()
        await audience.locator('fieldset').filter({ has: page.getByText('Тарифы', { exact: true }) }).locator('input[value="demo"]').check()
        await audience.locator('fieldset').filter({ has: page.getByText('Статус подписки', { exact: true }) }).locator('input[value="active"]').check()
        await audience.locator('select').selectOption('all')
        await calculate.click()
        await expect(audience.locator('.audience-preview')).toContainText('5')
        await expect(audience.locator('.audience-preview')).toContainText('7')
        await expect(audience.locator('.audience-preview')).toContainText('2')
        await expect(audience.locator('.audience-preview')).toContainText('sample@example.invalid')
        const previews = () => observed.filter(entry => entry.path === mailPath + '/audience/preview')
        assert.deepEqual(previews()[0].body, { segment: {
            verified_only: true, roles: ['manager'], tariff_codes: ['demo'], subscription_statuses: ['active'],
        } })
        await audience.locator('select').selectOption('inactive')
        await calculate.click()
        await expect(view.locator('.cp-state--error')).toContainText('Тестовый сбой расчёта аудитории')
        await expect(name).toHaveValue('Новый тестовый черновик')
        await expect(subject).toHaveValue('Изменённая тема')
        await expect(content).toHaveText('Локальное содержание письма')
        await expect(audience.locator('.audience-preview')).toContainText('sample@example.invalid')
        assert.equal(previews()[1].body.segment.active, false)
        await calculate.click()
        await expect(view.locator('.cp-state--error')).toHaveCount(0)
        await expect.poll(() => previews().length).toBe(3)
        await close.click()
        await expect(editor).toHaveCount(0)
        await create.click()
        await expect(name).toHaveValue('')
        await expect(subject).toHaveValue('')
        await expect(content).toHaveText('')
        await expect(audience.locator('.audience-preview')).toHaveCount(0)
        await close.click()
        await expect(editor).toHaveCount(0)

        assert.deepEqual(observed.filter(entry => entry.method !== 'GET').map(entry => entry.method + ' ' + entry.path),
            ['POST /api/auth/refresh', ...Array(3).fill('POST ' + mailPath + '/audience/preview')])
        assert.deepEqual(unexpected, [])
        assert.deepEqual(pageErrors.filter(message => message !== sandboxServiceWorkerError), [])
        console.log(width + 'px: черновики, шаблон, предпросмотр, аудитория, ошибки и запрет отправки')
    } finally {
        releaseList()
        await context.close()
    }
}
