# Google Calendar, Gmail and Drive

Google lets no app sign users in that it does not know, so whoever runs PAI registers it at Google once. Until the two keys are
in `.env`, the Google services are not shown under Integrations.

## 1. Register PAI at Google

**One Google account, the quick way.** Open Google's setup page for personal use:
<https://console.cloud.google.com/auth/overview/personal?apis=ws,wsmcp,tasksmcp&clientType=web&isAgent=true>

1. Choose or create a project, and enter a name such as `PAI`.
2. Under **Authorized redirect URIs** add the address below, exactly as written.
3. Leave **Use this client for an AI-powered agent** ticked.
4. Accept the policy, press **Continue**, and copy the **Client ID** and **Client secret**.

This client works only for the Google account that made it. Google asks for no app review.

**The redirect address** (one for all Google services):

```
http://localhost:8000/api/v1/integrations/oauth/89a8000a68d759c68bfaeab5056d6734/callback
```

With another `integrations.public_base_url`, replace `http://localhost:8000` by it. Google accepts `https://<a public name>` and
`http://localhost:<port>`, but no other IP address.

**Several Google accounts.** In the Google Cloud console:

1. Enable `gmailmcp.googleapis.com`, `calendarmcp.googleapis.com`, `drivemcp.googleapis.com`, `gmail.googleapis.com`,
   `calendar-json.googleapis.com` and `drive.googleapis.com`. For YouTube also `youtube.googleapis.com`.
2. Google Auth Platform: set up **Branding**; under **Audience** choose Internal, or External and add each account as a test user. While an
   External app is in "Testing", every sign-in ends after 7 days.
3. **Data Access**: add the scopes listed in `connectors/gmail.yaml`, `google_calendar.yaml`, `google_drive.yaml` and `youtube.yaml`.
4. **Clients**: create a **Web application** with the redirect address above and **Use this client for an AI-powered agent** ticked.

## 2. Tell PAI

`.env` (never `config.yaml`):

```
INTEGRATIONS__GOOGLE__CLIENT_ID=...
INTEGRATIONS__GOOGLE__CLIENT_SECRET=...
```

`config/config.yaml`:

```yaml
integrations:
  enabled: true
  public_base_url: http://localhost:8000
```

Restart the backend. If PAI runs on another machine, open a tunnel on the computer with the browser and keep it open while you
connect: `ssh -L 8000:localhost:8000 <server>`.

## 3. Connect

Settings, Integrations, **Connect** next to Google Calendar, Gmail and Google Drive. Google asks for each one separately.

## When it does not work

| You see | Cause |
|---|---|
| The Google services are missing | A key is missing in `.env`, or the backend was not restarted. The log says "is not offered" |
| Google: `redirect_uri_mismatch` | The address at Google is not exactly the one above |
| Google: access blocked, or the app is not verified | You signed in with an account that is not the owner's (quick way) or not a test user |
| PAI asks to connect again every week | The app is in "Testing" |

## What PAI can do there

Read calendars, mail and files. After asking you: add an event to your own main calendar, write a mail **draft**, add a file to your My Drive.
After asking you **every time**: send, answer or forward a mail, move a mail or file to the trash, share a file with one person, invite people
to an event, change, answer or delete an event. Google may ask a second question of its own for these; PAI shows it to you and never answers it itself.
It cannot make a file public, delete anything for good, or change the text of a file.

Connected before this was added? Connect Gmail and Google Drive again: they need more permissions now (step 3 above for the manual way).

**YouTube:** search (25 times a day for each user; YouTube allows 100 for the whole server), look at videos, your playlists and subscriptions.
After asking you: make a private playlist, add a video to one. It cannot upload, comment, delete or say what is spoken in a video.
