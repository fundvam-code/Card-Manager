import {useEffect, useRef, useState} from 'react'
import type {FormEvent} from 'react'
import {api, message} from './api'
import type {Account, Edition, PriceResearch} from './api'
import {DescriptionAttribution, PriceEvidence} from './pricing'
import {enqueuePhoto, pendingPhotos, removePhoto} from './queue'
import type {PendingPhoto} from './queue'

const SIDES = [
  ['front', 'Передняя обложка'], ['fore_edge', 'Торец'], ['back', 'Задняя обложка'],
  ['imprint', 'Информационная страница'], ['title_page', 'Титульная страница'],
  ['last_page', 'Последняя страница'], ['contents', 'Оглавление'],
] as const
const DAMAGE = ['defects', 'Повреждения'] as const
const LABELS = Object.fromEntries([
  ...SIDES, DAMAGE, ['spine', 'Корешок'], ['head', 'Верхний обрез'],
  ['tail', 'Нижний обрез'], ['barcode', 'ISBN или штрихкод'],
]) as Record<string, string>
type Side = typeof SIDES[number][0] | typeof DAMAGE[0]
type Shot = {side: string; id: string}
type Proposal = Omit<Edition, 'id' | 'title'> & {
  title: string | null; ocr: Record<string, string>; model: string; price_research: PriceResearch | null
}
type Scan = {
  id: string
  status: 'draft' | 'queued' | 'running' | 'ready' | 'failed' | 'saved'
  proposal: Proposal | null
  sides: string[]
  photos: Shot[]
  has_damage: boolean | null
  auto_save: boolean
  stock: {condition: string | null; location: string | null; quantity: number | null} | null
  error: string | null
}
const PRIMARY_PHOTO = '00000000-0000-0000-0000-000000000000'
const MAX_DAMAGE_PHOTOS = 12
const acceptImages = 'image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif'
const scanPath = (id: string) => `/scan/jobs/${id}`
const shotPath = (jobId: string, side: string, id = PRIMARY_PHOTO) =>
  `${scanPath(jobId)}/photos/${side}/${id}`

export function ScanPanel({account, initialId, onClose, onSaved}: {
  account: Account
  initialId: string | null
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
  const [noDamage, setNoDamage] = useState(false)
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
      setNoDamage(false)
    } catch (error) {
      setError(message(error))
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => {
    let mounted = true
    Promise.all([api<Scan[]>('/scan/jobs'), initialId ? api<Scan>(scanPath(initialId)) : null]).then(([values, opened]) => {
      if (!mounted) return
      const selected = opened ?? values[0]
      setJobs(opened ? [opened, ...values.filter(value => value.id !== opened.id)] : values)
      setJob(selected ?? null)
      setNoDamage(selected?.has_damage === false)
    }).catch(error => {
      if (mounted) setError(message(error))
    }).finally(() => { if (mounted) setLoading(false) })
    return () => {mounted = false}
  }, [initialId])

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
    let timer: number
    async function refresh() {
      try {
        const value = await api<Scan>(scanPath(id))
        if (!mounted) return
        updateJob(value)
        setError('')
        if (!['queued', 'running'].includes(value.status)) return
      } catch (error) {
        if (mounted) setError(message(error))
      }
      if (mounted) timer = window.setTimeout(refresh, 3000)
    }
    timer = window.setTimeout(refresh, 3000)
    return () => {mounted = false; window.clearInterval(timer)}
  }, [job?.id, job?.status])

  async function sendPhoto(photo: PendingPhoto) {
    await api(shotPath(photo.itemId, photo.captureSide!, photo.capturePhotoId), {method: 'PUT', body: photo.file})
    await removePhoto(photo.id)
    setPending(old => old.filter(item => item.id !== photo.id))
    setPhotoVersion(old => old + 1)
    const latest = await api<Scan>(scanPath(photo.itemId))
    updateJob(latest)
  }

  async function attach(files: File[], side: Side) {
    if (!job || !files.length) return
    if (side === 'defects') {
      const existing = new Set([
        ...job.photos.filter(photo => photo.side === side).map(photo => photo.id),
        ...pending.filter(photo => photo.captureSide === side).map(photo => photo.capturePhotoId ?? PRIMARY_PHOTO),
      ])
      if (existing.size + files.length > MAX_DAMAGE_PHOTOS) {
        setError('Можно приложить до 12 снимков повреждений.')
        return
      }
    }
    setBusy(true)
    setError('')
    if (side === 'defects') setNoDamage(false)
    try {
      const entries = []
      for (const file of side === 'defects' ? files : files.slice(0, 1)) {
        const photoId = side === 'defects' ? crypto.randomUUID() : PRIMARY_PHOTO
        const entry = {
          id: side === 'defects' ? `${job.id}:${side}:${photoId}` : `${job.id}:${side}`,
          itemId: job.id, userId: account.id,
          captureSide: side, capturePhotoId: photoId, file,
        }
        await enqueuePhoto(entry)
        entries.push(entry)
        setPending(old => [...old.filter(item => item.id !== entry.id), entry])
      }
      for (const entry of entries) await sendPhoto(entry)
    } catch (error) {
      setError(message(error))
    } finally {
      setBusy(false)
    }
  }

  async function removeShot(shot: Shot) {
    if (!job) return
    setBusy(true)
    setError('')
    try {
      await api(shotPath(job.id, shot.side, shot.id), {method: 'DELETE'})
      updateJob(await api<Scan>(scanPath(job.id)))
    } catch (error) {
      setError(message(error))
    } finally {
      setBusy(false)
    }
  }

  function choose(side: Side, useCamera: boolean) {
    sideRef.current = side
    if (!useCamera && gallery.current) gallery.current.multiple = side === 'defects'
    ;(useCamera ? camera.current : gallery.current)?.click()
  }

  async function submit() {
    if (!job) return
    setBusy(true)
    setError('')
    try {
      const decision = job.status === 'draft'
        ? (noDamage ? true : job.sides.includes('defects') ? false : null)
        : (job.has_damage === null ? null : !job.has_damage)
      const body = JSON.stringify({no_damage: decision, auto_save: true})
      updateJob(await api<Scan>(`${scanPath(job.id)}/submit`, {method: 'POST', body}))
    } catch (error) {
      setError(message(error))
    } finally {
      setBusy(false)
    }
  }

  async function rerun() {
    if (!job || !window.confirm('Очистить распознанные поля черновика и снова обработать те же снимки?')) return
    setBusy(true)
    setError('')
    try {
      updateJob(await api<Scan>(`${scanPath(job.id)}/rerun`, {
        method: 'POST', body: JSON.stringify({auto_save: true}),
      }))
    } catch (error) {
      setError(message(error))
    } finally {
      setBusy(false)
    }
  }

  async function openSaved() {
    if (!job) return
    setBusy(true)
    setError('')
    try {
      await onSaved(job.id)
    } catch (error) {
      setError(message(error))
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
          const selected = jobs.find(value => value.id === event.target.value)
          setJob(selected ?? null)
          setNoDamage(selected?.has_damage === false)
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
        <p>Сними доступные ракурсы книги. Пропущенные снимки можно оставить пустыми.</p>
        <p role="status">Сохранено снимков · {job.photos.length}</p>
        <input hidden ref={camera} type="file" accept="image/*" capture="environment"
          onChange={event => {void attach(Array.from(event.currentTarget.files ?? []), sideRef.current); event.currentTarget.value = ''}} />
        <input hidden ref={gallery} type="file" accept={acceptImages}
          onChange={event => {void attach(Array.from(event.currentTarget.files ?? []), sideRef.current); event.currentTarget.value = ''}} />
        <ul className="scan-shots">
          {[...SIDES, DAMAGE].map(([side, label]) => {
            const waiting = pending.filter(photo => photo.captureSide === side)
            const shots = job.photos.filter(photo => photo.side === side)
            return <li key={side}>
              <strong>{label}</strong>
              {side === 'defects' && <label className="inline-check">
                <input type="checkbox" checked={noDamage} disabled={busy || shots.length > 0 || waiting.length > 0}
                  onChange={event => setNoDamage(event.target.checked)} />
                Повреждений нет · состояние «Новая»
              </label>}
              {shots.map((shot, index) => <div key={shot.id}>
                <img src={`${shotPath(job.id, side, shot.id)}?v=${photoVersion}`}
                  alt={side === 'defects' ? `${label} ${index + 1}` : label} />
                {side === 'defects' && <button className="plain" disabled={busy}
                  onClick={() => void removeShot(shot)}>Убрать снимок {index + 1}</button>}
              </div>)}
              {!(side === 'defects' && noDamage) && <div className="photo-buttons">
                <button className="secondary compact" disabled={busy} onClick={() => choose(side, true)} aria-label={`Снять: ${label}`}>Снять</button>
                <button className="secondary compact" disabled={busy} onClick={() => choose(side, false)} aria-label={`Из галереи: ${label}`}>Галерея</button>
              </div>}
              {waiting.map(photo => <div key={photo.id}>
                <small>{photo.file.name} · ожидает отправки</small>
                <button className="plain" disabled={busy} onClick={async () => {
                  setBusy(true)
                  setError('')
                  try {await sendPhoto(photo)} catch (error) {setError(message(error))}
                  finally {setBusy(false)}
                }}>Повторить</button>
                <button className="plain" disabled={busy} onClick={async () => {
                  try {
                    await removePhoto(photo.id)
                    setPending(old => old.filter(item => item.id !== photo.id))
                  } catch (error) {setError(message(error))}
                }}>Убрать из очереди</button>
              </div>)}
            </li>
          })}
        </ul>
        <button disabled={busy || !job.photos.length || pending.length > 0}
          onClick={() => void submit()}>Отправить на распознавание</button>
      </>}
      {job?.status === 'queued' && <p className="notice" role="status">Снимки сохранены. Ожидаем обработчик на Mac.</p>}
      {job?.status === 'running' && <p className="notice" role="status">{job.auto_save
        ? 'OpenCode на Mac обрабатывает снимки и собирает карточку.' : 'Mac распознаёт снимки и собирает карточку.'}</p>}
      {job?.status === 'saved' && <>
        <p className="notice" role="status">Карточка сохранена в каталоге.</p>
        <button disabled={busy} onClick={() => void openSaved()}>Открыть карточку</button>
      </>}
      {job?.status === 'failed' && <div className="error" role="alert">
        <p>{job.error}</p>
        <button className="secondary" disabled={busy} onClick={() => void submit()}>Повторить распознавание</button>
      </div>}
      {job?.status === 'ready' && job.proposal && <>
        {job.error && <p className="notice" role="status">{job.error}</p>}
        <button className="secondary compact" disabled={busy} onClick={() => void rerun()}>Прогнать ИИ заново</button>
        <Review key={job.id} job={job} proposal={job.proposal} onSaved={onSaved} onBusy={setBusy} />
      </>}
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
          title: text('title'), author: text('author'), isbn: text('isbn'), publisher: text('publisher'),
          year: number('year'), pages: number('pages'), binding: text('binding'), description: text('description'),
        },
        condition: text('condition'), location: text('location'), quantity: number('quantity'),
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
    <p>Проверь распознанные поля по снимкам. Неизвестные сведения можно оставить пустыми.</p>
    <div className="photo-grid">
      {job.photos.map(shot => <img key={`${shot.side}:${shot.id}`}
        src={shotPath(job.id, shot.side, shot.id)} alt={LABELS[shot.side]} />)}
    </div>
    <form onSubmit={save}>
      <div className="fields">
        <label>Название<input name="title" defaultValue={proposal.title ?? ''} maxLength={240} /></label>
        <label>Автор<input name="author" defaultValue={proposal.author ?? ''} maxLength={180} /></label>
        <label>ISBN<input name="isbn" defaultValue={proposal.isbn ?? ''} maxLength={32} /></label>
        <label>Издательство<input name="publisher" defaultValue={proposal.publisher ?? ''} maxLength={180} /></label>
        <label>Год<input name="year" type="number" defaultValue={proposal.year ?? ''} min={1} max={2100} /></label>
        <label>Переплёт<input name="binding" defaultValue={proposal.binding ?? ''} maxLength={80} /></label>
        <label>Страниц<input name="pages" type="number" defaultValue={proposal.pages ?? ''} min={1} max={100000} /></label>
        <label>Состояние<input name="condition" maxLength={240}
          defaultValue={job.stock?.condition ?? (job.has_damage === false ? 'Новая' : job.has_damage ? 'С повреждениями' : '')} /></label>
        <label>Место хранения<input name="location" maxLength={160} defaultValue={job.stock?.location ?? ''} /></label>
        <label>Остаток, шт.<input name="quantity" type="number" defaultValue={job.stock?.quantity ?? ''} min={0} max={1000000} /></label>
      </div>
      <label>Краткое описание<textarea name="description" maxLength={700} rows={4} defaultValue={proposal.description ?? ''} /></label>
      <DescriptionAttribution source={proposal.description_source} />
      <PriceEvidence prices={proposal.price_research} />
      {Object.values(proposal.ocr).some(Boolean) && <details>
        <summary>Текст, прочитанный со снимков</summary>
        {Object.entries(proposal.ocr).map(([side, text]) => text && <section key={side}>
          <strong>{LABELS[side.split(':', 1)[0]]}</strong><p className="recognized-text">{text}</p>
        </section>)}
      </details>}
      {error && <p className="error" role="alert">{error}</p>}
      <div><button disabled={saving}>{saving ? 'Сохраняем…' : 'Сохранить карточку'}</button></div>
    </form>
  </>
}
