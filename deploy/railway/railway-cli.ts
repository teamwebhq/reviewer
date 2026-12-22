// Talks to Railway through its CLI, which brings the sign-in and the access to its API.

import { spawn, spawnSync } from "node:child_process";
import { appendFileSync, existsSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { stripVTControlCharacters } from "node:util";

const HERE = import.meta.dirname;
const PROGRAM = process.platform === "win32" ? "railway.exe" : "railway";
const CLI = join(HERE, "node_modules", "@railway", "cli", "bin", PROGRAM);
if (!existsSync(CLI)) {
  // npm downloads it with an install script, which some people have switched off.
  throw new Error("The Railway CLI is missing. Run this here: npm rebuild @railway/cli --ignore-scripts=false");
}
// Railway's package finds the CLI that evaluates railway.ts in the variable that shells set.
const ENV = { ...process.env, _: CLI };

/** Everything the CLI printed, for when something goes wrong. Never secrets: see `quiet`. */
export const LOG = join(mkdtempSync(join(tmpdir(), "reviewbyrobot-")), "setup.log");

export class RailwayError extends Error {}

interface Options {
  env?: Record<string, string>;
  cwd?: string;
  /** What it prints is secret, so keep it out of the log. */
  quiet?: boolean;
}

/** Run a command and return what it printed. */
export function railway(args: string[], { env, cwd, quiet }: Options = {}): Promise<string> {
  return new Promise((resolve, reject) => {
    const child = spawn(CLI, args, {
      cwd: cwd ?? HERE,
      env: { ...ENV, ...env },
      stdio: ["ignore", "pipe", "pipe"],
    });
    let out = "";
    let all = "";
    const log = (text: string) => {
      all += text;
      if (!quiet) appendFileSync(LOG, stripVTControlCharacters(text));
    };
    if (!quiet) appendFileSync(LOG, `\n$ railway ${args[0]} ${args[1] ?? ""}\n`);
    child.stdout.on("data", (data) => ((out += data), log(String(data))));
    child.stderr.on("data", (data) => log(String(data)));
    child.on("error", reject);
    child.on("close", (code) => {
      if (code === 0) return resolve(out);
      const end = stripVTControlCharacters(all).trim().split("\n").slice(-15).join("\n");
      reject(new RailwayError(end)); // why it failed, which is no secret
    });
  });
}

export async function railwayJson<T>(args: string[], options?: Options): Promise<T> {
  return JSON.parse(await railway([...args, "--json"], options)) as T;
}

/** For commands that talk to the person, such as signing in. */
export function railwayInteractive(args: string[]): boolean {
  return spawnSync(CLI, args, { stdio: "inherit", env: ENV }).status === 0;
}

/** Ask Railway's API. `secret` keeps the answer out of the log. */
export async function api<T>(query: string, variables: object = {}, secret = false): Promise<T> {
  const args = ["api", query, "--variables", JSON.stringify(variables), "--compact"];
  return (JSON.parse(await railway(args, { quiet: secret })) as { data: T }).data;
}
