import { computed, reactive, ref } from 'vue'

// Настройки и диагностика шлюза используют общие метаданные почтового модуля.
export function useMailGateway({ CP_Mail, meta, setMessage }) {
	const gatewayBusy = ref(false)
	const gatewayTestEmail = ref('')

	const gatewayForm = reactive({
		provider: 'smtp',
		enabled: false,
		host: '',
		port: 587,
		api_base_url: '',
		key_id: '',
		api_token: '',
		from_email: '',
		from_name: 'WB Insight',
		reply_to_email: '',
		starttls: true,
		timeout_seconds: 10,
		username: '',
		password: '',
		clear_credentials: false,
	})

	const gatewayCapabilities = computed(() => meta.value.gateway?.capabilities || {})
	const gatewayUsesHttpsApi = computed(() => meta.value.gateway?.transport_kind === 'https_api')
	const currentProviderDefinition = computed(() =>
		(meta.value.gateway?.available_providers || []).find(
			(provider) => provider.code === meta.value.gateway?.provider
		) || null
	)
	const gatewayRequiresKeyId = computed(() =>
		Boolean(currentProviderDefinition.value?.configuration?.requires_key_id)
	)
	const selectedProviderDefinition = computed(() =>
		(meta.value.gateway?.available_providers || []).find(
			(provider) => provider.code === gatewayForm.provider
		) || null
	)
	const selectedProviderCapabilities = computed(() => selectedProviderDefinition.value?.capabilities || {})
	const selectedProviderConfiguration = computed(() => selectedProviderDefinition.value?.configuration || {})
	const selectedProviderUsesHttpsApi = computed(() =>
		selectedProviderCapabilities.value.transport_kind === 'https_api'
	)
	const selectedProviderSupportsMarketing = computed(() =>
		Boolean(selectedProviderCapabilities.value.marketing)
	)
	const selectedProviderSupportsReplyTo = computed(() =>
		Boolean(selectedProviderCapabilities.value.reply_to)
	)
	const selectedProviderRequiresKeyId = computed(() =>
		Boolean(selectedProviderConfiguration.value.requires_key_id)
	)
	const selectedProviderApiBaseUrl = computed(() =>
		selectedProviderConfiguration.value.api_base_url || gatewayForm.api_base_url || ''
	)

	function fillGatewayForm(gateway) {
		Object.assign(gatewayForm, {
			provider: gateway.provider || 'smtp',
			enabled: Boolean(gateway.enabled),
			host: gateway.host || '',
			port: Number(gateway.port || 587),
			api_base_url: gateway.api_base_url || '',
			key_id: gateway.key_id || '',
			api_token: '',
			from_email: gateway.from_email || '',
			from_name: gateway.from_name || 'WB Insight',
			reply_to_email: gateway.reply_to_email || '',
			starttls: gateway.starttls !== false,
			timeout_seconds: Number(gateway.timeout_seconds || 10),
			username: '',
			password: '',
			clear_credentials: false,
		})
	}

	async function saveGateway() {
		gatewayBusy.value = true
		setMessage('')
		try {
			const payload = {
				provider: gatewayForm.provider,
				enabled: selectedProviderSupportsMarketing.value ? gatewayForm.enabled : false,
				from_email: gatewayForm.from_email,
				from_name: gatewayForm.from_name,
				reply_to_email: selectedProviderSupportsReplyTo.value ? gatewayForm.reply_to_email : '',
				timeout_seconds: gatewayForm.timeout_seconds,
				clear_credentials: gatewayForm.clear_credentials,
			}
			if (!selectedProviderUsesHttpsApi.value) {
				payload.host = gatewayForm.host
				payload.port = gatewayForm.port
				payload.starttls = gatewayForm.starttls
				if (gatewayForm.username) payload.username = gatewayForm.username
				if (gatewayForm.password) payload.password = gatewayForm.password
			} else {
				if (selectedProviderRequiresKeyId.value) payload.key_id = gatewayForm.key_id
				if (gatewayForm.api_token) payload.api_token = gatewayForm.api_token
			}
			const { data } = await CP_Mail.updateGateway(payload)
			if (data?.status !== 'success') throw new Error(data?.error?.message || 'Не удалось сохранить транспорт')
			meta.value.gateway = data.gateway
			fillGatewayForm(data.gateway)
			setMessage('Настройки почтового шлюза сохранены.')
		} catch (e) {
			setMessage(e.response?.data?.error?.message || e.message || 'Не удалось сохранить почтовый шлюз.', true)
		} finally {
			gatewayBusy.value = false
		}
	}

	async function testGateway() {
		if (!gatewayTestEmail.value) return
		gatewayBusy.value = true
		try {
			const { data } = await CP_Mail.testGateway(gatewayTestEmail.value)
			if (data?.status !== 'success') throw new Error(data?.error?.message || 'Проверка почтового транспорта завершилась ошибкой')
			setMessage('Тестовое письмо отправлено через текущий почтовый транспорт.')
		} catch (e) {
			const apiError = e.response?.data?.error
			const message = apiError?.message || e.message || 'Не удалось отправить тестовое письмо.'
			const diagnosticCode = apiError?.details?.provider_error_code || apiError?.details?.transport_code
			setMessage(diagnosticCode ? `${message} Код: ${diagnosticCode}` : message, true)
		} finally {
			gatewayBusy.value = false
		}
	}

	return {
		gatewayBusy, gatewayTestEmail, gatewayForm, gatewayCapabilities, gatewayUsesHttpsApi, currentProviderDefinition, gatewayRequiresKeyId, selectedProviderDefinition, selectedProviderCapabilities, selectedProviderConfiguration, selectedProviderUsesHttpsApi, selectedProviderSupportsMarketing, selectedProviderSupportsReplyTo, selectedProviderRequiresKeyId, selectedProviderApiBaseUrl, fillGatewayForm, saveGateway, testGateway,
	}
}
