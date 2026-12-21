export const attributeTypes = {
  string: 'Текст', enum: 'Список', number: 'Число', boolean: 'Да/нет', color: 'Цвет', date: 'Дата',
}

export function validAttribute(item) {
  if (typeof item?.attribute_id !== 'string' || item.attribute_id === ''
    || typeof item.slug !== 'string' || item.slug === '' || !Object.hasOwn(attributeTypes, item.type)
    || (item.unit !== null && typeof item.unit !== 'string')
    || typeof item.multiple !== 'boolean' || !Number.isInteger(item.position) || item.position < 0
    || (!item.multiple && item.position !== 0)) return false
  const { type, value } = item
  if (type === 'boolean') return typeof value === 'boolean'
  if (type === 'number') return typeof value === 'string' && /^-?\d+(\.\d+)?$/.test(value)
  if (type === 'date') return typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value)
  if (type === 'string') return typeof value === 'string' && value.trim() !== ''
  if (type === 'color' && typeof value === 'string') return /^#[\da-f]{6}$/i.test(value)
  return (type === 'enum' || type === 'color') && typeof value?.id === 'string' && value.id !== ''
    && typeof value.label === 'string' && value.label.trim() !== ''
}

export function validEffectiveAttribute(item) {
  return validAttribute(item) && ['product', 'offer'].includes(item.source)
    && typeof item.allow_offer_override === 'boolean' && typeof item.policy_conflict === 'boolean'
}

export function formatAttribute({ type, value }) {
  if (type === 'boolean') return value ? 'Да' : 'Нет'
  if (type === 'number') return value.replace('.', ',') // Decimal не проходит через JS Number.
  if (type === 'date') return value.split('-').reverse().join('.')
  return typeof value === 'string' ? value : value.label
}
