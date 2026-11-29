const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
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
    assert.equal(await (await page.request.post('/worker/claim', { headers })).json(), null);
    const response = await page.request.post('/worker/claim?include_opencode=true', { headers });
    assert.equal(response.status(), 200);
    const job = await response.json();
    assert.equal(job.sides.length, 3);
    assert.equal(job.photos.filter(shot => shot.side === 'defects').length, 2);
    assert.equal(job.has_damage, true);
    const request = {
      headers,
      data: { lease: job.lease, proposal: {
        title: 'Карточка из OCR', author: 'Тестовый автор',
        model: 'test-opencode', ocr: { front: 'Карточка из OCR, Тестовый автор' },
      } },
    };
    const completions = await Promise.all([1, 2].map(() => page.request.post(`/worker/${job.id}/complete`, request)));
    for (const completed of completions) assert.deepEqual(await completed.json(), { status: 'saved' });
    await page.getByText('Карточка сохранена в каталоге.').waitFor();
    const card = await (await page.request.get(`/catalog/items/${job.id}`)).json();
    assert.equal(card.edition.title, 'Карточка из OCR');
    assert.equal(card.edition.author, 'Тестовый автор');
    assert.equal(card.condition, 'С повреждениями');
    assert.equal(card.version, 1);
    await page.getByRole('button', { name: 'Открыть карточку' }).click();
    await page.getByRole('heading', { name: 'Карточка из OCR' }).waitFor();
    page.once('dialog', dialog => dialog.accept());
    await page.getByRole('button', { name: 'Прогнать ИИ заново' }).click();
    await page.getByText(/Ожидаем обработчик на Mac/).waitFor();
    const queued = await (await page.request.get(`/scan/jobs/${job.id}`)).json();
    assert.equal(queued.proposal, null);
    assert.equal(queued.photos.length, 5);
    console.log('Optional shots, multiple damage photos, idempotent catalogue autosave and clean rerun verified.');

    const rerun = await page.request.post('/worker/claim?include_opencode=true', { headers });
    assert.equal((await rerun.json()).id, job.id);
    await page.getByRole('link', { name: 'Чат с ИИ' }).click();
    await page.waitForURL('**/ai-chat');
    await page.getByRole('button', { name: 'Новый диалог' }).click();
    const [chatFiles] = await Promise.all([
      page.waitForEvent('filechooser'),
      page.getByRole('button', { name: 'Добавить фото' }).click(),
    ]);
    await chatFiles.setFiles(['front.jpg', 'imprint.jpg'].map(name => ({
      name, mimeType: 'image/jpeg', buffer: Buffer.from(photo, 'base64'),
    })));
    await page.getByRole('img', { name: 'Снимок 2', exact: true }).waitFor();
    await page.getByLabel('Ваш вопрос').fill('Что за издание и сколько оно стоит?');
    await page.getByRole('button', { name: 'Отправить вопрос' }).click();
    await page.getByText('Вопрос ожидает обработки на Mac.').waitFor();
    const chatClaim = await page.request.post('/worker/claim?include_chat=true', { headers });
    assert.equal(chatClaim.status(), 200);
    const chatJob = await chatClaim.json();
    assert.equal(chatJob.chat.prices, 'both');
    assert.equal(chatJob.photos.length, 2);
    const source = { source: 'Открытый каталог', url: 'https://books.example/record', excerpt: 'Тестовое описание книги.' };
    const offer = { source: 'Тестовая книжная', url: 'https://books.example/offer', price_rub: 800, condition: 'new' };
    const chatDone = await page.request.post(`/worker/${chatJob.id}/complete`, {
      headers,
      data: { lease: chatJob.lease, chat_reply: {
        answer: 'Это тестовое издание [1]. Найденная цена — 800 ₽ [2].',
        explanation: 'Заголовок совпадает со сведениями каталога.', book: { title: 'Тестовое издание' },
        ocr: ['Тестовое издание', 'Сведения об издании'], model: 'test-qwen', visual: true,
        sources: [source, { source: offer.source, url: offer.url }], consulted: [1, 2],
        prices: [{ condition: 'new', status: 'found', offers: [offer] }, { condition: 'used', status: 'not_found' }],
      } },
    });
    assert.equal(chatDone.status(), 200);
    await page.getByRole('heading', { name: 'Разбор ответа' }).waitFor();
    assert.equal(await page.getByRole('link', { name: '[1]', exact: true }).getAttribute('href'), source.url);
    await page.getByText(source.excerpt, { exact: true }).waitFor();
    await page.getByRole('heading', { name: 'Новые экземпляры' }).waitFor();
    await page.getByRole('heading', { name: 'Букинистика' }).waitFor();
    await page.getByText('Текст OCR по снимкам').click();
    await page.getByText('Сведения об издании', { exact: true }).waitFor();
    await page.reload();
    await page.locator('.chat-question').filter({ hasText: 'Что за издание и сколько оно стоит?' }).waitFor();
    const chats = await (await page.request.get('/api/ai-chats')).json();
    const competing = await Promise.all(['Уточнение один', 'Уточнение два'].map(prompt =>
      page.request.put(`/api/ai-chats/${chats[0].id}/questions/${randomUUID()}`, {
        headers: { 'X-Card-Manager-Request': '1' }, data: { prompt, prices: 'none' },
      }),
    ));
    assert.deepEqual(competing.map(result => result.status()).sort(), [200, 409]);
    console.log('Separate AI chat, two photo uploads, source links, price groups, OCR and persisted history verified.');

  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
