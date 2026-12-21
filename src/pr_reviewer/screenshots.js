// Runs in the sandbox and takes a picture of each page.
// Usage: node screenshots.js '<json>', with {routes, out}. Prints one JSON object.
const { start } = require("./session.js");

const { routes, out } = JSON.parse(process.argv[2]);

(async () => {
  const result = { problem: null, pages: [] };
  let browser;
  try {
    browser = await start({ folder: out });
  } catch (error) {
    console.log(JSON.stringify({ ...result, problem: error.message }));
    return;
  }
  for (const [index, route] of routes.entries()) {
    const page = { route, file: `${index}.png`, status: 0, problem: null };
    try {
      page.status = await browser.open(route);
      await browser.shot(String(index));
    } catch (error) {
      page.problem = error.message.split("\n")[0];
    }
    result.pages.push(page);
  }
  await browser.page.context().browser().close();
  console.log(JSON.stringify(result));
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
