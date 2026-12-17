import { reactive, ref } from 'vue'

export function escapeHtml(value) {
	return String(value || '')
		.replaceAll('&', '&amp;')
		.replaceAll('<', '&lt;')
		.replaceAll('>', '&gt;')
		.replaceAll('"', '&quot;')
}

// Редактор черновика не управляет отправкой писем или настройками транспорта.
export function useMailCampaignEditor({
	CP_Mail, setMessage, onSaved,
	scrollToTop = () => window.scrollTo({ top: 0, behavior: 'smooth' }),
}) {
	const editing = ref(false)
	const editingId = ref('')
	const audiencePreview = ref(null)

	const form = reactive({
		name: '',
		subject: '',
		body_html: '',
		verified_only: true,
		active_mode: 'active',
		roles: [],
		tariff_codes: [],
		subscription_statuses: [],
	})

	const starterTemplates = [
		{
			code: 'promo',
			name: 'Промо',
			subject: 'Специальное предложение для продавцов Wildberries',
			html: '<h2>Есть идея, как улучшить ваш результат на Wildberries</h2><p>Мы подготовили новые возможности WB Insight, которые помогут быстрее увидеть точки роста и контролировать прибыль.</p><p><strong>Что можно сделать прямо сейчас:</strong></p><ul><li>проверить прибыль и выплаты;</li><li>найти товары с риском по остаткам;</li><li>оценить эффективность рекламы.</li></ul><p><a href="https://wb.jsinteractive.ru" data-mail-button="1">Открыть WB Insight</a></p>',
		},
		{
			code: 'update',
			name: 'Обновление продукта',
			subject: 'Что нового в WB Insight',
			html: '<h2>WB Insight стал удобнее</h2><p>Мы обновили сервис и добавили новые инструменты для ежедневной работы с кабинетом Wildberries.</p><h3>В этом обновлении</h3><ul><li>улучшенная аналитика;</li><li>новые состояния интерфейса;</li><li>более понятное управление данными.</li></ul><p><a href="https://wb.jsinteractive.ru" data-mail-button="1">Посмотреть обновление</a></p>',
		},
		{
			code: 'service',
			name: 'Сервисное сообщение',
			subject: 'Важная информация от WB Insight',
			html: '<h2>Важная информация</h2><p>Здравствуйте!</p><p>Сообщаем об изменении, которое может повлиять на работу вашего аккаунта WB Insight.</p><blockquote>Добавьте сюда главное сообщение, сроки и необходимые действия.</blockquote><p>Если у вас возникнут вопросы, ответьте на это письмо или обратитесь в поддержку.</p>',
		},
	]

	function segmentPayload() {
		const segment = {
			verified_only: form.verified_only,
			roles: [...form.roles],
			tariff_codes: [...form.tariff_codes],
			subscription_statuses: [...form.subscription_statuses],
		}
		if (form.active_mode === 'active') segment.active = true
		if (form.active_mode === 'inactive') segment.active = false
		return segment
	}

	function resetEditor() {
		editing.value = false
		editingId.value = ''
		audiencePreview.value = null
		Object.assign(form, {
			name: '',
			subject: '',
			body_html: '',
			verified_only: true,
			active_mode: 'active',
			roles: [],
			tariff_codes: [],
			subscription_statuses: [],
		})
	}

	function newCampaign() {
		resetEditor()
		editing.value = true
	}

	function applyTemplate(template) {
		form.subject = template.subject
		form.body_html = template.html
	}

	function editCampaign(campaign) {
		editing.value = true
		editingId.value = campaign.id
		audiencePreview.value = null
		const segment = campaign.segment || {}
		Object.assign(form, {
			name: campaign.name || '',
			subject: campaign.subject || '',
			body_html: campaign.body_html || (campaign.body ? `<p>${escapeHtml(campaign.body)}</p>` : ''),
			verified_only: segment.verified_only !== false,
			active_mode: segment.active === false ? 'inactive' : segment.active === true ? 'active' : 'all',
			roles: [...(segment.roles || [])],
			tariff_codes: [...(segment.tariff_codes || [])],
			subscription_statuses: [...(segment.subscription_statuses || [])],
		})
		scrollToTop()
	}

	async function saveCampaign() {
		setMessage('')
		try {
			if (!form.name.trim() || !form.subject.trim() || !form.body_html.trim()) {
				throw new Error('Заполните название кампании, тему и содержимое письма.')
			}
			const payload = {
				name: form.name.trim(),
				subject: form.subject.trim(),
				body_html: form.body_html,
				segment: segmentPayload(),
			}
			const { data } = editingId.value
				? await CP_Mail.updateCampaign(editingId.value, payload)
				: await CP_Mail.createCampaign(payload)
			if (data?.status !== 'success' || !data?.campaign) throw new Error(data?.error?.message || 'Не удалось сохранить рассылку')
			const campaign = data.campaign
			resetEditor()
			await onSaved(campaign)
			setMessage('Черновик сохранён.')
		} catch (e) {
			setMessage(e.response?.data?.error?.message || e.message || 'Не удалось сохранить рассылку.', true)
		}
	}

	async function previewAudienceForForm() {
		setMessage('')
		try {
			const { data } = await CP_Mail.previewAudience(segmentPayload())
			if (data?.status !== 'success') throw new Error(data?.error?.message || 'Не удалось рассчитать аудиторию')
			audiencePreview.value = data
		} catch (e) {
			setMessage(e.response?.data?.error?.message || e.message || 'Не удалось рассчитать аудиторию.', true)
		}
	}

	return {
		editing, editingId, audiencePreview, form, starterTemplates, resetEditor, newCampaign, applyTemplate, editCampaign, saveCampaign, previewAudienceForForm,
	}
}
