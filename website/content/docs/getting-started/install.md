---
title: Install on Railway
linkTitle: Install on Railway
description: Create the Railway project, deploy the reviewer and open its web UI.
weight: 2
---

You end up with one Railway project that has two environments:

- **`production`** runs the reviewer, with a volume for its database;
- **`sandboxes`** stays empty. The code of pull requests runs there, away from the reviewer.

{{% steps %}}

### Get the code

```sh
git clone https://github.com/teamwebhq/reviewer.git
cd reviewer
```

### Create the project and its two environments

```sh
railway login
railway init --name pr-reviewer
railway environment new sandboxes
railway environment link production
```

The last command matters. Creating an environment also switches to it, and the reviewer belongs in `production`.

### Choose a region

The reviewer runs in Amsterdam unless you change `REGION` at the top of `deploy/railway/railway.ts`. Pick yours from [Railway's regions](https://docs.railway.com/deployments/regions) now. Moving later means moving the volume with the database.

### Create the service

```sh
(cd deploy/railway && npm install)
railway config apply --file deploy/railway/railway.ts
```

Railway shows what it is about to create: a service called `reviewer`, a volume called `reviewer-data`, and the service's variables. Confirm it. One of the variables, `ENCRYPTION_KEY`, is made for you. It protects everything you save later.

### Give it an address

```sh
railway domain --service reviewer --port 8000
```

This prints the address of your reviewer, such as `https://reviewer-production-….up.railway.app`. GitHub sends its webhooks there. Do this before the next step, because the reviewer reads its address when it starts. If you want a domain of your own, [set it up now](https://docs.railway.com/networking/domains) and set the variable `PUBLIC_URL` to it.

### Deploy

```sh
railway up --ci --service reviewer
```

The first build takes a few minutes.

### Sign in

Each time it starts, the reviewer prints a link that signs you in:

```sh
railway logs --service reviewer --lines 200 | grep "sign in"
```

Open the link. You stay signed in for 30 days.

{{< callout type="warning" >}}
Whoever has this link can change every setting. If your team shares the Railway project, or you want a link that survives a restart, set [`SETUP_TOKEN`](../../reference/configuration/).
{{< /callout >}}

{{% /steps %}}

You now see the reviewer, with nothing connected. Go on to [connect your accounts](../connect/).
