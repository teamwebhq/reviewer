// Installs Review By Robot on Railway, or upgrades it. It looks at what is there and does the rest, so
// running it again after an interruption is fine.

import { spawn, spawnSync } from "node:child_process";
import { closeSync, openSync, rmSync } from "node:fs";
import { dirname } from "node:path";
import { styleText } from "node:util";
import * as ask from "@clack/prompts";
import {
  type Install,
  type Region,
  applyChanges,
  backUp,
  createProject,
  deploy,
  ensureAddress,
  ensureSandboxes,
  findInstalls,
  planChanges,
  regions,
  runningCommit,
  workspaces,
} from "./project.ts";
import { LOG, railway, railwayInteractive } from "./railway-cli.ts";
import { WebUi, health, problemWithToken } from "./reviewer.ts";

const REPO = "teamwebhq/reviewer";
const DOCS = "https://reviewbyrobot.com/docs";
const USAGE = `Installs Review By Robot on Railway, or upgrades it.

  --yes    don't ask anything: upgrade, or install with the defaults
  --help   show this`;

const args = process.argv.slice(2);
const unattended = args.includes("--yes");
const strong = (text: string) => styleText("bold", text);
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

class Stopped extends Error {}

/** The answer to a question. Ctrl+C or Esc ends the setup, with nothing half done. */
async function answer<T>(question: Promise<T>): Promise<Exclude<T, symbol>> {
  const given = await question;
  if (ask.isCancel(given)) throw new Stopped();
  return given as Exclude<T, symbol>;
}

const confirm = async (message: string, initialValue = true) =>
  unattended ? initialValue : answer(ask.confirm({ message, initialValue }));

async function choose<T>(
  message: string,
  options: { value: T; label: string; hint?: string }[],
): Promise<T> {
  if (unattended || options.length === 1) return options[0]!.value;
  return (await answer(ask.select({ message, options: options as never }))) as T;
}

/** Show that something is going on. `done` is what to say afterwards. */
async function step<T>(doing: string, done: string, work: () => Promise<T>): Promise<T> {
  const spinner = ask.spinner({ indicator: "timer" });
  spinner.start(doing);
  try {
    const result = await work();
    spinner.stop(done);
    return result;
  } catch (error) {
    spinner.error(doing);
    throw error;
  }
}

function openInBrowser(url: string): void {
  const [command, ...first] =
    process.platform === "darwin"
      ? ["open"]
      : process.platform === "win32"
        ? ["rundll32", "url.dll,FileProtocolHandler"]
        : ["xdg-open"];
  const child = spawn(command!, [...first, url], { stdio: "ignore", detached: true });
  child.on("error", () => {}); // the link is on the screen as well
  child.unref();
}

async function signIn(): Promise<void> {
  const signedIn = () => railway(["whoami"], { quiet: true }).then(() => true, () => false);
  if (await signedIn()) return;
  if (unattended) throw new Error("Sign in to Railway first, or set RAILWAY_API_TOKEN.");
  ask.log.info("First, sign in to Railway. If you have no account yet, you can create one there.");
  railwayInteractive(["login"]);
  if (!(await signedIn())) throw new Error("You aren't signed in to Railway.");
}

/** The commit in this directory. `install.sh` knows which one it downloaded. */
function newCommit(): string {
  if (process.env.REVIEWER_COMMIT) return process.env.REVIEWER_COMMIT;
  const git = (...a: string[]) =>
    spawnSync("git", a, { cwd: import.meta.dirname, encoding: "utf8" }).stdout?.trim() ?? "";
  const changed = git("status", "--porcelain") ? "-changed" : "";
  return (git("rev-parse", "HEAD") || "unknown") + changed;
}

// --- Installing ----------------------------------------------------------------------------

/** Asks for a region, with those on the person's own continent first. */
async function askForRegion(places: Region[]): Promise<string> {
  const continent = Intl.DateTimeFormat().resolvedOptions().timeZone.split("/")[0]!;
  const near = { Europe: "Netherlands", Africa: "Netherlands", America: "USA" }[continent];
  const far = (r: Region) => Number(r.country !== (near ?? "Singapore"));
  return choose(
    "Where should it run?",
    places
      .toSorted((a, b) => far(a) - far(b))
      .map((r) => ({ value: r.name, label: r.label, hint: r.country })),
  );
}

async function askForProject(): Promise<{ workspaceId: string; name: string; region: string }> {
  const [spaces, places] = await Promise.all([workspaces(), regions()]);
  if (!spaces.length) throw new Error("Your Railway account has no workspace.");
  const workspaceId = await choose(
    "Which Railway workspace should it go in?",
    spaces.map((w) => ({ value: w.id, label: w.name, hint: w.plan.toLowerCase() })),
  );
  const plan = spaces.find((w) => w.id === workspaceId)!.plan;
  if (["FREE", "TRIAL"].includes(plan)) {
    ask.log.warn(
      "On Railway's free plan, a sandbox has at most 2 GB of memory. That is enough to review " +
        "code, but too little to run most apps. You can change the plan later.",
    );
  }
  const name = unattended
    ? "reviewbyrobot"
    : await answer(
        ask.text({
          message: "What should the project be called?",
          initialValue: "reviewbyrobot",
          validate: (v) => (v?.trim() ? undefined : "It needs a name"),
        }),
      );
  return { workspaceId, name: name.trim(), region: await askForRegion(places) };
}

async function install(commit: string): Promise<Install> {
  const { workspaceId, name, region } = await askForProject();
  ask.note(
    [
      `A project called ${strong(name)}, with`,
      "  • the reviewer: one small service that is always on",
      "  • a volume for its database and pictures",
      "  • an empty environment, where pull requests run",
      "",
      "Railway charges for what these use. Nothing is reviewed until",
      "you choose a repository.",
    ].join("\n"),
    "This will be created",
  );
  if (!(await confirm("Go ahead?"))) throw new Stopped();
  const created = await step("Creating the project", "Created the project", () =>
    createProject(workspaceId, name),
  );
  await finish(created, region, commit);
  return created;
}

/** Everything after the project itself. Each part is skipped if it is there. */
async function finish(target: Install, region: string, commit: string): Promise<void> {
  await step("Setting up the service", "Set up the service", async () => {
    await ensureSandboxes(target);
    if ((await planChanges(target, region)).length) await applyChanges(target, region);
    await ensureAddress(target); // before it starts, because it reads its address then
  });
  await step("Building and starting it, which takes a few minutes", "The reviewer is running", () =>
    deploy(target, commit),
  );
}

// --- Upgrading -----------------------------------------------------------------------------

/** What is new, in the words of the commits. Empty if GitHub doesn't know. */
async function news(from: string, to: string): Promise<string[]> {
  try {
    const url = `https://api.github.com/repos/${REPO}/compare/${from.replace("-changed", "")}...${to}`;
    const response = await fetch(url, { signal: AbortSignal.timeout(10_000) });
    if (!response.ok) return [];
    const { commits } = (await response.json()) as { commits: { commit: { message: string } }[] };
    return commits.map((c) => c.commit.message.split("\n")[0]!).reverse();
  } catch {
    return [];
  }
}

async function waitUntilIdle(url: string): Promise<void> {
  const busy = async () => (await health(url))?.busy ?? 0;
  if (!(await busy())) return;
  const wait = await choose("It is working on a pull request right now.", [
    { value: true, label: "Wait until it is done" },
    { value: false, label: "Upgrade now", hint: "it starts that work again afterwards" },
  ]);
  if (!wait) return;
  await step("Waiting for it to finish", "It has finished", async () => {
    for (let idle = 0; idle < 2; idle = (await busy()) ? 0 : idle + 1) await sleep(10_000);
  });
}

async function upgrade(target: Install, commit: string): Promise<void> {
  const running = await runningCommit(target);
  if (!running) {
    ask.log.info(`The installation in ${strong(target.projectName)} isn't finished. I'll go on.`);
    const region = target.volume?.region ?? (await askForRegion(await regions()));
    return finish(target, region, commit);
  }
  if (running.commit === commit) {
    ask.log.success(`${strong(target.projectName)} already runs the newest version.`);
    return;
  }
  const region = target.volume!.region;
  const changes = await step("Comparing it with the newest version", "There is a new version", () =>
    planChanges(target, region),
  );
  const isNew = running.commit ? await news(running.commit, commit) : [];
  if (isNew.length) {
    const more = isNew.length > 12 ? `\n  … and ${isNew.length - 12} more` : "";
    ask.note(isNew.slice(0, 12).map((n) => `• ${n}`).join("\n") + more, "What is new");
  }
  const destructive = changes.filter((c) => c.severity === "destructive");
  if (destructive.length) {
    throw new Error(
      `This would delete or replace something in your project, so I'm not doing it:\n` +
        destructive.map((c) => `  • ${c.summary}`).join("\n") +
        `\nNothing was changed. Please open an issue: https://github.com/${REPO}/issues`,
    );
  }
  if (changes.length) {
    ask.note(changes.map((c) => `• ${c.summary}`).join("\n"), "Changes to your Railway project");
  }
  if (!(await confirm(`Upgrade ${strong(target.projectName)}? It is down for a moment.`))) {
    throw new Stopped();
  }
  const url = await ensureAddress(target);
  await waitUntilIdle(url);
  try {
    await step("Making a backup of the database", "Made a backup of the database", () =>
      backUp(target, commit),
    );
  } catch {
    if (!(await confirm("The backup didn't work. Upgrade without one?", false))) throw new Stopped();
  }
  await finish(target, region, commit);
}

// --- Connecting accounts -------------------------------------------------------------------

async function connectSandboxes(web: WebUi, target: Install): Promise<void> {
  if (unattended) return;
  const page = `https://railway.com/project/${target.projectId}/settings/tokens`;
  ask.note(
    [
      "The reviewer needs a token to start sandboxes. Only you can create",
      "one, on this page:",
      "",
      `  ${page}`,
      "",
      `Choose the environment ${strong("sandboxes")}, and any name.`,
    ].join("\n"),
    "Sandboxes",
  );
  if (await confirm("Open the page?")) openInBrowser(page);
  for (;;) {
    const token = await answer(ask.password({ message: "Paste the token. Leave empty for later" }));
    if (!token?.trim()) return;
    const problem = await problemWithToken(target, token.trim());
    if (problem) {
      ask.log.error(problem);
      continue;
    }
    await web.connect("sandbox", "railway-token", { token: token.trim() });
    return ask.log.success("Connected the sandboxes");
  }
}

/**
 * The terminal itself, opened for reading, for a program that reads from it. install.sh gives this
 * script `</dev/tty`, and `claude`, built on Bun, fails on macOS when its input is that alias
 * ("EINVAL: invalid argument, kqueue"), so it gets the device that the alias stands for.
 */
function terminal(): number | "inherit" {
  const name = spawnSync("ps", ["-o", "tty=", "-p", String(process.pid)], { encoding: "utf8" })
    .stdout?.trim();
  if (!name || name.startsWith("?")) return "inherit";
  try {
    return openSync(`/dev/${name}`, "r");
  } catch {
    return "inherit";
  }
}

async function connectClaude(web: WebUi): Promise<void> {
  if (unattended) return;
  const how = await choose("How do you want to pay for Claude?", [
    { value: "subscription", label: "With my Claude subscription", hint: "Pro, Max, Team or Enterprise" },
    { value: "key", label: "Per use, with an API key", hint: "from platform.claude.com" },
    { value: "later", label: "I'll do this later" },
  ]);
  if (how === "later") return;
  if (how === "subscription") {
    const installed = spawnSync("claude", ["--version"], { stdio: "ignore" }).status === 0;
    if (installed && (await confirm("Run `claude setup-token` now? It opens your browser."))) {
      const input = terminal();
      try {
        spawnSync("claude", ["setup-token"], { stdio: [input, "inherit", "inherit"] });
      } finally {
        if (typeof input === "number") closeSync(input);
      }
    } else {
      const get = installed ? "" : "Get Claude Code from https://code.claude.com, then run it.\n";
      ask.note(`${get}claude setup-token`, "Run this in another window");
    }
  } else {
    ask.log.info("Create a key at https://platform.claude.com/settings/keys");
  }
  for (;;) {
    const secret = await answer(
      ask.password({
        message: how === "key" ? "Paste the API key" : "Paste the token that it printed",
        validate: (v) =>
          /^sk-ant-\S+$/.test(v?.trim() ?? "") ? undefined : "It should begin with sk-ant-",
      }),
    );
    const name = secret.trim().startsWith("sk-ant-oat") ? "oauth_token" : "api_key";
    try {
      await web.connect("agent", "claude-credential", { [name]: secret.trim() });
      return ask.log.success("Connected Claude");
    } catch (error) {
      ask.log.error(`That didn't work: ${(error as Error).message}`);
    }
  }
}

async function connectGitHub(web: WebUi): Promise<void> {
  if (unattended) return;
  ask.note(
    [
      "The reviewer works as a GitHub App of your own. In the browser:",
      "",
      "  1. Pick a name for it, say who owns your repositories, and create it",
      "  2. Follow “Next step” to install it on your repositories",
      "  3. Give it a face, if you like",
    ].join("\n"),
    "Last part: GitHub",
  );
  if (!(await confirm("Open the browser?"))) return;
  openInBrowser(web.signInLink);
  ask.log.message(`If nothing opens, use this link. It signs you in, so keep it to yourself:\n${web.signInLink}`);
  const spinner = ask.spinner({ onCancel: () => {} });
  spinner.start("Waiting for the App. Press Ctrl+C to do it later");
  while (!spinner.isCancelled) {
    const status = await web.status().catch(() => null);
    if (status && Object.values(status.forge).every(Boolean)) {
      spinner.stop("Connected GitHub");
      return;
    }
    await sleep(3000);
  }
}

async function connect(target: Install): Promise<void> {
  const url = await ensureAddress(target);
  const web = await step("Checking what is connected", "Checked what is connected", () =>
    WebUi.open(target, url),
  );
  const status = await web?.status();
  if (!web || !status) {
    ask.log.warn(`I can't sign in to the reviewer. See ${DOCS}/getting-started/connect/`);
    return;
  }
  const missing = (kind: keyof typeof status, id?: string) =>
    Object.entries(status[kind]).some(([name, done]) => !done && (!id || name === id));
  if (missing("sandbox", "railway-token")) {
    await connectSandboxes(web, target);
  }
  if (missing("agent", "claude-credential")) await connectClaude(web);
  if (missing("forge")) await connectGitHub(web);
  const left = await web.status();
  const open = [
    left && !left.sandbox["railway-token"] && "the sandboxes",
    left && !left.agent["claude-credential"] && "Claude",
    left && !Object.values(left.forge).every(Boolean) && "GitHub",
  ].filter(Boolean);
  if (open.length) {
    ask.log.warn(
      `Still to connect: ${open.join(" and ")}. Run this again, or open Connections in the reviewer.`,
    );
  }
  ask.note(
    [
      `${strong("Your reviewer")}   ${url}`,
      `${strong("Next")}            switch a repository on, and open a pull request`,
      `${strong("Guide")}           ${DOCS}/getting-started/first-review/`,
      `${strong("Upgrade")}         run the same command again`,
    ].join("\n"),
    open.length ? "Almost ready" : "Ready",
  );
}

// -------------------------------------------------------------------------------------------

async function main(): Promise<void> {
  ask.intro(styleText(["bgGreen", "black"], " Review By Robot "));
  await signIn();
  const commit = newCommit();
  const all = await step("Looking for a reviewer in your account", "Looked in your account", () =>
    findInstalls(),
  );
  // Without a volume, it only looks like one that was interrupted. A person has to say that it is.
  const found = unattended ? all.filter((i) => i.volume) : all;
  if (unattended && found.length > 1) {
    throw new Error("You have more than one reviewer. Run this without --yes to choose.");
  }
  const target = found.length
    ? await choose<Install | null>("You have a reviewer already. What do you want to do?", [
        ...found.map((i) => ({ value: i, label: `${i.volume ? "Upgrade" : "Finish installing"} ${i.projectName}`, hint: i.environmentName })),
        ...(unattended ? [] : [{ value: null, label: "Install another one" }]),
      ])
    : null;
  if (target) await upgrade(target, commit);
  await connect(target ?? (await install(commit)));
  rmSync(dirname(LOG), { recursive: true, force: true });
  ask.outro("Done");
}

if (args.includes("--help")) {
  console.log(USAGE);
} else if (args.some((a) => a !== "--yes")) {
  console.error(USAGE);
  process.exitCode = 2;
} else if (!unattended && !process.stdin.isTTY) {
  console.error("I have to ask you a few things, so please run this in a terminal.");
  process.exitCode = 2;
} else {
  await main().catch((error: unknown) => {
    if (error instanceof Stopped) {
      ask.cancel("Stopped. Run this again to go on.");
    } else {
      ask.log.error(error instanceof Error ? error.message : String(error));
      ask.cancel(`That didn't work. Run this again to go on where it stopped. Details: ${LOG}`);
    }
    process.exitCode = 1;
  });
}
