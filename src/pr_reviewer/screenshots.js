// Runs in the sandbox: signs in if asked to, and takes a picture of each page.
// Usage: node screenshots.js '<json>', with {base, login, routes, out}. Prints one JSON object.
const { chromium } = require("playwright");
const { mkdirSync } = require("node:fs");

const { base, login, routes, out } = JSON.parse(process.argv[2]);
const VIEWPORT = { width: 1280, height: 800 };
const MAX_HEIGHT = 2400;

async function open(page, path) {
  const response = await page.goto(new URL(path, base).href, { timeout: 30_000 });
  await settle(page);
  return response ? response.status() : 0;
}

async function settle(page) {
  // Some pages never go quiet, for example because they poll. That is fine.
  await page.waitForLoadState("networkidle", { timeout: 5_000 }).catch(() => {});
}

async function signIn(page) {
  await open(page, login.url);
  for (const [selector, value] of Object.entries(login.fill)) {
    await page.fill(selector, value, { timeout: 10_000 });
  }
  const before = page.url();
  await page.click(login.submit, { timeout: 10_000 });
  await page.waitForURL((url) => url.href !== before, { timeout: 10_000 }).catch(() => {
    throw new Error(`still on ${login.url} after submitting the form`);
  });
  await settle(page);
}

(async () => {
  mkdirSync(out, { recursive: true });
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: VIEWPORT })).newPage();
  const result = { problem: null, pages: [] };
  try {
    if (login) await signIn(page);
  } catch (error) {
    result.problem = `Signing in failed: ${error.message.split("\n")[0]}`;
  }
  for (const [index, route] of result.problem ? [] : routes.entries()) {
    const shot = { route, file: `${index}.png`, status: 0, problem: null };
    try {
      shot.status = await open(page, route);
      const full = await page.evaluate(() => document.documentElement.scrollHeight);
      const height = Math.min(Math.max(full, VIEWPORT.height), MAX_HEIGHT);
      await page.screenshot({
        path: `${out}/${shot.file}`,
        fullPage: true,
        animations: "disabled",
        clip: { x: 0, y: 0, width: VIEWPORT.width, height },
      });
    } catch (error) {
      shot.problem = error.message.split("\n")[0];
    }
    result.pages.push(shot);
  }
  await browser.close();
  console.log(JSON.stringify(result));
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
