// Mirrors reviewbyrobot.domain (Python). Keep field names in snake_case: these are the wire format.

export interface Sandbox {
  provider: string;
  id: string;
  labels: Record<string, string>;
  public_url: string | null;
}

export interface SnapshotRef {
  provider: string;
  id: string;
  name: string;
}

export interface Resources {
  cpu: number;
  memory_gb: number;
}

export interface SetupField {
  name: string;
  label: string;
  secret?: boolean;
  help?: string;
  help_url?: string | null;
}

export interface SetupStep {
  id: string;
  title: string;
  fields?: SetupField[];
  redirect_flow?: boolean;
}

export type OutputKind = "stdout" | "stderr";

export interface CreateParams {
  labels: Record<string, string>;
  resources: Resources;
  from_snapshot: SnapshotRef | null;
  expose_port: number | null;
}

export interface ExecParams {
  sandbox: Sandbox;
  command: string;
  env: Record<string, string>;
  cwd: string | null;
  timeout_s: number;
}

/** What a sandbox backend must do. `main.ts` maps JSON-RPC methods onto this. */
export interface Backend {
  readonly name: string;
  readonly capabilities: string[];
  setupSteps(): SetupStep[];
  configure(options: Record<string, string>): Promise<void>;
  create(params: CreateParams): Promise<Sandbox>;
  exec(params: ExecParams, onOutput: (kind: OutputKind, data: string) => void): Promise<number>;
  readFile(sandbox: Sandbox, path: string): Promise<Buffer>;
  writeFile(sandbox: Sandbox, path: string, data: Buffer): Promise<void>;
  snapshot(sandbox: Sandbox, name: string): Promise<SnapshotRef>;
  deleteSnapshot(snapshot: SnapshotRef): Promise<void>;
  fork(sandbox: Sandbox, labels: Record<string, string>, resources: Resources): Promise<Sandbox>;
  destroy(sandbox: Sandbox): Promise<void>;
  list(labels: Record<string, string>): Promise<Sandbox[]>;
}

export class PluginError extends Error {}
