import test from 'node:test'
import assert from 'node:assert/strict'
import { useMailCampaignEditor } from '../src/composables/useMailCampaignEditor.js'
import { ref } from 'vue'
import { useMailGateway } from '../src/composables/useMailGateway.js'
import { useMailCampaignList } from '../src/composables/useMailCampaignList.js'

const ok = data => ({ data: { status: 'success', ...data } })
const initialForm = {
	name: '', subject: '', body_html: '', verified_only: true, active_mode: 'active',
	roles: [], tariff_codes: [], subscription_statuses: [],
}

function harness() {
	const calls = []
	const notices = []
	const CP_Mail = {
		createCampaign: async payload => {
			calls.push(['create', payload])
			return ok({ campaign: { id: 'draft-1' } })
		},
		updateCampaign: async (id, payload) => {
			calls.push(['update', id, payload])
			return ok({ campaign: { id } })
		},
		previewAudience: async segment => {
			calls.push(['preview', segment])
			return ok({ audience_count: 7, deliverable_count: 5, suppressed_count: 2 })
		},
	}
	let editor
	const options = {
		CP_Mail,
		setMessage: (message, isError = false) => notices.push([message, isError]),
		onSaved: async campaign => {
			// После сохранения редактор должен быть сброшен до обновления списка.
			assert.equal(editor.editing.value, false)
			assert.deepEqual({ ...editor.form }, initialForm)
			calls.push(['saved', campaign.id])
		},
		scrollToTop: () => calls.push(['scroll']),
	}
	editor = useMailCampaignEditor(options)
	return { editor, CP_Mail, calls, notices, options }
}

test('Черновик: шаблоны, очистка и независимое состояние экземпляров', () => {
	const h = harness()
	const other = useMailCampaignEditor(h.options)
	const { editor: e } = h
	e.newCampaign()
	assert.equal(e.editing.value, true)
	e.form.name = 'Кампания'
	e.form.roles.push('manager')
	e.applyTemplate(e.starterTemplates[0])
	assert.equal(e.form.subject, e.starterTemplates[0].subject)
	assert.equal(e.form.body_html, e.starterTemplates[0].html)
	assert.equal(e.form.name, 'Кампания')
	assert.deepEqual(e.form.roles, ['manager'])
	assert.deepEqual({ ...other.form }, initialForm)
	e.resetEditor()
	assert.deepEqual({ ...e.form }, initialForm)
	assert.equal(e.editing.value, false)
	assert.equal(e.editingId.value, '')
	assert.equal(e.audiencePreview.value, null)
})

test('Редактирование: сохранённый HTML, экранирование старого текста и копирование аудитории', () => {
	const h = harness()
	const e = h.editor
	const campaign = { id: 'draft-2', body: '<b> & "текст"', segment: {
		verified_only: false, active: false, roles: ['manager'], tariff_codes: ['demo'],
		subscription_statuses: ['active'],
	} }
	e.editCampaign(campaign)
	assert.equal(e.editingId.value, 'draft-2')
	assert.equal(e.form.body_html, '<p>&lt;b&gt; &amp; &quot;текст&quot;</p>')
	assert.equal(e.form.verified_only, false)
	assert.equal(e.form.active_mode, 'inactive')
	e.form.roles.push('admin')
	assert.deepEqual(campaign.segment.roles, ['manager'])
	e.editCampaign({ id: 'draft-3', body_html: '<h2>Письмо</h2>', segment: {} })
	assert.equal(e.form.body_html, '<h2>Письмо</h2>')
	assert.equal(e.form.active_mode, 'all')
	assert.deepEqual(h.calls, [['scroll'], ['scroll']])
})

test('Аудитория: три режима активности и обработка ошибки без потери черновика', async () => {
	const h = harness()
	const e = h.editor
	e.newCampaign()
	e.form.name = 'Черновик'
	e.form.roles.push('manager')
	for (const [mode, expected] of [['active', true], ['inactive', false], ['all', undefined]]) {
		e.form.active_mode = mode
		await e.previewAudienceForForm()
		const segment = h.calls.at(-1)[1]
		assert.deepEqual(segment.roles, ['manager'])
		assert.equal(segment.verified_only, true)
		assert.equal(segment.active, expected)
		assert.equal(Object.hasOwn(segment, 'active'), mode !== 'all')
		assert.equal(e.audiencePreview.value.deliverable_count, 5)
	}
	h.CP_Mail.previewAudience = async () => ({ data: { status: 'error', error: { message: 'Отказ' } } })
	await e.previewAudienceForForm()
	assert.deepEqual(h.notices.at(-1), ['Отказ', true])
	assert.equal(e.form.name, 'Черновик')
	assert.equal(e.audiencePreview.value.deliverable_count, 5)
})

test('Сохранение: валидация, создание и обновление с исходным контрактом API', async () => {
	const h = harness()
	const e = h.editor
	e.newCampaign()
	await e.saveCampaign()
	assert.equal(h.calls.length, 0)
	assert.equal(h.notices.at(-1)[1], true)
	Object.assign(e.form, { name: ' Кампания ', subject: ' Тема ', body_html: '<p>Письмо</p>' })
	await e.saveCampaign()
	assert.deepEqual(h.calls, [['create', {
		name: 'Кампания', subject: 'Тема', body_html: '<p>Письмо</p>',
		segment: { verified_only: true, roles: [], tariff_codes: [], subscription_statuses: [], active: true },
	}], ['saved', 'draft-1']])
	assert.deepEqual(h.notices.at(-1), ['Черновик сохранён.', false])
	e.editCampaign({ id: 'draft-2', name: 'Правка', subject: 'Тема', body_html: '<p>Правка</p>', segment: {} })
	await e.saveCampaign()
	assert.deepEqual(h.calls.slice(-2), [['update', 'draft-2', {
		name: 'Правка', subject: 'Тема', body_html: '<p>Правка</p>',
		segment: { verified_only: true, roles: [], tariff_codes: [], subscription_statuses: [] },
	}], ['saved', 'draft-2']])
})

test('Ошибка сохранения не закрывает редактор и не запускает обновление списка', async () => {
	const h = harness()
	const e = h.editor
	e.editCampaign({ id: 'draft-2', name: 'Правка', subject: 'Тема', body_html: '<p>Правка</p>' })
	h.CP_Mail.updateCampaign = async () => {
		throw { response: { data: { error: { message: 'Недостаточно прав' } } } }
	}
	await e.saveCampaign()
	assert.equal(e.editing.value, true)
	assert.equal(e.editingId.value, 'draft-2')
	assert.equal(e.form.body_html, '<p>Правка</p>')
	assert.deepEqual(h.calls, [['scroll']])
	assert.deepEqual(h.notices.at(-1), ['Недостаточно прав', true])
})

const providers = [
	{ code: 'smtp', capabilities: { transport_kind: 'smtp', marketing: true, reply_to: true }, configuration: {} },
	{ code: 'api', capabilities: { transport_kind: 'https_api', marketing: true, reply_to: true },
		configuration: { requires_key_id: true, api_base_url: 'https://example.invalid' } },
	{ code: 'restricted', capabilities: { transport_kind: 'https_api', marketing: false, reply_to: false },
		configuration: { requires_key_id: false } },
]

function gatewayHarness() {
	const calls = []
	const notices = []
	const meta = ref({ gateway: {
		provider: 'smtp', enabled: true, transport_kind: 'smtp',
		capabilities: providers[0].capabilities, available_providers: providers,
		host: 'mail.example.invalid', port: 587, from_email: 'test@example.invalid',
	} })
	const CP_Mail = {
		updateGateway: async payload => {
			calls.push(['update', { ...payload }])
			const definition = providers.find(p => p.code === payload.provider)
			return ok({ gateway: { ...payload, available_providers: providers,
				transport_kind: definition.capabilities.transport_kind, capabilities: definition.capabilities } })
		},
		testGateway: async email => { calls.push(['test', email]); return ok({}) },
	}
	const options = { CP_Mail, meta, setMessage: (message, isError = false) => notices.push([message, isError]) }
	const gateway = useMailGateway(options)
	gateway.fillGatewayForm(meta.value.gateway)
	return { gateway, meta, CP_Mail, calls, notices, options }
}

test('Шлюз: заполнение формы не переносит секреты и не объединяет состояние экземпляров', () => {
	const h = gatewayHarness()
	const g = h.gateway
	g.fillGatewayForm({ ...h.meta.value.gateway, port: '465', timeout_seconds: '20',
		username: 'не переносить', password: 'не переносить', api_token: 'не переносить',
		clear_credentials: true, starttls: false })
	assert.equal(g.gatewayForm.port, 465)
	assert.equal(g.gatewayForm.timeout_seconds, 20)
	assert.equal(g.gatewayForm.starttls, false)
	for (const key of ['username', 'password', 'api_token']) assert.equal(g.gatewayForm[key], '')
	assert.equal(g.gatewayForm.clear_credentials, false)
	assert.equal(g.gatewayUsesHttpsApi.value, false)
	assert.equal(g.gatewayRequiresKeyId.value, false)
	const other = useMailGateway(h.options)
	g.gatewayForm.host = 'другой'
	assert.equal(other.gatewayForm.host, '')
	assert.equal(g.gatewayForm.host, 'другой')
})

test('Шлюз SMTP: исходный контракт, пустые секреты не передаются, после сохранения поля очищаются', async () => {
	const h = gatewayHarness()
	const g = h.gateway
	g.gatewayForm.reply_to_email = 'reply@example.invalid'
	g.gatewayForm.username = 'новое имя'
	g.gatewayForm.api_token = 'не для SMTP'
	await g.saveGateway()
	assert.deepEqual(h.calls[0], ['update', {
		provider: 'smtp', enabled: true, from_email: 'test@example.invalid', from_name: 'WB Insight',
		reply_to_email: 'reply@example.invalid', timeout_seconds: 10, clear_credentials: false,
		host: 'mail.example.invalid', port: 587, starttls: true, username: 'новое имя',
	}])
	assert.equal(g.gatewayForm.username, '')
	assert.equal(g.gatewayForm.api_token, '')
	assert.equal(g.gatewayBusy.value, false)
	assert.deepEqual(h.notices.at(-1), ['Настройки почтового шлюза сохранены.', false])
})

test('Шлюз HTTPS: возможности провайдера определяют поля запроса и блокируют неподдерживаемые функции', async () => {
	const h = gatewayHarness()
	const g = h.gateway
	Object.assign(g.gatewayForm, { provider: 'api', key_id: 'ключ', api_token: 'тестовый токен',
		username: 'не для API', password: 'не для API', reply_to_email: 'reply@example.invalid' })
	assert.equal(g.selectedProviderUsesHttpsApi.value, true)
	assert.equal(g.selectedProviderRequiresKeyId.value, true)
	assert.equal(g.selectedProviderApiBaseUrl.value, 'https://example.invalid')
	await g.saveGateway()
	assert.deepEqual(h.calls[0], ['update', {
		provider: 'api', enabled: true, from_email: 'test@example.invalid', from_name: 'WB Insight',
		reply_to_email: 'reply@example.invalid', timeout_seconds: 10, clear_credentials: false,
		key_id: 'ключ', api_token: 'тестовый токен',
	}])
	assert.equal(g.gatewayUsesHttpsApi.value, true)
	assert.equal(g.gatewayRequiresKeyId.value, true)
	assert.equal(g.gatewayForm.api_token, '')
	Object.assign(g.gatewayForm, { provider: 'restricted', enabled: true, key_id: 'не требуется',
		reply_to_email: 'reply@example.invalid', clear_credentials: true })
	await g.saveGateway()
	assert.deepEqual(h.calls[1], ['update', {
		provider: 'restricted', enabled: false, from_email: 'test@example.invalid', from_name: 'WB Insight',
		reply_to_email: '', timeout_seconds: 10, clear_credentials: true,
	}])
	assert.equal(g.gatewayForm.enabled, false)
	assert.equal(g.gatewayForm.clear_credentials, false)
})

test('Ошибка сохранения шлюза не меняет метаданные и сохраняет введённые поля', async () => {
	const h = gatewayHarness()
	const g = h.gateway
	const previous = h.meta.value.gateway
	g.gatewayForm.host = 'новый сервер'
	h.CP_Mail.updateGateway = async () => ({ data: { status: 'error', error: { message: 'Отказ' } } })
	await g.saveGateway()
	assert.equal(h.meta.value.gateway, previous)
	assert.equal(g.gatewayForm.host, 'новый сервер')
	assert.equal(g.gatewayBusy.value, false)
	assert.deepEqual(h.notices.at(-1), ['Отказ', true])
})

test('Диагностика шлюза: пустой адрес, индикатор загрузки, успех и коды ошибок', async () => {
	const h = gatewayHarness()
	const g = h.gateway
	await g.testGateway()
	assert.equal(h.calls.length, 0)
	g.gatewayTestEmail.value = 'test@example.invalid'
	let finish
	h.CP_Mail.testGateway = email => {
		h.calls.push(['test', email])
		return new Promise(resolve => { finish = resolve })
	}
	const pending = g.testGateway()
	assert.equal(g.gatewayBusy.value, true)
	finish(ok({}))
	await pending
	assert.equal(g.gatewayBusy.value, false)
	assert.deepEqual(h.calls, [['test', 'test@example.invalid']])
	assert.deepEqual(h.notices.at(-1), ['Тестовое письмо отправлено через текущий почтовый транспорт.', false])
	for (const details of [{ provider_error_code: 'PROVIDER', transport_code: 'SMTP' }, { transport_code: 'SMTP' }, {}]) {
		h.CP_Mail.testGateway = async () => { throw { response: { data: { error: { message: 'Сбой', details } } } } }
		await g.testGateway()
		const code = details.provider_error_code || details.transport_code
		assert.deepEqual(h.notices.at(-1), [code ? 'Сбой Код: ' + code : 'Сбой', true])
		assert.equal(g.gatewayBusy.value, false)
	}
	h.CP_Mail.testGateway = async () => ({ data: { status: 'error', error: { message: 'Отказ' } } })
	await g.testGateway()
	assert.deepEqual(h.notices.at(-1), ['Отказ', true])
	assert.equal(g.gatewayBusy.value, false)
})

function listHarness() {
	const calls = []
	const notices = []
	const audiencePreview = ref(null)
	const scheduleAt = ref('')
	const CP_Mail = {
		getCampaigns: async params => {
			calls.push(['campaigns', { ...params }])
			return ok({ campaigns: [{ id: 'draft-1', name: 'Черновик' }], total: 45 })
		},
		getCampaign: async id => { calls.push(['detail', id]); return ok({ campaign: { id, name: 'Подробности' } }) },
		getMessages: async (id, params) => {
			calls.push(['messages', id, { ...params }])
			return ok({ messages: [{ id: 'message-1' }], total: 120 })
		},
		previewCampaign: async id => {
			calls.push(['preview-selected', id])
			return ok({ deliverable_count: 7 })
		},
	}
	const options = { CP_Mail, audiencePreview, scheduleAt, setMessage: (message, isError = false) => notices.push([message, isError]) }
	return { list: useMailCampaignList(options), CP_Mail, calls, notices, audiencePreview, scheduleAt, options }
}

test('Список кампаний: загрузка, границы страниц, фильтр и независимое состояние', async () => {
	const h = listHarness()
	const l = h.list
	const other = useMailCampaignList(h.options)
	assert.equal(l.campaignPage.value, 1)
	assert.equal(l.campaignPages.value, 1)
	let finish
	const getCampaigns = h.CP_Mail.getCampaigns
	h.CP_Mail.getCampaigns = params => {
		h.calls.push(['campaigns', { ...params }])
		return new Promise(resolve => { finish = resolve })
	}
	const pending = l.loadCampaigns()
	assert.equal(l.loading.value, true)
	finish(ok({ campaigns: [{ id: 'draft-1' }], total: 45 }))
	await pending
	h.CP_Mail.getCampaigns = getCampaigns
	assert.equal(l.loading.value, false)
	assert.equal(l.campaignPages.value, 3)
	assert.deepEqual(h.calls[0], ['campaigns', { limit: 20, offset: 0 }])
	await l.campaignPageDelta(-1)
	assert.equal(h.calls.length, 1)
	await l.campaignPageDelta(1)
	await l.campaignPageDelta(1)
	await l.campaignPageDelta(1)
	assert.equal(l.campaignPage.value, 3)
	assert.deepEqual(h.calls.at(-1), ['campaigns', { limit: 20, offset: 40 }])
	assert.equal(h.calls.length, 3)
	l.campaignStatus.value = 'draft'
	await l.applyCampaignFilter()
	assert.deepEqual(h.calls.at(-1), ['campaigns', { limit: 20, offset: 0, status: 'draft' }])
	assert.equal(other.campaigns.value.length, 0)
	assert.equal(other.campaignOffset.value, 0)
})

test('Открытие кампании: сброс связанных полей, запрос подробностей и журнала', async () => {
	const h = listHarness()
	const l = h.list
	await l.loadMessages()
	await l.previewSelectedAudience()
	assert.equal(h.calls.length, 0)
	h.audiencePreview.value = { deliverable_count: 9 }
	h.scheduleAt.value = '2026-12-20T10:00'
	l.messages.value = [{ id: 'old' }]
	l.messageOffset.value = 50
	l.messageStatus.value = 'failed'
	await l.openCampaign({ id: 'draft-1' })
	assert.equal(h.audiencePreview.value, null)
	assert.equal(h.scheduleAt.value, '')
	assert.equal(l.messageStatus.value, '')
	assert.equal(l.messageOffset.value, 0)
	assert.deepEqual(l.selected.value, { id: 'draft-1', name: 'Подробности' })
	assert.deepEqual(l.messages.value, [{ id: 'message-1' }])
	assert.deepEqual(h.calls, [['detail', 'draft-1'], ['messages', 'draft-1', { limit: 50, offset: 0 }]])
	await l.loadCampaigns()
	assert.equal(l.selected.value.name, 'Черновик')
	l.selected.value = { id: 'off-page' }
	await l.loadCampaigns()
	assert.equal(l.selected.value.id, 'off-page')
})

test('Журнал: пагинация, фильтр и общий предпросмотр аудитории', async () => {
	const h = listHarness()
	const l = h.list
	await l.openCampaign({ id: 'draft-1' })
	assert.equal(l.messagePages.value, 3)
	await l.messagePageDelta(-1)
	await l.messagePageDelta(1)
	await l.messagePageDelta(1)
	await l.messagePageDelta(1)
	assert.equal(l.messagePage.value, 3)
	assert.equal(h.calls.length, 4)
	assert.deepEqual(h.calls.at(-1), ['messages', 'draft-1', { limit: 50, offset: 100 }])
	l.messageStatus.value = 'failed'
	await l.applyMessageFilter()
	assert.deepEqual(h.calls.at(-1), ['messages', 'draft-1', { limit: 50, offset: 0, status: 'failed' }])
	await l.previewSelectedAudience()
	assert.deepEqual(h.calls.at(-1), ['preview-selected', 'draft-1'])
	assert.equal(h.audiencePreview.value.deliverable_count, 7)
})

test('Ошибки списка и журнала: сохранение прежних данных и исходных сообщений', async () => {
	const h = listHarness()
	const l = h.list
	await l.loadCampaigns()
	h.CP_Mail.getCampaigns = async () => ({ data: { status: 'success', campaigns: null } })
	await l.loadCampaigns()
	assert.equal(l.error.value, 'Некорректный ответ API')
	assert.equal(l.loading.value, false)
	assert.equal(l.campaigns.value.length, 1)
	await l.openCampaign({ id: 'draft-1' })
	h.CP_Mail.getMessages = async () => { throw { response: { data: { error: { message: 'Отказ журнала' } } } } }
	await l.loadMessages()
	assert.deepEqual(h.notices.at(-1), ['Отказ журнала', true])
	assert.equal(l.messages.value.length, 1)
	h.CP_Mail.previewCampaign = async () => { throw new Error('Сбой') }
	await l.previewSelectedAudience()
	assert.deepEqual(h.notices.at(-1), ['Не удалось рассчитать аудиторию.', true])
	h.CP_Mail.getCampaign = async () => { throw new Error('Сбой') }
	await l.openCampaign({ id: 'draft-2' })
	assert.equal(l.selected.value.id, 'draft-2')
	assert.deepEqual(l.messages.value, [])
	assert.deepEqual(h.notices.at(-1), ['Не удалось открыть рассылку.', true])
})
