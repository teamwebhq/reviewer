// What a reviewer consists of on Railway, and how to find, create and update it.

import { join } from "node:path";
import { api, railway, railwayJson } from "./railway-cli.ts";

const HERE = import.meta.dirname;
const ROOT = join(HERE, "..", "..");
const VOLUME = "reviewer-data"; // nothing else has one, so it tells a reviewer from other projects
const SANDBOXES = "sandboxes";

export interface Workspace {
  id: string;
  name: string;
  plan: string;
}

export interface Region {
  name: string;
  label: string;
  country: string;
}

export interface Install {
  projectId: string;
  projectName: string;
  /** Where the reviewer runs. */
  environmentId: string;
  environmentName: string;
  /** Where pull requests run. */
  sandboxesId: string | null;
  /** Null until the volume is there. */
  volume: { instanceId: string; region: string; sizeMB: number } | null;
}

interface Edges<T> {
  edges: { node: T }[];
}
interface ProjectNode {
  id: string;
  name: string;
  deletedAt: string | null;
  services: Edges<{ name: string }>;
  environments: Edges<{
    id: string;
    name: string;
    volumeInstances: Edges<{ id: string; region: string; sizeMB: number; volume: { name: string } }>;
  }>;
}
const PROJECT = `id name deletedAt services { edges { node { name } } }
  environments { edges { node { id name
    volumeInstances { edges { node { id region sizeMB volume { name } } } } } } }`;

export async function workspaces(): Promise<Workspace[]> {
  const me = await railwayJson<{ workspaces: { id: string; name: string }[] }>(["whoami"], {
    quiet: true,
  });
  return Promise.all(
    me.workspaces.map(async ({ id, name }) => {
      const { workspace } = await api<{ workspace: { plan: string } }>(
        "query ($id: String!) { workspace(workspaceId: $id) { plan } }",
        { id },
      );
      return { id, name, plan: workspace.plan };
    }),
  );
}

export async function regions(): Promise<Region[]> {
  type Raw = { name: string; region: string; country: string; deploymentConstraints: object | null };
  const { regions } = await api<{ regions: Raw[] }>(
    "{ regions { name region country deploymentConstraints { __typename } } }",
  );
  return regions
    .filter((r) => !r.deploymentConstraints) // the others are old, or not for everyone
    .map((r) => ({ name: r.name, label: r.region, country: r.country }));
}

/** The reviewers in these workspaces, also those whose installation was interrupted. */
export async function findInstalls(): Promise<Install[]> {
  const listed = await railwayJson<ProjectNode[]>(["list"], { quiet: true }); // all of someone's projects
  const maybe = listed.filter((p) => {
    if (p.deletedAt) return false;
    const services = p.services.edges.map((s) => s.node.name);
    const interrupted =
      !services.length && p.environments.edges.some((e) => e.node.name === SANDBOXES);
    return services.includes("reviewer") || interrupted;
  });
  const found = await Promise.all(maybe.map((p) => readInstall(p.id)));
  return found.filter((install) => install !== null);
}

async function readInstall(id: string): Promise<Install | null> {
  const { project } = await api<{ project: ProjectNode }>(
    `query ($id: String!) { project(id: $id) { ${PROJECT} } }`,
    { id },
  );
  const environments = project.environments.edges.map((e) => e.node);
  const volumeOf = (e: (typeof environments)[number]) =>
    e.volumeInstances.edges.map((v) => v.node).find((v) => v.volume.name === VOLUME);
  const home =
    environments.find(volumeOf) ??
    // Interrupted before there was a volume. Then nothing else may be in there.
    (project.services.edges.length ? undefined : environments.find((e) => e.name !== SANDBOXES));
  if (!home) return null;
  const volume = volumeOf(home);
  return {
    projectId: project.id,
    projectName: project.name,
    environmentId: home.id,
    environmentName: home.name,
    sandboxesId: environments.find((e) => e.name === SANDBOXES)?.id ?? null,
    volume: volume
      ? { instanceId: volume.id, region: volume.region, sizeMB: volume.sizeMB }
      : null,
  };
}

export async function createProject(workspaceId: string, name: string): Promise<Install> {
  const { projectCreate } = await api<{ projectCreate: { id: string } }>(
    "mutation ($input: ProjectCreateInput!) { projectCreate(input: $input) { id } }",
    { input: { workspaceId, name, defaultEnvironmentName: "production" } },
  );
  const install = await readInstall(projectCreate.id);
  if (!install) throw new Error("Railway created the project without an environment");
  return install;
}

/** Pull requests run in an environment of their own, away from the reviewer. */
export async function ensureSandboxes(install: Install): Promise<void> {
  if (install.sandboxesId) return;
  const { environmentCreate } = await api<{ environmentCreate: { id: string } }>(
    "mutation ($input: EnvironmentCreateInput!) { environmentCreate(input: $input) { id } }",
    { input: { projectId: install.projectId, name: SANDBOXES } },
  );
  install.sandboxesId = environmentCreate.id;
}

export interface Change {
  summary: string;
  severity: string;
  details?: string[];
}
interface Plan {
  changeSet: { changes: Change[] };
}

function config(command: "plan" | "apply", install: Install): string[] {
  const where = ["--project", install.projectId, "--environment", install.environmentId];
  return ["config", command, "--file", join(HERE, "railway.ts"), ...where];
}

/** What railway.ts has to know to leave what is there alone. */
async function configEnv(install: Install, region: string): Promise<Record<string, string>> {
  let names: string[] = [];
  if (install.volume) {
    const listed = await railwayJson<Record<string, string>>(
      ["variable", "list", "-p", install.projectId, "-e", install.environmentId, "-s", "reviewer"],
      { quiet: true },
    );
    names = Object.keys(listed).filter((name) => !name.startsWith("RAILWAY_"));
  }
  return {
    REVIEWER_REGION: install.volume?.region ?? region,
    REVIEWER_VOLUME_MB: String(install.volume?.sizeMB ?? ""),
    REVIEWER_VARIABLES: names.join(","),
  };
}

export async function planChanges(install: Install, region: string): Promise<Change[]> {
  const env = await configEnv(install, region);
  return (await railwayJson<Plan>(config("plan", install), { env })).changeSet.changes;
}

/** Never applies a destructive change: Railway refuses those without --confirm-destructive. */
export async function applyChanges(install: Install, region: string): Promise<void> {
  const env = await configEnv(install, region);
  await railwayJson([...config("apply", install), "--yes"], { env });
}

interface Domain {
  domain: string;
  type: string;
}

/** The reviewer's address. A domain of your own comes before the one from Railway. */
export async function ensureAddress(install: Install): Promise<string> {
  const where = ["--project", install.projectId, "-e", install.environmentId, "-s", "reviewer"];
  const list = () => railwayJson<{ domains: Domain[] }>(["domain", "list", ...where]);
  let { domains } = await list();
  if (!domains.length) {
    await railway(["domain", ...where, "--port", "8000"]);
    ({ domains } = await list());
  }
  const best = domains.find((d) => d.type !== "service") ?? domains[0];
  if (!best) throw new Error("the reviewer has no address");
  return `https://${best.domain}`;
}

interface Deployment {
  id: string;
  status: string;
  meta?: { cliMessage?: string };
}

const deployments = (install: Install) =>
  railwayJson<Deployment[]>([
    ...["deployment", "list", "-p", install.projectId, "-e", install.environmentId],
    ...["-s", "reviewer", "--limit", "20"],
  ]);

const MESSAGE = "Review By Robot ";
const OLD_MESSAGE = "PR Reviewer "; // from before the project was renamed

/** The commit that is running, if this command put it there. */
export async function runningCommit(install: Install): Promise<{ commit: string | null } | null> {
  if (!install.volume) return null;
  const running = (await deployments(install)).find((d) => d.status === "SUCCESS");
  if (!running) return null;
  const message = running.meta?.cliMessage ?? "";
  const ours = [MESSAGE, OLD_MESSAGE].find((start) => message.startsWith(start));
  return { commit: ours ? message.slice(ours.length).trim() : null };
}

export async function deploy(install: Install, commit: string): Promise<void> {
  const before = new Set((await deployments(install)).map((d) => d.id)); // empty the first time
  const where = ["-p", install.projectId, "-e", install.environmentId, "-s", "reviewer"];
  await railway(["up", "--ci", ...where, "--message", MESSAGE + commit], { cwd: ROOT });
  for (let attempt = 0; attempt < 100; attempt++) {
    const ours = (await deployments(install)).find((d) => !before.has(d.id));
    if (ours?.status === "SUCCESS") return;
    if (ours && ["FAILED", "CRASHED", "REMOVED"].includes(ours.status)) {
      throw new Error("The new version was built, but it doesn't start. The old one keeps running.");
    }
    await new Promise((resolve) => setTimeout(resolve, 3000));
  }
  throw new Error("The new version was built, but it isn't up after five minutes.");
}

export async function backUp(install: Install, commit: string): Promise<void> {
  if (!install.volume) return;
  await api(
    `mutation ($id: String!, $name: String) {
      volumeInstanceBackupCreate(volumeInstanceId: $id, name: $name) { __typename }
    }`,
    { id: install.volume.instanceId, name: `Before upgrading to ${commit.slice(0, 7)}` },
  );
}
