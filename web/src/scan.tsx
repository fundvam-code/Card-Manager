import {useEffect, useRef, useState} from 'react'
import type {FormEvent} from 'react'
import {api, message} from './api'
import type {Account, Edition} from './api'
import {enqueuePhoto, pendingPhotos, removePhoto} from './queue'
import type {PendingPhoto} from './queue'

const SIDES = [
  ['front', 'Лицевая обложка'], ['back', 'Задняя обложка'], ['spine', 'Корешок'],
  ['fore_edge', 'Передний обрез'], ['head', 'Верхний обрез'], ['tail', 'Нижний обрез'],
  ['title_page', 'Титульный лист'], ['imprint', 'Выходные данные'],
  ['barcode', 'ISBN или штрихкод'], ['defects', 'Дефекты'],
] as const
const LABELS = Object.fromEntries(SIDES) as Record<string, string>
type Side = typeof SIDES[number][0]
type Proposal = Omit<Edition, 'id' | 'title'> & {title: string | null; ocr: Record<string, string>; model: string}
type Scan = {
  id: string
  status: 'draft' | 'queued' | 'running' | 'ready' | 'failed' | 'saved'
  proposal: Proposal | null
  sides: Side[]
  error: string | null
}
const acceptImages = 'image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif'
const scanPath = (id: string) => `/scan/jobs/${id}`

export function ScanPanel({account, onClose, onSaved}: {
  account: Account
  onClose: () => void
  onSaved: (id: string) => Promise<void>
}) {
  const [jobs, setJobs] = useState<Scan[]>([])
  const [job, setJob] = useState<Scan | null>(null)
  const [pending, setPending] = useState<PendingPhoto[]>([])
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [photoVersion, setPhotoVersion] = useState(0)
  const sideRef = useRef<Side>('front')
  const camera = useRef<HTMLInputElement>(null)
  const gallery = useRef<HTMLInputElement>(null)
  const newId = useRef<string | null>(null)

  function updateJob(value: Scan) {
    setJob(value)
    setJobs(old => [value, ...old.filter(item => item.id !== value.id)])
  }

  async function start() {
    setBusy(true)
    setError('')
    try {
      newId.current ??= crypto.randomUUID()
      updateJob(await api<Scan>(scanPath(newId.current), {method: 'PUT'}))
      newId.current = null
      setPending([])
    } catch (error) {
      setError(message(error))
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => {
    let mounted = true
    api<Scan[]>('/scan/jobs').then(values => {
      if (!mounted) return
      setJobs(values)
      setJob(values[0] ?? null)
    }).catch(error => {
      if (mounted) setError(message(error))
    }).finally(() => { if (mounted) setLoading(false) })
    return () => {mounted = false}
  }, [])

  useEffect(() => {
    const id = job?.id
    let mounted = true
    setPending([])
    if (id) {
      pendingPhotos(account.id).then(photos => {
        if (mounted) setPending(photos.filter(p => p.itemId === id && p.captureSide))
      }).catch(error => {if (mounted) setError(message(error))})
    }
    return () => {mounted = false}
  }, [job?.id, account.id])

  useEffect(() => {
    if (!job || !['queued', 'running'].includes(job.status)) return
    const id = job.id
    let mounted = true
    const refresh = () => {
      void api<Scan>(scanPath(id)).then(value => {
        if (mounted) updateJob(value)
      }).catch(error => {
        if (mounted) setError(message(error))
      })
    }
    const timer = window.setInterval(refresh, 3000)
    return () => {mounted = false; window.clearInterval(timer)}
  }, [job?.id, job?.status])

  async function sendPhoto(photo: PendingPhoto) {
    await api(`${scanPath(photo.itemId)}/photos/${photo.captureSide}`, {method: 'PUT', body: photo.file})
    await removePhoto(photo.id)
    setPending(old => old.filter(item => item.id !== photo.id))
    setPhotoVersion(old => old + 1)
    const latest = await api<Scan>(scanPath(photo.itemId))
    updateJob(latest)
  }

  async function attach(file: File | undefined, side: Side) {
    if (!job || !file) return
    const entry = {id: `${job.id}:${side}`, itemId: job.id, userId: account.id, captureSide: side, file}
    setBusy(true)
    setError('')
    try {
      await enqueuePhoto(entry)
      setPending(old => [...old.filter(item => item.id !== entry.id), entry])
      await sendPhoto(entry)
    } catch (error) {
      setError(message(error))
    } finally {
      setBusy(false)
    }
  }

  function choose(side: Side, useCamera: boolean) {
    sideRef.current = side
    ;(useCamera ? camera.current : gallery.current)?.click()
  }

  async function submit() {
    if (!job) return
    setBusy(true)
    setError('')
    try {
      updateJob(await api<Scan>(`${scanPath(job.id)}/submit`, {method: 'POST'}))
    } catch (error) {
      setError(message(error))
    } finally {
      setBusy(false)
    }
  }

  return <section className="panel">
    <div className="section-head">
      <h1>Съёмка книги</h1>
      <button className="secondary compact" disabled={busy} onClick={onClose}>К каталогу</button>
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    {loading ? <p role="status">Открываем съёмку…</p> : <>
      {jobs.length > 1 && <label>Текущая съёмка
        <select disabled={busy} value={job?.id} onChange={event => {
          setJob(jobs.find(value => value.id === event.target.value) ?? null)
          setError('')
        }}>
          {jobs.map((value, index) => <option key={value.id} value={value.id}>
            {value.proposal?.title ?? `Съёмка ${jobs.length - index} · ${LABELS[value.sides[0]] ?? 'новая'}`}
          </option>)}
        </select>
      </label>}
      <div className="scan-controls">
        <button className={job ? 'secondary compact' : undefined} disabled={busy}
          onClick={() => void start()}>{job ? 'Новая съёмка' : 'Начать съёмку'}</button>
      </div>
      {job?.status === 'draft' && <>
        <p>Сними обложку, оборот, корешок и остальные стороны. Для точной карточки добавь титульный лист и выходные данные.</p>
        <p role="status">Сохранено снимков · {job.sides.length}</p>
        <input hidden ref={camera} type="file" accept="image/*" capture="environment"
          onChange={event => {void attach(event.currentTarget.files?.[0], sideRef.current); event.currentTarget.value = ''}} />
        <input hidden ref={gallery} type="file" accept={acceptImages}
          onChange={event => {void attach(event.currentTarget.files?.[0], sideRef.current); event.currentTarget.value = ''}} />
        <ul className="scan-shots">
          {SIDES.map(([side, label]) => {
            const waiting = pending.find(photo => photo.captureSide === side)
            return <li key={side}>
              <strong>{label}</strong>
              {job.sides.includes(side) && <img src={`${scanPath(job.id)}/photos/${side}?v=${photoVersion}`} alt={label} />}
              <div className="photo-buttons">
                <button className="secondary compact" disabled={busy} onClick={() => choose(side, true)} aria-label={`Снять: ${label}`}>Снять</button>
                <button className="secondary compact" disabled={busy} onClick={() => choose(side, false)} aria-label={`Из галереи: ${label}`}>Галерея</button>
              </div>
              {waiting && <div>
                <small>Ожидает отправки</small>
                <button className="plain" disabled={busy} onClick={async () => {
                  setBusy(true)
                  setError('')
                  try {await sendPhoto(waiting)} catch (error) {setError(message(error))}
                  finally {setBusy(false)}
                }}>Повторить</button>
                <button className="plain" disabled={busy} onClick={async () => {
                  try {
                    await removePhoto(waiting.id)
                    setPending(old => old.filter(photo => photo.id !== waiting.id))
                  } catch (error) {setError(message(error))}
                }}>Убрать из очереди</button>
              </div>}
            </li>
          })}
        </ul>
        <button disabled={busy || !job.sides.length || pending.length > 0} onClick={() => void submit()}>
          Отправить на распознавание
        </button>
      </>}
      {job?.status === 'queued' && <p className="notice" role="status">Снимки сохранены. Ожидаем обработчик на Mac.</p>}
      {job?.status === 'running' && <p className="notice" role="status">Mac распознаёт снимки и собирает карточку.</p>}
      {job?.status === 'failed' && <div className="error" role="alert">
        <p>{job.error}</p>
        <button className="secondary" disabled={busy} onClick={() => void submit()}>Повторить распознавание</button>
      </div>}
      {job?.status === 'ready' && job.proposal && <Review key={job.id}
        job={job} proposal={job.proposal} onSaved={onSaved} onBusy={setBusy} />}
    </>}
  </section>
}

function Review({job, proposal, onSaved, onBusy}: {
  job: Scan; proposal: Proposal; onSaved: (id: string) => Promise<void>; onBusy: (value: boolean) => void
}) {
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    const clean = (key: string) => String(fields.get(key) ?? '').trim()
    const text = (key: string) => clean(key) || null
    const number = (key: string) => clean(key) ? Number(clean(key)) : null
    setSaving(true)
    onBusy(true)
    setError('')
    try {
      const result = await api<{id: string}>(`${scanPath(job.id)}/accept`, {method: 'POST', body: JSON.stringify({
        edition: {
          title: clean('title'), author: text('author'), isbn: text('isbn'), publisher: text('publisher'),
          year: number('year'), pages: number('pages'), binding: text('binding'),
        },
        condition: clean('condition'), location: clean('location'), quantity: Number(clean('quantity')),
      })})
      await onSaved(result.id)
    } catch (error) {
      setError(message(error))
    } finally {
      setSaving(false)
      onBusy(false)
    }
  }

  return <>
    <h2>Черновик карточки</h2>
    <p>Проверь распознанные поля по снимкам и укажи, где хранится книга.</p>
    <div className="photo-grid">
      {job.sides.map(side => <img key={side} src={`${scanPath(job.id)}/photos/${side}`} alt={LABELS[side]} />)}
    </div>
    <form onSubmit={save}>
      <div className="fields">
        <label>Название<input name="title" defaultValue={proposal.title ?? ''} maxLength={240} required /></label>
        <label>Автор<input name="author" defaultValue={proposal.author ?? ''} maxLength={180} /></label>
        <label>ISBN<input name="isbn" defaultValue={proposal.isbn ?? ''} maxLength={32} /></label>
        <label>Издательство<input name="publisher" defaultValue={proposal.publisher ?? ''} maxLength={180} /></label>
        <label>Год<input name="year" type="number" defaultValue={proposal.year ?? ''} min={1} max={2100} /></label>
        <label>Переплёт<input name="binding" defaultValue={proposal.binding ?? ''} maxLength={80} /></label>
        <label>Страниц<input name="pages" type="number" defaultValue={proposal.pages ?? ''} min={1} max={100000} /></label>
        <label>Состояние<input name="condition" maxLength={240} required /></label>
        <label>Место хранения<input name="location" maxLength={160} required /></label>
        <label>Остаток, шт.<input name="quantity" type="number" defaultValue={1} min={0} max={1000000} required /></label>
      </div>
      {Object.values(proposal.ocr).some(Boolean) && <details>
        <summary>Текст, прочитанный со снимков</summary>
        {Object.entries(proposal.ocr).map(([side, text]) => text && <section key={side}>
          <strong>{LABELS[side]}</strong><p className="recognized-text">{text}</p>
        </section>)}
      </details>}
      {error && <p className="error" role="alert">{error}</p>}
      <div><button disabled={saving}>{saving ? 'Сохраняем…' : 'Сохранить карточку'}</button></div>
    </form>
  </>
}
