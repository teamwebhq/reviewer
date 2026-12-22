// The Railway Sandboxes backend, on Railway's official TypeScript SDK.
//
// - Relative paths and the default working directory resolve against WORKDIR.
// - Railway has no sandbox labels, so they are kept in a file inside each sandbox. The file
//   also records the sandbox id: a fork or a boot from a checkpoint starts with its source's
//   file, and the id tells the two apart until the new labels are written.

import { posix } from "node:path";

import {
  type ForkOptions,
  RailwayError,
  Sandbox as RailwaySandbox,
  type SandboxInfo,
  SandboxNotFoundError,
  type SandboxResources,
} from "railway";
import {
  type Backend,
  type CreateParams,
  type ExecParams,
  type OutputKind,
  PluginError,
  type Resources,
  type Sandbox,
  type SetupStep,
  type SnapshotRef,
} from "./types.js";

const WORKDIR = "/workspace";
const LABELS_FILE = "/var/lib/reviewbyrobot/sandbox.json";
const DEFAULT_IDLE_MINUTES = 60;
const LIST_PAGE = 500;
/** Labels are written straight after boot. Past this age, a sandbox without them isn't ours. */
const LABELS_GRACE_MS = 10 * 60_000;
const TIMEOUT_EXIT_CODE = 124;

type Labels = Record<string, string>;

export class RailwayBackend implements Backend {
  readonly name = "railway";
  readonly capabilities = ["snapshot", "fork", "public_url", "docker"];
  private auth: { token: string; authType: "project-token" } | null = null;
  private region: string | undefined;
  private idleMinutes = DEFAULT_IDLE_MINUTES;
  private handles = new Map<string, RailwaySandbox>();
  /** Known labels by sandbox id; null for a sandbox that isn't ours. */
  private labels = new Map<string, Labels | null>();

  setupSteps(): SetupStep[] {
    return [
      {
        id: "railway-token",
        title: "Railway sandbox access",
        fields: [
          {
            name: "token",
            label: "Project token for the sandboxes environment",
            secret: true,
            help:
              "Railway dashboard → your project → Settings → Tokens → create a token scoped to " +
              "the sandboxes environment. Sandboxes are created in the token's environment, so keep that " +
              "environment empty of services.",
            help_url: "https://docs.railway.com/integrations/api#project-token",
          },
        ],
      },
    ];
  }

  async configure(options: Record<string, string>): Promise<void> {
    // Railway sets this in every service, and the SDK prefers it over the token's own
    // environment. That would aim sandboxes at the environment the reviewer itself runs in.
    delete process.env.RAILWAY_ENVIRONMENT_ID;

    this.auth = options.token ? { token: options.token, authType: "project-token" } : null;
    this.region = options.region || undefined;
    const idle = Number(options.idle_minutes ?? DEFAULT_IDLE_MINUTES);
    if (!Number.isInteger(idle) || idle < 1) {
      throw new PluginError(`idle_minutes must be a positive whole number, got ${options.idle_minutes}`);
    }
    this.idleMinutes = idle;
  }

  create(params: CreateParams): Promise<Sandbox> {
    return this.call(async (auth) => {
      const options: ForkOptions = {
        destroyAfterIdleMinutes: this.idleMinutes,
        resources: toRailwayResources(params.resources),
        // Railway only publishes domains for sandboxes on the environment's private network.
        ...(params.expose_port === null
          ? { networkIsolation: "ISOLATED" as const }
          : { networkIsolation: "PRIVATE" as const, domains: [{ port: params.expose_port }] }),
      };
      // A checkpoint boots in the region it was captured in; passing another is rejected.
      const handle = params.from_snapshot
        ? await RailwaySandbox.create(params.from_snapshot.id, { ...auth, ...options })
        : await RailwaySandbox.create({ ...auth, ...options, region: this.region });
      return this.adopt(handle, params.labels);
    });
  }

  exec(params: ExecParams, onOutput: (kind: OutputKind, data: string) => void): Promise<number> {
    return this.call(async () => {
      const handle = await this.connect(params.sandbox.id);
      // A long, quiet command must not look idle to Railway.
      const beat = setInterval(
        () => {
          handle.heartbeat().catch((err: unknown) => {
            process.stderr.write(`heartbeat for ${handle.id} failed: ${String(err)}\n`);
          });
        },
        (this.idleMinutes * 60_000) / 4,
      );
      try {
        // A durable exec (the default) survives a dropped connection, which matters for long
        // agent runs. The cost: over ~8 MiB of unread output, the middle can be lost, so
        // commands with large output should write to a file.
        // Railway sets PORT in a sandbox. That is meant for apps it hosts itself, and would move the
        // app under review to a port that its repository doesn't expect.
        const command = "PORT" in params.env ? params.command : `unset PORT\n${params.command}`;
        const result = await handle.exec(command, {
          cwd: params.cwd ? resolvePath(params.cwd) : WORKDIR,
          env: params.env,
          timeoutSec: params.timeout_s,
          captureOutput: false,
          onStdout: (chunk) => onOutput("stdout", chunk),
          onStderr: (chunk) => onOutput("stderr", chunk),
        });
        if (result.timedOut) return TIMEOUT_EXIT_CODE;
        if (result.exitCode === null) throw new PluginError("command ended without an exit code");
        return result.exitCode;
      } finally {
        clearInterval(beat);
      }
    });
  }

  readFile(sandbox: Sandbox, path: string): Promise<Buffer> {
    return this.call(async () => {
      const handle = await this.connect(sandbox.id);
      return Buffer.from(await handle.files.read(resolvePath(path), { format: "bytes" }));
    });
  }

  writeFile(sandbox: Sandbox, path: string, data: Buffer): Promise<void> {
    return this.call(async () => {
      const handle = await this.connect(sandbox.id);
      await handle.files.write(resolvePath(path), data);
    });
  }

  /** Railway keys checkpoints by name: reusing a name replaces the earlier checkpoint. */
  snapshot(sandbox: Sandbox, name: string): Promise<SnapshotRef> {
    return this.call(async () => {
      const handle = await this.connect(sandbox.id);
      const checkpoint = await handle.checkpoint(name);
      return { provider: this.name, id: checkpoint.key, name };
    });
  }

  deleteSnapshot(snapshot: SnapshotRef): Promise<void> {
    return this.call(async (auth) => {
      const found = (await RailwaySandbox.checkpoints(auth)).find((c) => c.key === snapshot.id);
      if (found) await RailwaySandbox.deleteCheckpoint(found.id, auth);
    });
  }

  fork(sandbox: Sandbox, labels: Labels, resources: Resources): Promise<Sandbox> {
    return this.call(async () => {
      const source = await this.connect(sandbox.id);
      // Railway gives a fork its own size and idle timeout, not its source's.
      const copy = await source.fork({
        destroyAfterIdleMinutes: this.idleMinutes,
        resources: toRailwayResources(resources),
      });
      return this.adopt(copy, labels);
    });
  }

  destroy(sandbox: Sandbox): Promise<void> {
    return this.call(async () => {
      try {
        const handle = await this.connect(sandbox.id);
        await handle.destroy();
      } catch (err) {
        if (!(err instanceof SandboxNotFoundError)) throw err;
      }
      this.forget(sandbox.id);
    });
  }

  list(labels: Labels): Promise<Sandbox[]> {
    return this.call(async (auth) => {
      // The listing includes destroyed sandboxes, so it keeps growing. The SDK doesn't return
      // the page cursor, but it is the id of the last sandbox on the page.
      const infos: SandboxInfo[] = [];
      let page: SandboxInfo[];
      do {
        page = await RailwaySandbox.list({ ...auth, first: LIST_PAGE, after: infos.at(-1)?.id });
        infos.push(...page);
      } while (page.length > 0);
      const live = infos.filter((info) => info.status === "RUNNING" || info.status === "SLEEPING");
      const found = await Promise.all(
        live.map(async (info): Promise<Sandbox | null> => {
          const own = await this.readLabels(info.id, Date.parse(info.createdAt));
          if (!own || !Object.entries(labels).every(([k, v]) => own[k] === v)) return null;
          return this.describe(info.id, own, info.domains);
        }),
      );
      return found.filter((sb) => sb !== null);
    });
  }

  /** Run an operation with credentials, turning SDK errors into plugin errors. */
  private async call<T>(
    fn: (auth: { token: string; authType: "project-token" }) => Promise<T>,
  ): Promise<T> {
    if (!this.auth) throw new PluginError("the Railway sandbox plugin needs a project token");
    try {
      return await fn(this.auth);
    } catch (err) {
      if (err instanceof RailwayError) {
        throw new PluginError(`${err.name}: ${err.message}`, { cause: err });
      }
      throw err;
    }
  }

  private async connect(id: string): Promise<RailwaySandbox> {
    let handle = this.handles.get(id);
    if (!handle) {
      handle = await RailwaySandbox.connect(id, this.auth ?? {});
      this.handles.set(id, handle);
    }
    return handle;
  }

  /** Label a sandbox we just created. If that fails, destroy it: nobody else knows its id. */
  private async adopt(handle: RailwaySandbox, labels: Labels): Promise<Sandbox> {
    try {
      await handle.files.mkdir(WORKDIR);
      await handle.files.write(LABELS_FILE, JSON.stringify({ id: handle.id, labels }));
    } catch (err) {
      await handle.destroy().catch((cleanup: unknown) => {
        process.stderr.write(`could not destroy ${handle.id}: ${String(cleanup)}\n`);
      });
      throw err;
    }
    this.handles.set(handle.id, handle);
    this.labels.set(handle.id, { ...labels });
    return this.describe(handle.id, labels, handle.domains);
  }

  private async readLabels(id: string, createdAt: number): Promise<Labels | null> {
    const known = this.labels.get(id);
    if (known !== undefined) return known;
    try {
      const handle = await this.connect(id);
      if (await handle.files.exists(LABELS_FILE)) {
        const saved = JSON.parse(await handle.files.read(LABELS_FILE)) as { id: string; labels: Labels };
        if (saved.id === id) {
          this.labels.set(id, saved.labels);
          return saved.labels;
        }
      }
      // Remember strangers, so that listing doesn't keep resetting their idle timers.
      if (Date.now() - createdAt > LABELS_GRACE_MS) {
        this.labels.set(id, null);
        this.handles.delete(id);
      }
    } catch (err) {
      // It may have been destroyed since the listing. The next listing tries again.
      process.stderr.write(`could not read labels of ${id}: ${String(err)}\n`);
    }
    return null;
  }

  private describe(id: string, labels: Labels, domains: Array<{ domain: string }>): Sandbox {
    const domain = domains[0]?.domain;
    return {
      provider: this.name,
      id,
      labels: { ...labels },
      public_url: domain ? `https://${domain}` : null,
    };
  }

  private forget(id: string): void {
    this.handles.delete(id);
    this.labels.delete(id);
  }
}

function toRailwayResources(resources: Resources): SandboxResources {
  return { cpu: resources.cpu, memoryGB: resources.memory_gb };
}

function resolvePath(path: string): string {
  return posix.resolve(WORKDIR, path);
}
