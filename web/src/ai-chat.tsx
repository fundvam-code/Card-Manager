import {useEffect, useRef, useState} from 'react'
import type {FormEvent} from 'react'
import {api, message} from './api'
import type {Account, DescriptionSource, PriceResearch} from './api'
import {PriceEvidence} from './pricing'
import {enqueuePhoto, pendingPhotos, removePhoto} from './queue'
import type {PendingPhoto} from './queue'

type PriceMode = 'none' | 'new' | 'used' | 'both'
type Reply = {
  answer: string; explanation: string; observations: string[]; model: string; visual: boolean; ocr: string[];
  book: {title: string | null; author: string | null; isbn: string | null};
  prices: (PriceResearch & {condition: 'new' | 'used'})[];
  sources: (DescriptionSource & {excerpt: string | null})[]; consulted: number[];
}
type Turn = {id: string; prompt: string; status: 'queued' | 'running' | 'ready' | 'failed'; reply: Reply | null; error: string | null}
type Chat = {id: string; photos: string[]; turns: Turn[]}
type ChatLink = {id: string; label: string}

const CHATS = '/api/ai-chats'
const MAX_PHOTOS = 6
const ACTIVE: Turn['status'][] = ['queued', 'running']
const FILE_TYPES = 'image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif'
const chatUrl = (id: string) => `${CHATS}/${id}`
const photoUrl = (chat: string, photo: string) => `${chatUrl(chat)}/photos/${photo}`

export function AIChat({account}: {account: Account}) {
  const [links, setLinks] = useState<ChatLink[]>([])
  const [chatId, setChatId] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState('')
  const nextChat = useRef<string | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    api<ChatLink[]>(CHATS, {signal: controller.signal})
      .then(result => { setLinks(result); setChatId(result[0]?.id ?? null) })
      .catch(error => { if (!controller.signal.aborted) setError(message(error)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [])

  async function start() {
    const id = nextChat.current ?? crypto.randomUUID()
    nextChat.current = id
    setCreating(true)
    setError('')
    try {
      await api<Chat>(chatUrl(id), {method: 'PUT'})
      setLinks(old => [{id, label: 'Новый диалог'}, ...old.filter(entry => entry.id !== id)])
      setChatId(id)
      nextChat.current = null
    } catch (error) {
      setError(message(error))
    } finally {
      setCreating(false)
    }
  }

  function updateLabel(id: string, prompt: string) {
    setLinks(old => old.map(link => link.id === id ? {...link, label: prompt.slice(0, 90)} : link))
  }

  return <>
    <div className="heading chat-title">
      <div><h1>Чат с ИИ</h1><p>Прикрепите снимки книги и задайте вопрос. Обработку выполняет модель на Mac.</p></div>
      <button onClick={start} disabled={loading || creating}>{creating ? 'Создаём…' : 'Новый диалог'}</button>
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    {loading && <p role="status">Загружаем диалоги…</p>}
    {links.length > 0 && <label className="chat-picker">Диалог
      <select value={chatId ?? ''} onChange={event => setChatId(event.target.value)}>
        {links.map(link => <option key={link.id} value={link.id}>{link.label}</option>)}
      </select>
    </label>}
    {chatId && <Conversation key={chatId} id={chatId} account={account} onQuestion={updateLabel} />}
  </>
}

function Conversation({id, account, onQuestion}: {id: string; account: Account; onQuestion: (id: string, prompt: string) => void}) {
  const [chat, setChat] = useState<Chat | null>(null)
  const [pending, setPending] = useState<PendingPhoto[]>([])
  const [pendingLoaded, setPendingLoaded] = useState(false)
  const [prompt, setPrompt] = useState('')
  const [prices, setPrices] = useState<PriceMode>('both')
  const [sending, setSending] = useState(false)
  const [photoBusy, setPhotoBusy] = useState(false)
  const [error, setError] = useState('')
  const [pollError, setPollError] = useState('')
  const [reload, setReload] = useState(0)
  const [selected, setSelected] = useState<string | null>(null)
  const attempt = useRef<{id: string; prompt: string; prices: PriceMode} | null>(null)
  const input = useRef<HTMLInputElement>(null)
  const latest = chat?.turns.at(-1)
  const active = latest ? ACTIVE.includes(latest.status) : false
  const viewed = chat?.turns.find(turn => turn.id === selected && turn.reply) ??
    chat?.turns.slice().reverse().find(turn => turn.reply)

  useEffect(() => {
    const controller = new AbortController()
    api<Chat>(chatUrl(id), {signal: controller.signal}).then(setChat)
      .catch(error => { if (!controller.signal.aborted) setError(message(error)) })
    pendingPhotos(account.id).then(photos => {
      if (!controller.signal.aborted) setPending(photos.filter(photo => photo.chatPhoto && photo.itemId === id))
    }).catch(error => { if (!controller.signal.aborted) setError(message(error)) })
      .finally(() => { if (!controller.signal.aborted) setPendingLoaded(true) })
    return () => controller.abort()
  }, [id, account.id, reload])

  useEffect(() => {
    if (!active) return
    const controller = new AbortController()
    let timer = 0
    async function refresh() {
      try {
        const data = await api<Chat>(chatUrl(id), {signal: controller.signal})
        if (controller.signal.aborted) return
        setChat(previous => previous ? {...previous, turns: data.turns} : data)
        setPollError('')
      } catch (error) {
        if (!controller.signal.aborted) setPollError(message(error))
      }
      if (!controller.signal.aborted) timer = window.setTimeout(refresh, 2700)
    }
    timer = window.setTimeout(refresh, 2700)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [id, active])

  async function sendPhotos(queue: PendingPhoto[]) {
    for (const photo of queue) {
      await api(photoUrl(id, photo.id), {method: 'PUT', body: photo.file})
      setChat(old => old && !old.photos.includes(photo.id) ? {...old, photos: [...old.photos, photo.id]} : old)
      await removePhoto(photo.id)
      setPending(old => old.filter(item => item.id !== photo.id))
    }
  }

  async function changePhotos(action: () => Promise<void>) {
    setPhotoBusy(true)
    setError('')
    try {
      await action()
    } catch (error) {
      setError(message(error))
    } finally {
      setPhotoBusy(false)
    }
  }

  const totalPhotos = new Set([...(chat?.photos ?? []), ...pending.map(photo => photo.id)]).size
  function attach(files: File[]) {
    if (!files.length) return
    if (files.length > MAX_PHOTOS - totalPhotos) {
      setError(`В диалоге можно хранить до ${MAX_PHOTOS} снимков.`)
      return
    }
    void changePhotos(async () => {
      const queue: PendingPhoto[] = []
      for (const file of files) {
        const shot = {id: crypto.randomUUID(), itemId: id, userId: account.id, file, chatPhoto: true}
        await enqueuePhoto(shot)
        setPending(old => [...old, shot])
        queue.push(shot)
      }
      await sendPhotos(queue)
    })
  }

  function detach(photo: string) {
    void changePhotos(async () => {
      await api(photoUrl(id, photo), {method: 'DELETE'})
      await removePhoto(photo)
      setChat(old => old && {...old, photos: old.photos.filter(item => item !== photo)})
      setPending(old => old.filter(item => item.id !== photo))
    })
  }

  async function sendQuestion(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const question = prompt.trim()
    if (!question || active || sending || photoBusy || pending.length) return
    const previous = attempt.current
    const requestId = previous?.prompt === question && previous.prices === prices ? previous.id : crypto.randomUUID()
    attempt.current = {id: requestId, prompt: question, prices}
    setSending(true)
    setError('')
    try {
      const data = await api<Chat>(`${chatUrl(id)}/questions/${requestId}`, {
        method: 'PUT', body: JSON.stringify({prompt: question, prices}),
      })
      setChat(data)
      onQuestion(id, question)
      setPrompt('')
      setSelected(null)
      attempt.current = null
    } catch (error) {
      setError(message(error))
    } finally {
      setSending(false)
    }
  }

  if (!chat) return <section className="panel">
    {error ? <><p className="error" role="alert">{error}</p><button className="secondary" onClick={() => {
      setError(''); setReload(old => old + 1)
    }}>Повторить загрузку диалога</button></> : <p role="status">Открываем диалог…</p>}
  </section>

  function showEvidence(turnId: string) {
    setSelected(turnId)
    window.requestAnimationFrame(() => document.getElementById('chat-response')?.scrollIntoView({block: 'start'}))
  }

  return <div className="chat-grid">
    <div>
      <section className="panel" aria-labelledby="chat-photos">
        <div className="section-head">
          <h2 id="chat-photos">Фотографии <small>{totalPhotos}/{MAX_PHOTOS}</small></h2>
          <button className="secondary" disabled={!pendingLoaded || photoBusy || sending || totalPhotos >= MAX_PHOTOS}
            onClick={() => input.current?.click()}>Добавить фото</button>
          <input ref={input} hidden type="file" multiple accept={FILE_TYPES} aria-label="Выберите фотографии" onChange={event => {
            const files = Array.from(event.currentTarget.files ?? [])
            event.currentTarget.value = ''
            attach(files)
          }} />
        </div>
        {chat.photos.length > 0 && <ul className="photo-grid chat-photos">{chat.photos.map((photo, index) => <li key={photo}>
          <img src={photoUrl(id, photo)} alt={`Снимок ${index + 1}`} />
          <button className="secondary compact" disabled={photoBusy || sending} onClick={() => detach(photo)}
            aria-label={`Убрать снимок ${index + 1}`}>Убрать</button>
        </li>)}</ul>}
        {pending.length > 0 && <div className="chat-pending">
          <p>{photoBusy ? 'Загружаем снимки…' : `Ожидают загрузки: ${pending.length}`}</p>
          <ul>{pending.map(photo => <li key={photo.id}>{photo.file.name}{' '}
            <button className="plain compact" disabled={photoBusy} onClick={() => detach(photo.id)}>Убрать из очереди</button></li>)}</ul>
          <button className="secondary" disabled={photoBusy} onClick={() => changePhotos(() => sendPhotos(pending))}>Повторить загрузку</button>
        </div>}
      </section>
      <section className="panel" aria-labelledby="chat-questions">
        <h2 id="chat-questions">Диалог</h2>
        <div className="chat-turns" aria-live="polite">
          {chat.turns.map(turn => <article key={turn.id} className="chat-turn">
            <p className="chat-question"><strong>Вы</strong><br />{turn.prompt}</p>
            {turn.reply ? <>
              <div className="chat-answer"><strong>{turn.reply.model}</strong>
                <p>{turn.reply.answer.split(/(\[\d{1,2}\])/g).map((part, index) => {
                  const sourceIndex = /^\[(\d{1,2})\]$/.exec(part)
                  const source = sourceIndex && turn.reply?.sources[Number(sourceIndex[1]) - 1]
                  if (!source) return part
                  return source.url ? <a key={index} href={source.url} target="_blank" rel="noreferrer">{part}</a> :
                    <span key={index} title={source.source}>{part}</span>
                })}</p>
                <button className="plain compact" onClick={() => showEvidence(turn.id)}
                  aria-pressed={viewed?.id === turn.id}>Показать разбор ответа</button>
              </div>
            </> : turn.status === 'queued' ? <p role="status">Вопрос ожидает обработки на Mac.</p> :
              turn.status === 'running' ? <p role="status">Mac распознаёт фото и готовит ответ…</p> :
              <p className="error" role="alert">{turn.error ?? 'Ответ получить не удалось.'}</p>}
          </article>)}
        </div>
        {pollError && <p role="status">{pollError}</p>}
        {error && <p className="error" role="alert">{error}</p>}
        <form onSubmit={sendQuestion}>
          <label>Ваш вопрос<textarea rows={3} value={prompt} onChange={event => setPrompt(event.target.value)}
            placeholder="Например, что это за издание и сколько оно стоит?" required maxLength={2000} disabled={sending} /></label>
          <div className="chat-composer">
            <label>Обзор цен<select value={prices} onChange={event => setPrices(event.target.value as PriceMode)} disabled={sending}>
              <option value="both">Новые и букинистика</option>
              <option value="new">Новые</option>
              <option value="used">Букинистика</option>
              <option value="none">Без обзора цен</option>
            </select></label>
            <button disabled={!prompt.trim() || active || sending || photoBusy || !pendingLoaded || pending.length > 0}>
              {sending ? 'Отправляем…' : 'Отправить вопрос'}
            </button>
          </div>
        </form>
      </section>
    </div>
    {viewed?.reply && <Evidence id={viewed.id} reply={viewed.reply} />}
  </div>
}

function Evidence({id, reply}: {id: string; reply: Reply}) {
  const fields = [reply.book.author, reply.book.title, reply.book.isbn && `ISBN ${reply.book.isbn}`].filter(Boolean)
  return <aside className="panel chat-sources" aria-labelledby="chat-response">
    <h2 id="chat-response">Разбор ответа</h2>
    {fields.length > 0 && <p>{fields.join(' · ')}</p>}
    {reply.ocr.length > 0 && <p className="chat-meta">Обработано снимков: {reply.ocr.length}. Вход модели — {reply.visual ? 'фото и OCR' : 'текст OCR'}.</p>}
    {reply.explanation && <section><h3>Краткое обоснование</h3><p>{reply.explanation}</p></section>}
    {reply.observations.length > 0 && <section><h3>Наблюдения</h3><ul>{reply.observations.map((line, index) => <li key={index}>{line}</li>)}</ul></section>}
    {reply.prices.length > 0 && <section><h3>Обзор цен</h3>
      {reply.prices.some(group => group.status === 'found') && <p>Цены предложений на дату поиска. Цена и наличие могут измениться.</p>}
      {reply.prices.map(group => <PriceEvidence key={group.condition} prices={group}
        heading={group.condition === 'new' ? 'Новые экземпляры' : 'Букинистика'} showRange />)}
    </section>}
    <section><h3>Источники</h3>
      {reply.sources.length ? <ol>{reply.sources.map((source, index) => <li id={`source-${id}-${index + 1}`} key={index}>
        {source.url ? <a href={source.url} target="_blank" rel="noreferrer">{source.source}</a> : source.source}
        {reply.consulted.includes(index + 1) && <small> · использован в ответе</small>}
        {source.excerpt && <blockquote>{source.excerpt}</blockquote>}
      </li>)}</ol> : <p>Для этого ответа ссылок нет.</p>}
    </section>
    {reply.ocr.length > 0 && <details><summary>Текст OCR по снимкам</summary>
      {reply.ocr.map((text, index) => <div key={index}><h4>Снимок {index + 1}</h4>
        <p className="recognized-text">{text || 'Текст не распознан.'}</p></div>)}
    </details>}
  </aside>
}
