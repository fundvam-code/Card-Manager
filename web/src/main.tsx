import {useEffect, useRef, useState} from 'react'
import type {FormEvent} from 'react'
import {createRoot} from 'react-dom/client'
import {api, message, photoUrl, RequestError} from './api'
import type {Account, Edition, Stock} from './api'
import {enqueuePhoto, pendingPhotos, removePhoto} from './queue'
import type {PendingPhoto} from './queue'
import {ScanPanel} from './scan'
import {AIChat} from './ai-chat'
import {DescriptionAttribution, PriceEvidence} from './pricing'
import './style.css'

const PAGE_SIZE = 24

function App() {
  const chatPage = window.location.pathname === '/ai-chat'
  const [account, setAccount] = useState<Account | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    api<Account>('/auth/me')
      .then(setAccount)
      .catch(error => {
        if (!(error instanceof RequestError) || error.status !== 401) setError(message(error))
      })
      .finally(() => setLoading(false))
  }, [])

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    setBusy(true)
    setError('')
    try {
      setAccount(await api<Account>('/auth/login', {
        method: 'POST', body: JSON.stringify({username: values.get('username'), password: values.get('password')}),
      }))
    } catch (error) {
      setError(error instanceof RequestError && error.status === 401 ? 'Проверьте логин и пароль.' : message(error))
    } finally {
      setBusy(false)
    }
  }

  async function logout() {
    try {
      await api('/auth/logout', {method: 'POST'})
      setAccount(null)
      setError('')
    } catch (error) {
      setError(message(error))
    }
  }

  return <>
    <header className="top">
      <div className="top-inner">
        <span className="brand">Card Manager</span>
        {account && <>
          <nav className="top-nav" aria-label="Разделы Card Manager">
            <a href="/" aria-current={!chatPage ? 'page' : undefined}>Каталог</a>
            <a href="/ai-chat" aria-current={chatPage ? 'page' : undefined}>Чат с ИИ</a>
          </nav>
          <button className="secondary compact" onClick={logout}>Выйти</button>
        </>}
      </div>
    </header>
    <main>
      {error && <p className="error" role="alert">{error}</p>}
      {loading ? <p role="status">Проверяем вход…</p> : account ?
        (chatPage ? <AIChat key={account.id} account={account} /> : <Catalog key={account.id} account={account} />) :
        <section className="panel login">
          <h1>Вход</h1>
          <form onSubmit={login}>
            <label>Логин<input name="username" autoComplete="username" maxLength={64} required /></label>
            <label>Пароль<input name="password" type="password" autoComplete="current-password" maxLength={256} required /></label>
            <button disabled={busy}>{busy ? 'Входим…' : 'Войти'}</button>
          </form>
        </section>}
    </main>
  </>
}

function Catalog({account}: {account: Account}) {
  const [scanning, setScanning] = useState(false)
  const [scanToOpen, setScanToOpen] = useState<string | null>(null)
  const [rerunState, setRerunState] = useState<string | null>(null)
  const [rerunBusy, setRerunBusy] = useState(false)
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(0)
  const [items, setItems] = useState<Stock[]>([])
  const [more, setMore] = useState(false)
  const [revision, setRevision] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [editing, setEditing] = useState<Stock | 'new' | null>(null)
  const [pending, setPending] = useState<PendingPhoto[]>([])
  const [sending, setSending] = useState(false)
  const [notice, setNotice] = useState('')
  const photoInput = useRef<HTMLInputElement>(null)
  const cameraInput = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    const timer = window.setTimeout(async () => {
      try {
        const params = new URLSearchParams({q: query, offset: String(page * PAGE_SIZE), limit: String(PAGE_SIZE + 1)})
        const result = await api<Stock[]>(`/catalog/items?${params}`, {signal: controller.signal})
        setItems(result.slice(0, PAGE_SIZE))
        setMore(result.length > PAGE_SIZE)
        setError('')
      } catch (error) {
        if (!controller.signal.aborted) setError(message(error))
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    }, 170)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [query, page, revision])

  useEffect(() => {
    pendingPhotos(account.id).then(photos => setPending(photos.filter(photo => !photo.captureSide && !photo.chatPhoto))).catch(error => setNotice(message(error)))
  }, [account.id])

  async function refreshItem(id: string) {
    const result = await api<Stock>(`/catalog/items/${id}`)
    setEditing(old => typeof old === 'object' && old?.id === id ? result : old)
  }

  async function sendQueue(queue: PendingPhoto[]) {
    setSending(true)
    setNotice('')
    const updated = new Set<string>()
    try {
      for (const photo of queue) {
        await api(photoUrl(photo.itemId, photo.id), {method: 'PUT', body: photo.file})
        await removePhoto(photo.id)
        setPending(old => old.filter(item => item.id !== photo.id))
        updated.add(photo.itemId)
      }
      setNotice('Фотографии загружены.')
    } catch (error) {
      setNotice(`${message(error)} Оставшиеся снимки доступны для повторной отправки.`)
    } finally {
      setSending(false)
      if (updated.size) setRevision(old => old + 1)
      for (const id of updated) {
        if (typeof editing === 'object' && editing?.id === id) {
          await refreshItem(id).catch(error => setNotice(message(error)))
        }
      }
    }
  }

  async function attachFiles(itemId: string, files: File[]) {
    if (!files.length) return
    setNotice('')
    const added: PendingPhoto[] = []
    try {
      for (const file of files) {
        if (file.size > 12 * 1024 * 1024) throw new Error('Максимальный размер одного фото — 12 МБ.')
        const photo = {id: crypto.randomUUID(), itemId, userId: account.id, file}
        await enqueuePhoto(photo)
        added.push(photo)
        setPending(old => [...old, photo])
      }
    } catch (error) {
      setNotice(message(error))
      return
    }
    await sendQueue(added)
  }

  const active = editing && editing !== 'new' ? editing : null
  const activeId = active?.id
  useEffect(() => {
    const controller = new AbortController()
    setRerunState(null)
    if (activeId) {
      void api<{status: string}>(`/scan/jobs/${activeId}`, {signal: controller.signal})
        .then(value => {if (!controller.signal.aborted) setRerunState(value.status)})
        .catch(() => {})
    }
    return () => controller.abort()
  }, [activeId, scanning])

  async function openRerun(id: string) {
    if (rerunState === 'saved' &&
        !window.confirm('Обработать сохранённые фото и обновить карточку?')) return
    setRerunBusy(true)
    setNotice('')
    try {
      if (rerunState === 'saved') await api(`/scan/jobs/${id}/rerun`, {
        method: 'POST', body: JSON.stringify({auto_save: true}),
      })
      setScanToOpen(id)
      setScanning(true)
    } catch (error) {
      setNotice(message(error))
    } finally {
      setRerunBusy(false)
    }
  }

  if (scanning) return <ScanPanel account={account} initialId={scanToOpen}
    onClose={() => {setScanToOpen(null); setScanning(false); setRevision(old => old + 1)}}
    onSaved={async id => {
      const item = await api<Stock>(`/catalog/items/${id}`)
      setEditing(item)
      setRevision(old => old + 1)
      setScanToOpen(null)
      setScanning(false)
    }} />

  return <>
    <section className="heading">
      <div><h1>Каталог книг</h1><p>Карточки, места хранения и остатки</p></div>
      {!editing && <div className="photo-buttons">
        <button onClick={() => setScanning(true)}>Снять книгу</button>
        <button className="secondary" onClick={() => {setEditing('new'); setNotice('')}}>Добавить вручную</button>
      </div>}
    </section>
    {notice && <p className="notice" role="status">{notice}</p>}
    {pending.length > 0 && <section className="panel queue" aria-label="Фото к отправке">
      <strong>Фото к отправке · {pending.length}</strong>
      <button className="secondary compact" onClick={() => void sendQueue(pending)} disabled={sending}>
        {sending ? 'Отправляем…' : 'Повторить отправку'}
      </button>
      <ul>
        {pending.map(photo => <li key={photo.id}>{photo.file.name}
          <button className="plain" disabled={sending} onClick={() => {
            void removePhoto(photo.id).then(() => setPending(old => old.filter(item => item.id !== photo.id)))
              .catch(error => setNotice(message(error)))
          }}>Убрать из очереди</button>
        </li>)}
      </ul>
    </section>}
    {editing ? <section className="panel">
      <div className="section-head">
        <h2>{active ? active.edition.title ?? 'Без названия' : 'Новая карточка'}</h2>
        <div className="photo-buttons">
          {active && rerunState && rerunState !== 'draft' && <button className="secondary compact" disabled={rerunBusy}
            onClick={() => void openRerun(active.id)}>
            {rerunState === 'saved' ? 'Прогнать ИИ заново' : 'Открыть прогон ИИ'}
          </button>}
          <button className="secondary compact" onClick={() => setEditing(null)}>К каталогу</button>
        </div>
      </div>
      {active?.edition.description && <>
        <p className="recognized-text">{active.edition.description}</p>
        <DescriptionAttribution source={active.edition.description_source} />
      </>}
      {active && <PriceEvidence prices={active.price_research} />}
      <StockForm key={active ? `${active.id}:${active.version}` : 'new'} item={active}
        onSaved={saved => {setEditing(saved); setRevision(old => old + 1)}}
        onReload={() => active && refreshItem(active.id).catch(error => setNotice(message(error)))} />
      {active && <section className="photos">
        <div className="section-head"><h3>Фотографии</h3>
          <div className="photo-buttons">
            <button className="secondary compact" disabled={sending} onClick={() => cameraInput.current?.click()}>Снять фото</button>
            <button className="secondary compact" disabled={sending} onClick={() => photoInput.current?.click()}>Из галереи</button>
          </div>
          <input hidden ref={cameraInput} type="file" accept="image/*" capture="environment"
            onChange={event => {void attachFiles(active.id, Array.from(event.currentTarget.files ?? [])); event.currentTarget.value = ''}} />
          <input hidden ref={photoInput} type="file" accept="image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif" multiple
            onChange={event => {void attachFiles(active.id, Array.from(event.currentTarget.files ?? [])); event.currentTarget.value = ''}} />
        </div>
        {active.photo_ids.length ? <div className="photo-grid">
          {active.photo_ids.map((id, index) => <a key={id} href={photoUrl(active.id, id)} target="_blank" rel="noreferrer">
            <img alt={`Фотография книги ${index + 1}`} src={photoUrl(active.id, id, true)} />
          </a>)}
        </div> : <p>Поддерживаются JPEG, PNG, WebP и HEIC до 12 МБ.</p>}
      </section>}
    </section> : <>
      <label className="search">Поиск
        <input type="search" value={query} maxLength={240} placeholder="Название, автор, ISBN или место хранения"
          onChange={event => {setQuery(event.target.value); setPage(0)}} />
      </label>
      {error && <p className="error" role="alert">{error}</p>}
      {loading && <p role="status">Загружаем каталог…</p>}
      {!loading && !error && items.length === 0 &&
        <p className="panel">{query ? 'По этому запросу книги не найдены.' : 'Каталог пуст. Добавьте первую книгу.'}</p>}
      {!error && <ul className="catalog">
        {items.map(item => <li className="entry" key={item.id}>
          {item.photo_ids[0] && <img className="cover" alt="" loading="lazy" src={photoUrl(item.id, item.photo_ids[0], true)} />}
          <div className="entry-main">
            <button className="entry-title" onClick={() => {setEditing(item); setNotice('')}}>{item.edition.title ?? 'Без названия'}</button>
            {item.edition.author && <p>{item.edition.author}</p>}
            <p>{[item.location, item.condition].filter(Boolean).join(' · ')}</p>
          </div>
          {item.quantity !== null && <span className="quantity">{item.quantity} шт.</span>}
        </li>)}
      </ul>}
      {(page > 0 || more) && <nav className="pagination" aria-label="Страницы каталога">
        <button className="secondary compact" disabled={!page || loading} onClick={() => setPage(old => old - 1)}>Назад</button>
        <span>Страница {page + 1}</span>
        <button className="secondary compact" disabled={!more || loading} onClick={() => setPage(old => old + 1)}>Дальше</button>
      </nav>}
    </>}
  </>
}

function StockForm({item, onSaved, onReload}: {
  item: Stock | null
  onSaved: (item: Stock) => void
  onReload: () => void
}) {
  const [title, setTitle] = useState('')
  const [isbn, setIsbn] = useState('')
  const [edition, setEdition] = useState<Edition | null>(null)
  const [matches, setMatches] = useState<Edition[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState(false)
  const operation = useRef<{id: string; body: string} | null>(null)

  useEffect(() => {
    const query = (isbn.trim() || title.trim())
    if (item || edition || query.length < 2) {
      setMatches([])
      return
    }
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      void api<Edition[]>(`/catalog/editions?q=${encodeURIComponent(query)}`, {signal: controller.signal})
        .then(setMatches).catch(() => {if (!controller.signal.aborted) setMatches([])})
    }, 250)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [title, isbn, item, edition])

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    const input = {
      condition: String(values.get('condition')), location: String(values.get('location')),
      quantity: Number(values.get('quantity')),
    }
    const text = (name: string) => String(values.get(name) ?? '').trim() || null
    const number = (name: string) => text(name) === null ? null : Number(text(name))
    const payload = item ? {...input, version: item.version} :
      edition ? {...input, edition_id: edition.id} :
      {...input, edition: {
        title, isbn: isbn.trim() || null, author: text('author'), publisher: text('publisher'),
        year: number('year'), binding: text('binding'), pages: number('pages'),
      }}
    const body = JSON.stringify(payload)
    let id = item?.id
    if (!id) {
      if (operation.current && operation.current.body !== body) {
        setError('Повторите сохранение с исходными данными. После этого можно изменить остаток.')
        return
      }
      operation.current ??= {id: crypto.randomUUID(), body}
      id = operation.current.id
    }
    setBusy(true)
    setError('')
    try {
      onSaved(await api<Stock>(`/catalog/items/${id}`, {method: item ? 'PATCH' : 'PUT', body}))
    } catch (error) {
      setError(message(error))
      const rejected = error instanceof RequestError && error.status < 500
      if (rejected) operation.current = null
      setConflict(Boolean(item && error instanceof RequestError && error.status === 409))
    } finally {
      setBusy(false)
    }
  }

  const savedEdition = item?.edition ?? edition
  return <form onSubmit={save}>
    {savedEdition ? <div className="edition">
      <strong>{savedEdition.title ?? 'Без названия'}</strong>
      <p>{[savedEdition.author, savedEdition.publisher, savedEdition.year, savedEdition.isbn].filter(Boolean).join(' · ')}</p>
      {!item && <button type="button" className="plain" onClick={() => setEdition(null)}>Заполнить другое издание</button>}
    </div> : <>
      <div className="fields">
        <label>Название<input required maxLength={240} value={title} onChange={event => setTitle(event.target.value)} /></label>
        <label>ISBN<input maxLength={32} value={isbn} onChange={event => setIsbn(event.target.value)} /></label>
      </div>
      {matches.length > 0 && <section className="edition">
        <strong>Похожие издания в каталоге</strong>
        <ul>{matches.map(match => <li key={match.id}><button type="button" className="plain" onClick={() => setEdition(match)}>
          {[match.title, match.author, match.year, match.isbn].filter(Boolean).join(' · ')}
        </button></li>)}</ul>
      </section>}
      <div className="fields">
        <label>Автор<input name="author" maxLength={180} /></label>
        <label>Издательство<input name="publisher" maxLength={180} /></label>
        <label>Год<input name="year" type="number" min={1} max={2100} /></label>
        <label>Переплёт<input name="binding" maxLength={80} /></label>
        <label>Страниц<input name="pages" type="number" min={1} max={100000} /></label>
      </div>
    </>}
    <div className="fields">
      <label>Состояние<input name="condition" maxLength={240} defaultValue={item?.condition ?? ''} required /></label>
      <label>Место хранения<input name="location" maxLength={160} defaultValue={item?.location ?? ''} required /></label>
      <label>Остаток, шт.<input name="quantity" type="number" min={0} max={1000000} defaultValue={item ? item.quantity ?? '' : 1} required /></label>
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    <div className="actions">
      <button disabled={busy || conflict}>{busy ? 'Сохраняем…' : item ? 'Сохранить остаток' : 'Создать карточку'}</button>
      {conflict && <button type="button" className="secondary" onClick={onReload}>Загрузить актуальную карточку</button>}
    </div>
  </form>
}

createRoot(document.getElementById('root')!).render(<App />)
