// The reviewer on Railway: one service with a volume for its SQLite database.
//
// Apply it to the environment the reviewer runs in, never to the one its sandboxes run in:
// that one must stay empty. See README.md for the whole installation.

import { defineRailway, project, service, volume } from "railway/iac";

// Pick the region before the first apply. Without one here, or with a different one later,
// Railway plans a destructive change to the volume that holds the database.
const REGION = "europe-west4-drams3a";

export default defineRailway(() => {
  const data = volume("reviewer-data", { sizeMB: 5000, region: REGION });

  // No source: the code is uploaded with `railway up`.
  const reviewer = service("reviewer", {
    build: { builder: "DOCKERFILE", dockerfilePath: "Dockerfile" },
    healthcheck: "/healthz",
    regions: { [REGION]: 1 }, // one replica: SQLite has one writer, and jobs run inside the service
    volumeMounts: { "/data": data },
    env: {
      FORGE: "github",
      SANDBOX: "railway",
      AGENT: "claude",
      PORT: "8000",
      DATABASE_PATH: "/data/reviewer.db",
      PUBLIC_URL: "https://${{RAILWAY_PUBLIC_DOMAIN}}",
      // Made on the first apply and kept from then on. Everything saved in /setup is encrypted
      // with it, so losing it means setting up again.
      ENCRYPTION_KEY: { generator: "${{secret(64)}}", isSealed: true, preserveExisting: true },
    },
  });

  return project("reviewer", { resources: [data, reviewer] });
});
