// A browser on the app under review, signed in if `.reviewer.yml` says how.
//
//   const { start } = require("../browser/session.js");
//   const { page, shot, close } = await start();
//
// It reads app.json from its own folder: {base, login, pictures}.
const { chromium } = require("playwright");
const { mkdirSync, readFileSync } = require("node:fs");
const { join, resolve } = require("node:path");

const app = JSON.parse(readFileSync(join(__dirname, "app.json"), "utf8"));
const VIEWPORT = { width: 1280, height: 800 };
const MAX_HEIGHT = 2400;

async function settle(page) {
  // Some pages never go quiet, for example because they poll. That is fine.
  await page.waitForLoadState("networkidle", { timeout: 5_000 }).catch(() => {});
}

/** Go to a path of the app. Returns the status. */
async function open(page, path) {
  const response = await page.goto(new URL(path, app.base).href, { timeout: 30_000 });
  await settle(page);
  return response ? response.status() : 0;
}

async function signIn(page) {
  const { login } = app;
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

async function picture(page, path) {
  const full = await page.evaluate(() => document.documentElement.scrollHeight);
  const { width, height } = page.viewportSize();
  const clip = { x: 0, y: 0, width, height: Math.min(Math.max(full, height), MAX_HEIGHT) };
  await page.screenshot({ path, fullPage: true, animations: "disabled", clip });
}

async function start({ signedIn = true, viewport = VIEWPORT, folder = app.pictures } = {}) {
  const out = resolve(__dirname, folder);
  mkdirSync(out, { recursive: true });
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport, baseURL: app.base })).newPage();
  if (signedIn && app.login) {
    try {
      await signIn(page);
    } catch (error) {
      await browser.close();
      throw new Error(`Signing in failed: ${error.message.split("\n")[0]}`);
    }
  }
  const problems = [];
  page.on("console", (m) => m.type() === "error" && problems.push(`console: ${m.text()}`));
  page.on("pageerror", (e) => problems.push(`script error: ${e.message}`));
  page.on("response", (r) => r.status() >= 400 && problems.push(`${r.status()} ${r.url()}`));
  return {
    page,
    problems,
    open: (path) => open(page, path),
    /** Saves a picture of the page as <name>.png. */
    shot: (name) => picture(page, join(out, `${name}.png`)),
    close: async () => {
      await browser.close();
      for (const problem of problems) console.log(`browser reported ${problem}`);
    },
  };
}

module.exports = { start };
