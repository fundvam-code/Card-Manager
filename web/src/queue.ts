export type PendingPhoto = {id: string; itemId: string; userId: number; file: File; captureSide?: string; capturePhotoId?: string; chatPhoto?: boolean}

function openQueue(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('card-manager', 1)
    request.onupgradeneeded = () => {
      request.result.createObjectStore('photos', {keyPath: 'id'})
    }
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(new Error('Хранилище фотографий в браузере недоступно.'))
  })
}

async function transaction<T>(mode: IDBTransactionMode, operation: (store: IDBObjectStore) => IDBRequest<T>) {
  const db = await openQueue()
  try {
    return await new Promise<T>((resolve, reject) => {
      const tx = db.transaction('photos', mode)
      const request = operation(tx.objectStore('photos'))
      tx.oncomplete = () => resolve(request.result)
      tx.onabort = () => reject(new Error('Браузер не смог сохранить очередь фотографий.'))
    })
  } finally {
    db.close()
  }
}

export async function pendingPhotos(userId: number) {
  const entries = await transaction('readonly', store => store.getAll()) as PendingPhoto[]
  return entries.filter(photo => photo.userId === userId)
}

export async function enqueuePhoto(photo: PendingPhoto) {
  await transaction('readwrite', store => store.put(photo))
}

export async function removePhoto(id: string) {
  await transaction('readwrite', store => store.delete(id))
}
