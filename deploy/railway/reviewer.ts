// Talks to a running reviewer: is it up, is it busy, and what is connected?

import { railway, railwayJson } from "./railway-cli.ts";
import type { Install } from "./project.ts";

export interface Health {
  /** Jobs that are running or due. Older versions don't say. */
  busy?: number;
}

export async function health(url: string): Promise<Health | null> {
  try {
    const response = await fetch(`${url}/healthz`, { signal: AbortSignal.timeout(10_000) });
    return response.ok ? ((await response.json()) as Health) : null;
  } catch {
    return null;
  }
}

type Status = Record<"forge" | "sandbox" | "agent" | "store", Record<string, boolean>>;

/** The web UI, signed in with the token that the reviewer prints when it starts. */
export class WebUi {
  readonly url: string;
  readonly signInLink: string;
  readonly #cookie: string;

  private constructor(url: string, token: string, cookie: string) {
    this.url = url;
    this.signInLink = `${url}/setup?token=${encodeURIComponent(token)}`;
    this.#cookie = cookie;
  }

  /** Null if there is no token that works, for example because SETUP_TOKEN is sealed. */
  static async open(install: Install, url: string): Promise<WebUi | null> {
    for (let attempt = 0; attempt < 10; attempt++) {
      const token = await findToken(install);
      if (token) {
        const response = await fetch(`${url}/login?token=${encodeURIComponent(token)}`, {
          redirect: "manual",
        });
        const cookie = response.headers.getSetCookie().find((c) => c.startsWith("session="));
        if (response.status === 303 && cookie) return new WebUi(url, token, cookie.split(";")[0]!);
      }
      await new Promise((resolve) => setTimeout(resolve, 3000)); // the log can be a little late
    }
    return null;
  }

  /** Which steps are done. Null if this version of the reviewer doesn't say. */
  async status(): Promise<Status | null> {
    const response = await fetch(`${this.url}/setup/status`, { headers: { cookie: this.#cookie } });
    return response.ok ? ((await response.json()) as Status) : null;
  }

  /** Fill in a form of the Connections page. */
  async connect(kind: string, step: string, values: Record<string, string>): Promise<void> {
    const response = await fetch(`${this.url}/setup/${kind}/${step}`, {
      method: "POST",
      headers: { cookie: this.#cookie },
      body: new URLSearchParams(values),
      redirect: "manual",
    });
    if (response.status !== 303) throw new Error(`the reviewer didn't accept it (${response.status})`);
  }
}

async function findToken(install: Install): Promise<string | null> {
  const where = ["-p", install.projectId, "-e", install.environmentId, "-s", "reviewer"];
  const variables = await railwayJson<Record<string, string>>(["variable", "list", ...where], {
    quiet: true,
  });
  if (variables.SETUP_TOKEN) return variables.SETUP_TOKEN;
  const log = await railway(["logs", ...where, "--lines", "500"], { quiet: true });
  return [...log.matchAll(/\/login\?token=([\w-]+)/g)].at(-1)?.[1] ?? null;
}

/** What is wrong with a Railway token for the sandboxes, if anything. */
export async function problemWithToken(install: Install, token: string): Promise<string | null> {
  const response = await fetch("https://backboard.railway.com/graphql/v2", {
    method: "POST",
    headers: { "content-type": "application/json", "project-access-token": token },
    body: JSON.stringify({ query: "{ projectToken { projectId environmentId } }" }),
  });
  type Answer = { data?: { projectToken?: { projectId: string; environmentId: string } } };
  const found = ((await response.json().catch(() => ({}))) as Answer).data?.projectToken;
  if (!found) return "Railway doesn't know this token. Copy it again, or create another one.";
  if (found.projectId !== install.projectId) return "This token belongs to another project.";
  if (found.environmentId !== install.sandboxesId) {
    return "This token is for another environment. Delete it, and create one for sandboxes.";
  }
  return null;
}
