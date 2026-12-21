# Deploying to Railway

You need a Railway project with two environments, for example `app` and `sandboxes`. The reviewer runs in `app`. `sandboxes` stays empty: pull requests run there, on its private network.

From the root of this repository, signed in with `railway login`:

```sh
(cd deploy/railway && npm install)
export P=<project id>
railway config apply --file deploy/railway/railway.ts --project $P --environment app
railway domain --project $P --environment app --service reviewer --port 8000
railway up --project $P --environment app --service reviewer
```

`railway.ts` names the project `reviewer` and picks a region; change both to taste before the first apply.

Then open the sign-in link. Unless you set `SETUP_TOKEN`, a new one is printed in the service's log at each start:

```sh
railway logs --project $P --environment app --service reviewer | grep 'sign in'
```

Under **Connections**:

1. **GitHub:** create the App, then install it on your repositories.
2. **Railway:** a project token for the `sandboxes` environment (project → Settings → Tokens).
3. **Claude:** a token from `claude setup-token`, or an API key.

To update, run `railway up` again. The service has one replica and a volume, so it is down for a moment, and GitHub doesn't resend webhooks from that time. Interrupted reviews start again by themselves.
