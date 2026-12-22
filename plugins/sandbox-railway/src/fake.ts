// A local backend: each sandbox is a temp directory and commands run with `bash -c`.
// It exists to test the JSON-RPC protocol and the Python bridge end to end without
// Railway credentials. It provides no isolation; never use it for real PRs.

import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { cp, mkdir, mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, relative, resolve } from "node:path";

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

export class FakeBackend implements Backend {
  readonly name = "railway-fake";
  readonly capabilities = ["snapshot", "fork"];
  private base = "";
  private sandboxes = new Map<string, Sandbox>();
  private counter = 0;

  setupSteps(): SetupStep[] {
    return [];
  }

  async configure(options: Record<string, string>): Promise<void> {
    this.base = options.root ?? (await mkdtemp(join(tmpdir(), "reviewbyrobot-railway-fake-")));
    await mkdir(join(this.base, "sandboxes"), { recursive: true });
    await mkdir(join(this.base, "snapshots"), { recursive: true });
  }

  private root(sandbox: Sandbox): string {
    if (!this.sandboxes.has(sandbox.id)) throw new PluginError(`unknown sandbox ${sandbox.id}`);
    return join(this.base, "sandboxes", sandbox.id);
  }

  private path(sandbox: Sandbox, path: string): string {
    const root = resolve(this.root(sandbox));
    const target = resolve(root, path.replace(/^\/+/, ""));
    const rel = relative(root, target);
    if (rel.startsWith("..")) throw new PluginError(`path escapes sandbox: ${path}`);
    return target;
  }

  private register(labels: Record<string, string>): Sandbox {
    const sandbox: Sandbox = {
      provider: this.name,
      id: `sb-${++this.counter}`,
      labels: { ...labels },
      public_url: null,
    };
    this.sandboxes.set(sandbox.id, sandbox);
    return sandbox;
  }

  async create(params: CreateParams): Promise<Sandbox> {
    const sandbox = this.register(params.labels);
    const root = join(this.base, "sandboxes", sandbox.id);
    if (params.from_snapshot) {
      const source = join(this.base, "snapshots", params.from_snapshot.id);
      try {
        await stat(source);
      } catch {
        this.sandboxes.delete(sandbox.id);
        throw new PluginError(`unknown snapshot ${params.from_snapshot.id}`);
      }
      await cp(source, root, { recursive: true, verbatimSymlinks: true });
    } else {
      await mkdir(root, { recursive: true });
    }
    return sandbox;
  }

  exec(params: ExecParams, onOutput: (kind: OutputKind, data: string) => void): Promise<number> {
    const cwd = params.cwd ? this.path(params.sandbox, params.cwd) : this.root(params.sandbox);
    return new Promise((resolvePromise, reject) => {
      const child = spawn("bash", ["-c", params.command], {
        cwd,
        env: { PATH: process.env.PATH ?? "/usr/bin:/bin", ...params.env },
      });
      const timer = setTimeout(() => child.kill("SIGKILL"), params.timeout_s * 1000);
      let timedOut = false;
      child.on("exit", (_code, signal) => {
        if (signal === "SIGKILL") timedOut = true;
      });
      child.stdout.on("data", (chunk: Buffer) => onOutput("stdout", chunk.toString()));
      child.stderr.on("data", (chunk: Buffer) => onOutput("stderr", chunk.toString()));
      child.on("error", (err) => {
        clearTimeout(timer);
        reject(err);
      });
      child.on("close", (code) => {
        clearTimeout(timer);
        resolvePromise(timedOut ? 124 : (code ?? 1));
      });
    });
  }

  async readFile(sandbox: Sandbox, path: string): Promise<Buffer> {
    try {
      return await readFile(this.path(sandbox, path));
    } catch (err) {
      if (err instanceof PluginError) throw err;
      throw new PluginError(`no such file: ${path}`);
    }
  }

  async writeFile(sandbox: Sandbox, path: string, data: Buffer): Promise<void> {
    const target = this.path(sandbox, path);
    await mkdir(dirname(target), { recursive: true });
    await writeFile(target, data);
  }

  async snapshot(sandbox: Sandbox, name: string): Promise<SnapshotRef> {
    const id = `snap-${createHash("sha256").update(`${sandbox.id}:${name}`).digest("hex").slice(0, 12)}`;
    const dest = join(this.base, "snapshots", id);
    await rm(dest, { recursive: true, force: true });
    await cp(this.root(sandbox), dest, { recursive: true, verbatimSymlinks: true });
    return { provider: this.name, id, name };
  }

  async deleteSnapshot(snapshot: SnapshotRef): Promise<void> {
    await rm(join(this.base, "snapshots", snapshot.id), { recursive: true, force: true });
  }

  async fork(sandbox: Sandbox, labels: Record<string, string>, _resources: Resources): Promise<Sandbox> {
    const source = this.root(sandbox);
    const copy = this.register(labels);
    await cp(source, join(this.base, "sandboxes", copy.id), { recursive: true, verbatimSymlinks: true });
    return copy;
  }

  async destroy(sandbox: Sandbox): Promise<void> {
    if (this.sandboxes.delete(sandbox.id)) {
      await rm(join(this.base, "sandboxes", sandbox.id), { recursive: true, force: true });
    }
  }

  async list(labels: Record<string, string>): Promise<Sandbox[]> {
    return [...this.sandboxes.values()].filter((sb) =>
      Object.entries(labels).every(([k, v]) => sb.labels[k] === v),
    );
  }
}
