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
    await page.getByRole('button', { name: 'Добавить книгу' }).click();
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
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
