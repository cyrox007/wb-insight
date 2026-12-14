import test from 'node:test'
import assert from 'node:assert/strict'
import { useMailCampaignEditor } from '../src/composables/useMailCampaignEditor.js'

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
