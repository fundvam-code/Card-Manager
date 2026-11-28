export type Account = {id: number; username: string; role: string}
export type DescriptionSource = {
  source: string; url?: string | null; edition_id?: string | null
}

export type Edition = {
  id: string
  title: string | null
  author: string | null
  isbn: string | null
  publisher: string | null
  year: number | null
  binding: string | null
  pages: number | null
  description: string | null
  description_source: DescriptionSource | null
}
export type PriceResearch = {
  status: 'found' | 'not_found' | 'disabled' | 'unavailable' | 'identity_changed'
  checked_on: string | null
  median_rub: number | null
  offers: {source: string; url: string; price_rub: number; condition: 'new' | 'used'}[]
}

export type Stock = {
  id: string
  version: number
  condition: string | null
  location: string | null
  quantity: number | null
  edition: Edition
  photo_ids: string[]
  price_research: PriceResearch | null
}
export class RequestError extends Error {
  constructor(message: string, public status: number) { super(message) }
}
export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  headers.set('X-Card-Manager-Request', '1')
  if (typeof options.body === 'string') headers.set('Content-Type', 'application/json')
  const response = await fetch(path, {...options, headers, cache: 'no-store'})
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    const detail = body.detail
    const message = typeof detail === 'string' ? detail : detail?.[0]?.msg
    throw new RequestError(message ?? `Запрос не выполнен (HTTP ${response.status})`, response.status)
  }
  return response.status === 204 ? undefined as T : response.json()
}
export function message(error: unknown) {
  return error instanceof TypeError ? 'Проверьте подключение к Card Manager.' :
    error instanceof Error ? error.message : 'Не удалось выполнить действие.'
}
export function photoUrl(item: string, photo: string, thumbnail = false) {
  return `/catalog/items/${item}/photos/${photo}${thumbnail ? '?thumbnail=true' : ''}`
}
