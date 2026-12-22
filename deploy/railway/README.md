# Deploying to Railway

```sh
npm install
npm run setup
```

This installs the reviewer, or upgrades one that is there, with the code in this checkout. `npm run setup -- --yes` asks nothing. People who only want to use the reviewer get the same from [`install.sh`](../../website/static/install.sh), as the [installation guide](https://pr-reviewer-docs.up.railway.app/docs/getting-started/install/) says.

- `setup.ts`: the questions, and the order of things.
- `project.ts`: finds, creates and updates the project.
- `railway.ts`: what the project consists of. Don't apply it by hand to a project that exists: `setup.ts` tells it the region, the size of the volume and the variables that are there, and without those Railway would change or delete them.
- `reviewer.ts`: talks to the running reviewer, to connect accounts.
- `railway-cli.ts`: runs the Railway CLI, which is a dependency, so nobody has to install it.

`npm run typecheck` checks the types.
