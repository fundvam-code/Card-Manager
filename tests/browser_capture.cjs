const assert = require('node:assert/strict');
const { chromium } = require('playwright');

async function run() {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({
      baseURL: 'http://127.0.0.1:8096',
      viewport: { width: 390, height: 844 },
      isMobile: true,
      hasTouch: true,
    });
    page.setDefaultTimeout(15000);

    await page.goto('/');
    await page.getByLabel('Логин').fill('browser-test');
    await page.getByLabel('Пароль').fill('local-browser-test-password');
    await page.getByRole('button', { name: 'Войти' }).click();
    await page.getByRole('button', { name: 'Добавить вручную' }).click();
    await page.getByLabel('Название').fill('Тестовая книга для камеры');
    await page.getByLabel('Состояние').fill('Хорошее');
    await page.getByLabel('Место хранения').fill('Полка А1');
    await page.getByRole('button', { name: 'Создать карточку' }).click();
    await page.getByRole('heading', { name: 'Тестовая книга для камеры' }).waitFor();

    const photo = await page.evaluate(() => {
      const canvas = document.createElement('canvas');
      canvas.width = 800;
      canvas.height = 600;
      const context = canvas.getContext('2d');
      context.fillStyle = '#315c45';
      context.fillRect(0, 0, 800, 600);
      return canvas.toDataURL('image/jpeg').split(',')[1];
    });

    let uploads = 0;
    let firstUrl;
    await page.route('**/catalog/items/*/photos/*', async route => {
      const request = route.request();
      if (request.method() !== 'PUT') return route.continue();
      uploads++;
      if (uploads === 1) {
        firstUrl = request.url();
        const response = await route.fetch();
        assert.equal(response.status(), 200, 'the server accepted the first upload');
        return route.abort('connectionreset');
      }
      assert.equal(request.url(), firstUrl, 'retry reused the photo ID');
      return route.continue();
    });

    const [chooser] = await Promise.all([
      page.waitForEvent('filechooser'),
      page.getByRole('button', { name: 'Снять фото' }).click(),
    ]);
    assert.equal(await chooser.element().getAttribute('capture'), 'environment');
    await chooser.setFiles({ name: 'cover.jpg', mimeType: 'image/jpeg', buffer: Buffer.from(photo, 'base64') });
    await page.getByText(/Оставшиеся снимки доступны/).waitFor();
    await page.reload();
    await page.getByText('Фото к отправке · 1', { exact: true }).waitFor();
    await page.getByRole('button', { name: 'Повторить отправку' }).click();
    await page.getByText('Фотографии загружены.', { exact: true }).waitFor();
    await page.getByRole('button', { name: 'Тестовая книга для камеры' }).click();

    const thumbnail = page.getByRole('img', { name: 'Фотография книги 1', exact: true });
    await thumbnail.waitFor();
    await thumbnail.evaluate(image => image.decode());
    assert.equal(await thumbnail.evaluate(image => image.naturalWidth), 640);
    assert.equal(await page.getByRole('img', { name: /^Фотография книги/ }).count(), 1);
    assert.equal(uploads, 2);
    console.log('Camera input, interrupted upload, persisted queue and idempotent retry verified.');
    await page.getByRole('button', { name: 'К каталогу' }).click();
    await page.getByRole('button', { name: 'Снять книгу' }).click();
    await page.getByRole('button', { name: 'Начать съёмку' }).click();
    assert.equal(await page.getByLabel('Название').count(), 0, 'photos are taken before book metadata');
    for (const label of ['Передняя обложка', 'Задняя обложка', 'Торец']) {
      const [input] = await Promise.all([
        page.waitForEvent('filechooser'),
        page.getByRole('button', { name: `Снять: ${label}`, exact: true }).click(),
      ]);
      await input.setFiles({ name: 'scan.jpg', mimeType: 'image/jpeg', buffer: Buffer.from(photo, 'base64') });
      await page.getByRole('img', { name: label, exact: true }).waitFor();
    }
    const [damage] = await Promise.all([
      page.waitForEvent('filechooser'),
      page.getByRole('button', { name: 'Из галереи: Повреждения' }).click(),
    ]);
    await damage.setFiles([
      {name: 'damage-1.jpg', mimeType: 'image/jpeg', buffer: Buffer.from(photo, 'base64')},
      {name: 'damage-2.jpg', mimeType: 'image/jpeg', buffer: Buffer.from(photo, 'base64')},
    ]);
    await page.getByRole('img', { name: 'Повреждения 2', exact: true }).waitFor();
    await page.getByRole('button', { name: 'Отправить на распознавание' }).click();
    await page.getByText(/Ожидаем обработчик на Mac/).waitFor();

    const headers = { Authorization: `Bearer ${process.env.CARD_MANAGER_WORKER_TOKEN}` };
    const response = await page.request.post('/worker/claim', { headers });
    assert.equal(response.status(), 200);
    const job = await response.json();
    assert.equal(job.sides.length, 3);
    assert.equal(job.photos.filter(shot => shot.side === 'defects').length, 2);
    assert.equal(job.has_damage, true);
    const completed = await page.request.post(`/worker/${job.id}/complete`, {
      headers,
      data: { lease: job.lease, proposal: {
        title: 'Карточка из OCR', author: 'Тестовый автор',
        model: 'test-qwen', ocr: { front: 'Карточка из OCR, Тестовый автор' },
      } },
    });
    assert.equal(completed.status(), 200);
    await page.getByRole('heading', { name: 'Черновик карточки' }).waitFor();
    assert.equal(await page.getByLabel('Название').inputValue(), 'Карточка из OCR');
    assert.equal(await page.getByLabel('Автор').inputValue(), 'Тестовый автор');
    assert.equal(await page.getByLabel('Состояние').inputValue(), 'С повреждениями');
    await page.getByLabel('Место хранения').fill('Полка А2');
    await page.getByRole('button', { name: 'Сохранить карточку' }).click();
    await page.getByRole('heading', { name: 'Карточка из OCR' }).waitFor();
    page.once('dialog', dialog => dialog.accept());
    await page.getByRole('button', { name: 'Прогнать ИИ заново' }).click();
    await page.getByText(/Ожидаем обработчик на Mac/).waitFor();
    const queued = await (await page.request.get(`/scan/jobs/${job.id}`)).json();
    assert.equal(queued.proposal, null);
    assert.equal(queued.photos.length, 5);
    console.log('Optional shots, multiple damage photos, automatic draft and clean rerun verified.');

  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
