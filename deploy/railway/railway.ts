// The reviewer on Railway: one service with a volume for its SQLite database.
//
// Apply it to the environment the reviewer runs in, never to the one its sandboxes run in:
// that one must stay empty. See README.md for the whole installation.

import { defineRailway, preserve, project, service, volume } from "railway/iac";

// `setup.ts` says what is there already, so that an upgrade leaves it alone. Railway would delete
// variables that aren't in this file, and a different region means a new volume.
const REGION = process.env.REVIEWER_REGION || "europe-west4-drams3a";
const VOLUME_MB = Number(process.env.REVIEWER_VOLUME_MB) || 5000;
const existing = (process.env.REVIEWER_VARIABLES || "").split(",").filter(Boolean);

export default defineRailway(() => {
  const data = volume("reviewer-data", { sizeMB: VOLUME_MB, region: REGION });
  const env = {
    FORGE: "github",
    SANDBOX: "railway",
    AGENT: "claude",
    PORT: "8000",
    DATABASE_PATH: "/data/reviewer.db",
    PUBLIC_URL: "https://${{RAILWAY_PUBLIC_DOMAIN}}",
  };
  const kept = Object.keys(env).filter((name) => existing.includes(name));

  // No source: the code is uploaded with `railway up`.
  const reviewer = service("reviewer", {
    build: { builder: "DOCKERFILE", dockerfilePath: "Dockerfile" },
    healthcheck: "/healthz",
    regions: { [REGION]: 1 }, // one replica: SQLite has one writer, and jobs run inside the service
    volumeMounts: { "/data": data },
    env: {
      ...env,
      ...Object.fromEntries(kept.map((name) => [name, preserve()])),
      // Made on the first apply and kept from then on. Everything saved in /setup is encrypted
      // with it, so losing it means setting up again.
      ENCRYPTION_KEY: { generator: "${{secret(64)}}", isSealed: true, preserveExisting: true },
    },
  });

  return project("reviewer", {
    // Set by someone in the dashboard, such as SETUP_TOKEN.
    variables: { ignore: existing.filter((name) => !(name in env) && name !== "ENCRYPTION_KEY") },
    resources: [data, reviewer],
  });
});
