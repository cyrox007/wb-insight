import test from 'node:test'
import assert from 'node:assert/strict'
import { ref, computed } from 'vue'
import { useRegistrationValidation } from '../src/composables/useRegistrationValidation.js'

function harness(factory = useRegistrationValidation) {
  const calls = []
  const responses = {}
  const formData = ref({
    entity_type: '', full_name: '', email: '', phone: '', password: '',
    password_confirmation: '', inn: '', kpp: '', legal_address: '',
    agree_terms: false, agree_privacy: false, agree_data_processing: false,
  })
  const errors = ref({})
  const currentStep = ref(0)
  const steps = ref([0, 1, 2, 3, 4])
  const isLegalEntity = computed(() => formData.value.entity_type === 'legal_entity')
  const AuthService = Object.fromEntries(['checkEmail', 'checkPhone', 'checkInn'].map(name =>
    [name, async value => {
      calls.push([name, value])
      if (responses[name] instanceof Error) throw responses[name]
      return { data: responses[name] || { status: 'success' } }
    }]))
  const validation = factory({ formData, errors, currentStep, steps, isLegalEntity, AuthService })
  return { ...validation, formData, errors, currentStep, calls, responses }
}

test('Шаги, обязательные поля, пароль и независимость экземпляров', () => {
  const a = harness()
  const b = harness()
  assert.equal(a.canProceed.value, false)
  a.formData.value.entity_type = 'individual'
  assert.equal(a.canProceed.value, true)
  a.currentStep.value = 1
  assert.equal(a.canProceed.value, false)
  assert.equal(a.errors.value.full_name, 'Обязательное поле')
  Object.assign(a.formData.value, { full_name: 'Тест', email: 'test@example.org', phone: '999 123 45 67' })
  a.validateField('full_name')
  assert.equal(a.canProceed.value, true)
  a.currentStep.value = 2
  a.formData.value.password = 'Abcdef1!'
  a.formData.value.password_confirmation = 'другой'
  assert.equal(a.canProceed.value, false)
  assert.equal(a.passwordStrength.value, 100)
  assert.equal(a.passwordStrengthClass.value, 'strong')
  a.formData.value.password_confirmation = 'Abcdef1!'
  a.validatePasswordConfirmation()
  assert.equal(a.canProceed.value, true)
  assert.equal(b.formData.value.password, '')
  assert.deepEqual(b.errors.value, {})
})

test('Email: формат, нормализация, конфликт и ошибка сети', async () => {
  const a = harness()
  a.formData.value.email = 'не email'
  await a.validateEmail()
  assert.equal(a.errors.value.email, 'Введите корректный email')
  assert.deepEqual(a.calls, [])
  a.formData.value.email = ' test@example.org '
  a.responses.checkEmail = { status: 'error', error: { message: 'Занят' } }
  await a.validateEmail()
  assert.deepEqual(a.calls[0], ['checkEmail', 'test@example.org'])
  assert.equal(a.errors.value.email, 'Занят')
  a.responses.checkEmail = new Error('Сеть недоступна')
  await a.validateEmail()
  assert.equal(a.errors.value.email, 'Не удалось проверить email. Повторите попытку.')
})

test('Телефон: десять цифр, запрос без префикса, сброс ошибки и ошибка сети', async () => {
  const a = harness()
  a.formatPhone({ target: { value: '999123456789' } })
  assert.equal(a.formData.value.phone, '999 123 45 67')
  await a.validatePhone()
  assert.deepEqual(a.calls[0], ['checkPhone', '9991234567'])
  assert.equal(a.errors.value.phone, undefined)
  a.responses.checkPhone = { status: 'error', error: {} }
  await a.validatePhone()
  assert.equal(a.errors.value.phone, 'Этот номер телефона уже зарегистрирован')
  a.responses.checkPhone = new Error('Сеть недоступна')
  await a.validatePhone()
  assert.equal(a.errors.value.phone, 'Не удалось проверить номер телефона. Повторите попытку.')
})

test('Реквизиты: обязательность для юрлица, длина ИНН и КПП, запрос ИНН', async () => {
  const a = harness()
  a.currentStep.value = 3
  a.formData.value.entity_type = 'legal_entity'
  assert.equal(a.canProceed.value, false)
  assert.equal(a.errors.value.inn, 'ИНН обязателен для юрлиц')
  a.formatInn({ target: { value: '770708389399' } })
  a.formatKpp({ target: { value: '77070100199' } })
  assert.equal(a.formData.value.inn, '7707083893')
  assert.equal(a.formData.value.kpp, '770701001')
  a.validateField('inn')
  a.formData.value.legal_address = 'Тестовый адрес'
  assert.equal(a.canProceed.value, true)
  await a.validateInn()
  assert.deepEqual(a.calls[0], ['checkInn', '7707083893'])
  a.responses.checkInn = new Error('Сеть недоступна')
  await a.validateInn()
  assert.equal(a.errors.value.inn, 'Не удалось проверить ИНН. Повторите попытку.')
  const b = harness()
  b.formData.value.entity_type = 'individual'
  b.formatInn({ target: { value: '1234567890129' } })
  assert.equal(b.formData.value.inn, '123456789012')
})

test('Согласия: два обязательных для физлица, три для организации', () => {
  const a = harness()
  a.currentStep.value = 4
  a.formData.value.entity_type = 'individual'
  assert.equal(a.canSubmit.value, false)
  assert.equal(a.hasAgreementErrors.value, true)
  a.formData.value.agree_terms = true
  a.formData.value.agree_privacy = true
  assert.equal(a.canSubmit.value, true)
  assert.equal(a.hasAgreementErrors.value, false)
  a.formData.value.entity_type = 'legal_entity'
  assert.equal(a.canSubmit.value, false)
  a.formData.value.agree_data_processing = true
  assert.equal(a.canSubmit.value, true)
  a.formData.value.agree_privacy = false
  assert.equal(a.canSubmit.value, false)
})
