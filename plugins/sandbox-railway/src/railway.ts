// The real Railway Sandboxes backend.
//
// Not implemented yet: it is built in milestone 0 (the spike) against Railway's official
// TypeScript sandbox SDK, which needs a Railway project, a project token for the
// `pr-sandboxes` environment, and a Hobby plan or above to test against. Until then every
// operation fails loudly instead of pretending to work.

import {
  type Backend,
  type CreateParams,
  type ExecParams,
  type OutputKind,
  PluginError,
  type Sandbox,
  type SetupStep,
  type SnapshotRef,
} from "./types.js";

const NOT_YET = "the Railway backend is not implemented yet (milestone 0)";

export class RailwayBackend implements Backend {
  readonly name = "railway";
  readonly capabilities = ["snapshot", "fork", "public_url", "docker"];
  private options: Record<string, string> = {};

  setupSteps(): SetupStep[] {
    return [
      {
        id: "railway-token",
        title: "Railway sandbox access",
        fields: [
          {
            name: "token",
            label: "Project token for the pr-sandboxes environment",
            secret: true,
            help: "Railway dashboard → your project → Settings → Tokens → create a token scoped to pr-sandboxes.",
            help_url: "https://docs.railway.com/sandboxes",
          },
          { name: "environment_id", label: "pr-sandboxes environment ID", secret: false },
        ],
      },
    ];
  }

  async configure(options: Record<string, string>): Promise<void> {
    this.options = options;
  }

  async create(_params: CreateParams): Promise<Sandbox> {
    throw new PluginError(NOT_YET);
  }

  async exec(_params: ExecParams, _onOutput: (kind: OutputKind, data: string) => void): Promise<number> {
    throw new PluginError(NOT_YET);
  }

  async readFile(_sandbox: Sandbox, _path: string): Promise<Buffer> {
    throw new PluginError(NOT_YET);
  }

  async writeFile(_sandbox: Sandbox, _path: string, _data: Buffer): Promise<void> {
    throw new PluginError(NOT_YET);
  }

  async snapshot(_sandbox: Sandbox, _name: string): Promise<SnapshotRef> {
    throw new PluginError(NOT_YET);
  }

  async fork(_sandbox: Sandbox, _labels: Record<string, string>): Promise<Sandbox> {
    throw new PluginError(NOT_YET);
  }

  async destroy(_sandbox: Sandbox): Promise<void> {
    throw new PluginError(NOT_YET);
  }

  async list(_labels: Record<string, string>): Promise<Sandbox[]> {
    throw new PluginError(NOT_YET);
  }
}
