import { computed } from 'vue'

export function useRegistrationValidation({ formData, errors, currentStep, steps, isLegalEntity, AuthService }) {
	const canProceed = computed(() => {
		switch (currentStep.value) {
			case 0:
				return !!formData.value.entity_type
			case 1:
				return validateStep1()
			case 2:
				return validateStep2()
			case 3:
				return validateStep3()
			default:
				return true
		}
	})

	const canSubmit = computed(() => {
		const agreements = [formData.value.agree_terms, formData.value.agree_privacy]
		if (isLegalEntity.value) {
			agreements.push(formData.value.agree_data_processing)
		}
		return agreements.every(Boolean) && canProceed.value
	})

	const hasAgreementErrors = computed(() => {
		return currentStep.value === steps.value.length - 1 && !canSubmit.value
	})

	// Проверки пароля
	const passwordHasMinLength = computed(() => formData.value.password.length >= 8)
	const passwordHasUppercase = computed(() => /[A-ZА-Я]/.test(formData.value.password))
	const passwordHasLowercase = computed(() => /[a-zа-я]/.test(formData.value.password))
	const passwordHasNumber = computed(() => /\d/.test(formData.value.password))
	const passwordHasSpecial = computed(() => /[!@#$%^&*(),.?":{}|<>]/.test(formData.value.password))

	const passwordStrength = computed(() => {
		let strength = 0
		if (passwordHasMinLength.value) strength += 20
		if (passwordHasUppercase.value) strength += 20
		if (passwordHasLowercase.value) strength += 20
		if (passwordHasNumber.value) strength += 20
		if (passwordHasSpecial.value) strength += 20
		return Math.min(strength, 100)
	})

	const passwordStrengthClass = computed(() => {
		if (passwordStrength.value < 40) return 'weak'
		if (passwordStrength.value < 70) return 'medium'
		return 'strong'
	})

	// Валидация
	const validateStep1 = () => {
		const { full_name, email, phone } = formData.value

		let isValid = true

		if (!full_name.trim()) {
			errors.value.full_name = 'Обязательное поле'
			isValid = false
		}

		if (!email.trim() || errors.value.email) {
			isValid = false
		}

		if (!phone.trim() || errors.value.phone) {
			isValid = false
		}

		return isValid
	}

	const validateStep2 = () => {
		const fields = ['password', 'password_confirmation']
		let isValid = true
		fields.forEach(field => {
			if (!formData.value[field]) {
				errors.value[field] = 'Обязательное поле'
				isValid = false
			}
		})

		if (formData.value.password !== formData.value.password_confirmation) {
			errors.value.password_confirmation = 'Пароли не совпадают'
			isValid = false
		}

		if (formData.value.password && formData.value.password.length < 8) {
			errors.value.password = 'Пароль должен содержать минимум 8 символов'
			isValid = false
		}

		return isValid
	}

	const validateStep3 = () => {
		if (isLegalEntity.value) {
			if (!formData.value.inn) {
				errors.value.inn = 'ИНН обязателен для юрлиц'
				return false
			}
			if (!formData.value.legal_address) {
				errors.value.legal_address = 'Юридический адрес обязателен'
				return false
			}
			if (formData.value.inn && formData.value.inn.length !== 10) {
				errors.value.inn = 'ИНН юрлица должен содержать 10 цифр'
				return false
			}
		}
		return true
	}

	const validateField = (field) => {
		if (!formData.value[field]) {
			errors.value[field] = 'Это поле обязательно'
		} else {
			delete errors.value[field]
		}
	}

	const validateEmail = async () => {
		const email = formData.value.email.trim()
		const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/
		errors.value.email = '';
		if (!email) {
			errors.value.email = 'Email обязателен'
			return
		}

		if (!emailRegex.test(email)) {
			errors.value.email = 'Введите корректный email'
			return
		}

		// Проверка уникальности
		try {
			const response = await AuthService.checkEmail(email);
			if (response.data.status == "error") {
				errors.value.email = response.data.error.message
					? response.data.error.message
					: "Этот email уже зарегистрирован";
			}

		} catch (error) {
			errors.value.email = 'Не удалось проверить email. Повторите попытку.'
			console.error('Ошибка проверки email:', error)
		}
	}

	const validatePhone = async () => {
		const phone = formData.value.phone.replace(/\D/g, '')

		errors.value.phone = ''

		if (!phone) {
			errors.value.phone = 'Телефон обязателен'
			return
		}

		if (phone.length !== 10) {
			errors.value.phone = 'Введите корректный номер телефона'
			return
		}

		try {
			const response = await AuthService.checkPhone(phone)

			if (response.data.status === "error") {
				errors.value.phone = response.data.error.message
					? response.data.error.message
					: "Этот номер телефона уже зарегистрирован"
				return
			}

			// ✅ только если всё ок
			delete errors.value.phone

		} catch (error) {
			errors.value.phone = 'Не удалось проверить номер телефона. Повторите попытку.'
			console.error('Ошибка проверки номера телефона:', error)
		}
	}

	const validatePassword = () => {
		if (!formData.value.password) {
			errors.value.password = 'Пароль обязателен'
		} else if (formData.value.password.length < 8) {
			errors.value.password = 'Минимум 8 символов'
		} else {
			delete errors.value.password
		}
	}

	const validatePasswordConfirmation = () => {
		if (!formData.value.password_confirmation) {
			errors.value.password_confirmation = 'Подтвердите пароль'
		} else if (formData.value.password !== formData.value.password_confirmation) {
			errors.value.password_confirmation = 'Пароли не совпадают'
		} else {
			delete errors.value.password_confirmation
		}
	}

	const validateInn = async () => {
		const inn = formData.value.inn.replace(/\D/g, '')
		if (!inn && isLegalEntity.value) {
			errors.value.inn = 'ИНН обязателен для юрлиц'
		} else if (inn && isLegalEntity.value && inn.length !== 10) {
			errors.value.inn = 'ИНН юрлица должен содержать 10 цифр'
		} else if (inn && !isLegalEntity.value && inn.length !== 12) {
			errors.value.inn = 'ИНН физлица должен содержать 12 цифр'
		}

		if (!inn) return
		if (errors.value.inn) return

		try {
			const response = await AuthService.checkInn(inn);
			if (response.data.status == "error") {
				errors.value.inn = response.data.error.message
					? response.data.error.message
					: "Этот ИНН уже зарегистрирован";
			}
		} catch (error) {
			errors.value.inn = 'Не удалось проверить ИНН. Повторите попытку.'
			console.error('Ошибка проверки ИНН:', error)
		}
	}

	const validateKpp = () => {
		const kpp = formData.value.kpp.replace(/\D/g, '')
		if (kpp && kpp.length !== 9) {
			errors.value.kpp = 'КПП должен содержать 9 цифр'
		} else {
			delete errors.value.kpp
		}
	}

	// Форматирование
	const formatPhone = (event) => {
		let value = event.target.value.replace(/\D/g, '');
		if (value.length >= 10) {
			value = value.slice(0, 10)
			value = `${value.slice(0, 3)} ${value.slice(3, 6)} ${value.slice(6, 8)} ${value.slice(8, 10)}`
		}
		formData.value.phone = value;
	};

	const formatInn = (event) => {
		let value = event.target.value.replace(/\D/g, '')
		if (isLegalEntity.value && value.length > 10) value = value.substring(0, 10)
		if (!isLegalEntity.value && value.length > 12) value = value.substring(0, 12)
		formData.value.inn = value
	}

	const formatKpp = (event) => {
		let value = event.target.value.replace(/\D/g, '')
		if (value.length > 9) value = value.substring(0, 9)
		formData.value.kpp = value
	}

	return {
		canProceed,
		canSubmit,
		hasAgreementErrors,
		passwordHasMinLength,
		passwordHasUppercase,
		passwordHasNumber,
		passwordHasSpecial,
		passwordStrength,
		passwordStrengthClass,
		validateField,
		validateEmail,
		validatePhone,
		validatePassword,
		validatePasswordConfirmation,
		validateInn,
		validateKpp,
		formatPhone,
		formatInn,
		formatKpp,
	}
}
