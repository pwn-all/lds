// The live check of tests/integration/test_sdks.py: `node live.mjs <profile id> <stand url>` with LDS_URL, LDS_TOKEN
// and, for Puppeteer, LDS_PUPPETEER_CORE (the path of a puppeteer-core package); prints one JSON line.
import { Client } from '../dist/index.js'

const [id, stand] = process.argv.slice(2)
const lds = new Client()
const out = {}
out.navigate = (await lds.navigate(id, stand)).status
out.title = (await lds.snapshot(id)).title
out.http_status = (await lds.pageConnection(id)).observation.http_status
out.clicked = (await lds.click(id, { role: 'button', name: 'Buy now', exact: true })).node
const shot = await lds.screenshot(id)
out.jpeg = shot[0] === 0xff && shot[1] === 0xd8
try {
  await lds.click(id, { css: '#covered' })
} catch (e) {
  out.error = { code: e.code, status: e.status }
}
if (process.env.LDS_PUPPETEER_CORE) {
  const { default: puppeteer } = await import(`${process.env.LDS_PUPPETEER_CORE}/lib/puppeteer/puppeteer-core.js`)
  const browser = await puppeteer.connect({ browserWSEndpoint: lds.cdpUrl(id), defaultViewport: null })
  const page = (await browser.pages()).find((p) => p.url() === stand)
  out.puppeteer_title = page ? await page.title() : null
  await browser.disconnect() // the relay client goes; the profile's browser keeps running
}
console.log(JSON.stringify(out))
