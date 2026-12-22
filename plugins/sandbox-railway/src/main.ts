// JSON-RPC 2.0 over stdio (newline-delimited). See src/reviewbyrobot/plugins/external.py for
// the protocol. stdout carries protocol messages only; logs go to stderr.

import { createInterface } from "node:readline";

import { FakeBackend } from "./fake.js";
import { RailwayBackend } from "./railway.js";
import { type Backend, PluginError, type Resources, type Sandbox, type SnapshotRef } from "./types.js";

const PROTOCOL_VERSION = 1;

type Params = Record<string, unknown>;
interface Request {
  jsonrpc: "2.0";
  id?: number | string;
  method: string;
  params?: Params;
}

function pickBackend(): Backend {
  const arg = process.argv.find((a) => a.startsWith("--backend="))?.split("=")[1];
  const choice = arg ?? process.env.REVIEWBYROBOT_RAILWAY_BACKEND ?? "railway";
  if (choice === "fake") return new FakeBackend();
  if (choice === "railway") return new RailwayBackend();
  throw new Error(`unknown backend ${choice}`);
}

const backend = pickBackend();

function send(message: object): void {
  process.stdout.write(`${JSON.stringify(message)}\n`);
}

function log(...args: unknown[]): void {
  process.stderr.write(`${args.map(String).join(" ")}\n`);
}

async function handle(req: Request): Promise<unknown> {
  const p = req.params ?? {};
  const sandbox = () => p.sandbox as Sandbox;
  const resources = () => (p.resources as Resources | undefined) ?? { cpu: 2, memory_gb: 4 };
  switch (req.method) {
    case "describe":
      return {
        protocol: PROTOCOL_VERSION,
        kind: "sandbox",
        name: backend.name,
        capabilities: backend.capabilities,
        setup_steps: backend.setupSteps(),
      };
    case "configure":
      await backend.configure((p.options as Record<string, string>) ?? {});
      return {};
    case "sandbox.create":
      return backend.create({
        labels: (p.labels as Record<string, string>) ?? {},
        resources: resources(),
        from_snapshot: (p.from_snapshot as never) ?? null,
        expose_port: (p.expose_port as number | null) ?? null,
      });
    case "sandbox.exec": {
      const exitCode = await backend.exec(
        {
          sandbox: sandbox(),
          command: String(p.command),
          env: (p.env as Record<string, string>) ?? {},
          cwd: (p.cwd as string | null) ?? null,
          timeout_s: Number(p.timeout_s ?? 600),
        },
        (kind, data) =>
          send({
            jsonrpc: "2.0",
            method: "sandbox.exec.output",
            params: { request_id: req.id, kind, data },
          }),
      );
      return { exit_code: exitCode };
    }
    case "sandbox.read_file":
      return { data_b64: (await backend.readFile(sandbox(), String(p.path))).toString("base64") };
    case "sandbox.write_file":
      await backend.writeFile(sandbox(), String(p.path), Buffer.from(String(p.data_b64), "base64"));
      return {};
    case "sandbox.snapshot":
      return backend.snapshot(sandbox(), String(p.name));
    case "sandbox.delete_snapshot":
      await backend.deleteSnapshot(p.snapshot as SnapshotRef);
      return {};
    case "sandbox.fork":
      return backend.fork(sandbox(), (p.labels as Record<string, string>) ?? {}, resources());
    case "sandbox.destroy":
      await backend.destroy(sandbox());
      return {};
    case "sandbox.list":
      return backend.list((p.labels as Record<string, string>) ?? {});
    default:
      throw Object.assign(new Error(`method not found: ${req.method}`), { code: -32601 });
  }
}

const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });

rl.on("line", (line) => {
  if (!line.trim()) return;
  let req: Request;
  try {
    req = JSON.parse(line) as Request;
  } catch {
    send({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "parse error" } });
    return;
  }
  // Requests are handled concurrently; each response carries its id.
  handle(req).then(
    (result) => {
      if (req.id !== undefined) send({ jsonrpc: "2.0", id: req.id, result });
    },
    (err: unknown) => {
      const code =
        typeof err === "object" && err !== null && "code" in err && typeof err.code === "number"
          ? err.code
          : err instanceof PluginError
            ? -32000
            : -32603;
      const message = err instanceof Error ? err.message : String(err);
      if (!(err instanceof PluginError)) log("error handling", req.method, err);
      if (req.id !== undefined) send({ jsonrpc: "2.0", id: req.id, error: { code, message } });
    },
  );
});

rl.on("close", () => process.exit(0));
log(`sandbox-railway plugin started (backend=${backend.name})`);
