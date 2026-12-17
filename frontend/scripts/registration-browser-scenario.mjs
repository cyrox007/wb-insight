import assert from 'node:assert/strict'
import { expect } from 'playwright/test'

const takenEmail = 'taken@example.invalid'
const availableEmail = 'seller@example.invalid'
const phone = '9991234567'
const inn = '1234567890'
const password = 'TestOnly1!'

function fixtureResponse(method, path, body) {
    if (method !== 'POST') return null
    if (path === '/api/auth/refresh') return { status: 401, json: { status: 'error' } }
    if (path === '/api/auth/check-email' && body?.email === takenEmail) {
        return { json: { status: 'error', error: { message: 'Тестовый email уже занят' } } }
    }
    if ((path === '/api/auth/check-email' && body?.email === availableEmail) ||
        (path === '/api/auth/check-phone' && body?.phone === phone) ||
        (path === '/api/auth/check-inn' && body?.inn === inn)) {
        return { json: { status: 'success' } }
    }
    return null
}

async function checkForm(page, legal, width, capture) {
    const launcher = page.locator('.auth-actions').getByRole('button', { name: 'Регистрация', exact: true })
    await launcher.click()
    const dialog = page.getByRole('dialog').filter({ has: page.getByRole('heading', { name: 'Регистрация', exact: true }) })
    await expect(dialog).toBeVisible()
    const next = dialog.getByRole('button', { name: /Далее/ })
    const back = dialog.getByRole('button', { name: /Назад/ })
    const step = async number => {
        await expect(dialog.locator('.step-counter')).toHaveText('Шаг ' + number + ' из 5')
        await expect(dialog.locator('.step-item.active .step-number')).toHaveText(String(number))
    }
    await step(1)
    await expect(next).toBeDisabled()
    await dialog.locator('.step-item').nth(3).click()
    await step(1)
    await dialog.locator('.entity-type-card').filter({
        has: page.getByRole('heading', { name: legal ? 'Юридическое лицо' : 'Физическое лицо', exact: true }),
    }).click()
    await expect(next).toBeEnabled()
    await next.press('Enter')
    await step(2)
    await expect(next).toBeDisabled()
    if (capture) await capture(page, legal ? 'registration-company' : 'registration-person', width, dialog)

    const name = dialog.getByPlaceholder(legal ? 'ООО «Ромашка»' : 'Иванов Иван Иванович')
    const email = dialog.getByPlaceholder('example@domain.com')
    const telephone = dialog.locator('input[type=tel]')
    await name.fill(legal ? 'Тестовая организация' : 'Тестовый продавец')
    await email.fill('не email')
    await telephone.focus()
    await expect(dialog.getByText('Введите корректный email', { exact: true })).toBeVisible()
    await telephone.fill('123')
    await email.focus()
    await expect(dialog.getByText('Введите корректный номер телефона', { exact: true })).toBeVisible()
    await expect(next).toBeDisabled()

    await email.fill(takenEmail)
    const conflict = page.waitForResponse(response => response.url().endsWith('/api/auth/check-email') &&
        response.request().postDataJSON().email === takenEmail)
    await telephone.focus()
    await conflict
    await expect(dialog.getByText('Тестовый email уже занят', { exact: true })).toBeVisible()
    await telephone.fill(phone)
    const phoneChecked = page.waitForResponse(response => response.url().endsWith('/api/auth/check-phone'))
    await email.focus()
    await phoneChecked
    await expect(telephone).toHaveValue('999 123 45 67')
    await expect(dialog.getByText('Введите корректный номер телефона', { exact: true })).toHaveCount(0)
    await expect(next).toBeDisabled()

    await email.fill(availableEmail)
    const emailChecked = page.waitForResponse(response => response.url().endsWith('/api/auth/check-email') &&
        response.request().postDataJSON().email === availableEmail)
    await name.focus()
    await emailChecked
    await expect(dialog.getByText('Тестовый email уже занят', { exact: true })).toHaveCount(0)
    await expect(next).toBeEnabled()
    await next.press('Enter')
    await step(3)

    const pass = dialog.getByPlaceholder('Минимум 8 символов')
    const confirm = dialog.getByPlaceholder('Повторите пароль')
    await expect(next).toBeDisabled()
    await pass.fill('123')
    await expect(dialog.locator('.strength-fill')).toHaveClass(/weak/)
    await expect(next).toBeDisabled()
    await pass.fill(password)
    await confirm.fill('другой')
    await pass.focus()
    await expect(dialog.getByText('Пароли не совпадают', { exact: true })).toBeVisible()
    await expect(next).toBeDisabled()
    await confirm.fill(password)
    await pass.focus()
    await expect(dialog.getByText('Пароли не совпадают', { exact: true })).toHaveCount(0)
    await expect(dialog.locator('.strength-fill')).toHaveClass(/strong/)
    await expect(next).toBeEnabled()
    await back.press('Enter')
    await step(2)
    await expect(email).toHaveValue(availableEmail)
    await expect(telephone).toHaveValue('999 123 45 67')
    await next.press('Enter')
    await step(3)
    await expect(pass).toHaveValue(password)
    await next.press('Enter')
    await step(4)

    if (legal) {
        await expect(next).toBeDisabled()
        await expect(dialog.getByText('ИНН обязателен для юрлиц', { exact: true })).toBeVisible()
        await dialog.getByPlaceholder('10 цифр для юрлиц, 12 для ИП').fill(inn)
        const address = dialog.getByPlaceholder('Город, улица, дом, офис, индекс')
        await address.focus()
        await expect(next).toBeDisabled()
        await address.fill('Тестовый адрес')
        await expect(next).toBeEnabled()
    } else {
        await expect(dialog.getByRole('heading', { name: 'Дополнительная информация' })).toBeVisible()
        await expect(next).toBeEnabled()
    }
    await next.press('Enter')
    await step(5)
    const submit = dialog.getByRole('button', { name: /Зарегистрироваться/ })
    const terms = dialog.locator('#terms-agreement')
    const privacy = dialog.locator('#privacy-agreement')
    const processing = dialog.locator('#data-processing')
    await expect(submit).toBeDisabled()
    await expect(dialog.getByText('Необходимо принять все условия для продолжения')).toBeVisible()
    await terms.check()
    await expect(submit).toBeDisabled()
    await privacy.check()
    if (legal) {
        await expect(submit).toBeDisabled()
        await processing.check()
    } else {
        await expect(processing).toHaveCount(0)
    }
    await expect(submit).toBeEnabled()
    await expect(dialog.locator('.agreement-errors')).toHaveCount(0)
    await privacy.uncheck()
    await expect(submit).toBeDisabled()
    await privacy.check()
    await expect(submit).toBeEnabled()

    // Отправка запрещена: проверяем только готовность формы.
    await submit.focus()
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    await expect(launcher).toBeFocused()
    await launcher.press('Enter')
    await step(1)
    await expect(next).toBeDisabled()
    await dialog.locator('.modal-close').click()
    await expect(dialog).toHaveCount(0)
}

export async function checkRegistration(browser, origin, width, capture = null) {
    const context = await browser.newContext({
        viewport: { width, height: 900 }, reducedMotion: 'reduce', serviceWorkers: 'block',
    })
    try {
        const observed = []
        const unexpected = []
        const pageErrors = []
        await context.route('**/*', async route => {
            const req = route.request()
            const url = new URL(req.url())
            if (url.origin !== origin) return route.abort()
            if (!url.pathname.startsWith('/api/')) return route.continue()
            const body = req.postData() ? req.postDataJSON() : null
            const payload = fixtureResponse(req.method(), url.pathname, body)
            observed.push({ path: url.pathname, body })
            if (!payload) {
                unexpected.push(req.method() + ' ' + url.pathname)
                return route.fulfill({ status: 501, json: { status: 'error' } })
            }
            return route.fulfill(payload)
        })
        const page = await context.newPage()
        if (capture) await page.clock.setFixedTime(new Date('2026-12-15T12:00:00Z'))
        page.on('pageerror', error => pageErrors.push(error.message))
        await page.goto(origin)
        await checkForm(page, false, width, capture)
        await checkForm(page, true, width, capture)
        for (const [path, key, value] of [
            ['/api/auth/check-email', 'email', takenEmail],
            ['/api/auth/check-email', 'email', availableEmail],
            ['/api/auth/check-phone', 'phone', phone],
        ]) {
            assert.equal(observed.filter(entry => entry.path === path && entry.body?.[key] === value).length, 2)
        }
        assert.equal(observed.some(entry => entry.path === '/api/auth/registration'), false)
        assert.deepEqual(unexpected, [])
        assert.deepEqual(pageErrors, [])
        assert.deepEqual(await context.cookies(), [])
        console.log(width + 'px: регистрация физлица и организации, пять шагов, проверки полей и согласия без отправки')
    } finally {
        await context.close()
    }
}
