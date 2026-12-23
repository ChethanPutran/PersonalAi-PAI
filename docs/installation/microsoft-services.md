# Outlook, OneDrive and Teams

Microsoft lets no app sign users in that it does not know, so whoever runs PAI registers it at Microsoft once. Until the two keys
are in `.env`, these services are not shown under Integrations.

## 1. Register PAI at Microsoft

Open <https://entra.microsoft.com>, **App registrations**, **New registration**. The app has to live in a directory: if your account has none,
Microsoft says so and offers to create one (a free Azure account is enough).

1. Name: such as `PAI`.
2. Supported accounts: **any organizational directory and personal Microsoft accounts**. Only this choice allows both kinds.
3. Redirect URI: platform **Web**, with the first address below. After registering, add the second under **Authentication**.
4. Copy the **Application (client) ID** from the overview.
5. **Certificates & secrets**, **New client secret**. Copy its **Value** (not the Secret ID) at once; it is shown only now. The secret has an end
   date: make a new one before that day, or nobody can use these services in PAI any more.

**The redirect addresses**, exactly as written:

```
http://localhost:8000/api/v1/integrations/oauth/f5fd3c2bf05e6c50a8b1c0091eeddecd/callback
http://localhost:8000/api/v1/integrations/oauth/82e08308d0d8089cd16cbc66ac888c85/callback
```

The first is for personal accounts, the second for work and school accounts. With another `integrations.public_base_url`, replace
`http://localhost:8000` by it. Microsoft accepts plain `http` only for `localhost`.

You do not have to add API permissions: PAI asks for them when somebody connects.

## 2. Tell PAI

`.env` (never `config.yaml`):

```
INTEGRATIONS__MICROSOFT__CLIENT_ID=...
INTEGRATIONS__MICROSOFT__CLIENT_SECRET=...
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

Settings, Integrations. Each service is connected on its own:

| Account | Services |
|---|---|
| Personal (outlook.com, hotmail, live) | **Outlook**, **OneDrive** |
| Work or school | **Outlook (work)**, **OneDrive (work)**, **Teams** |

You can connect both kinds; in chat, say which one you mean. Microsoft does not open Teams to apps for personal accounts.

## When it does not work

| You see | Cause |
|---|---|
| The services are missing | A key is missing in `.env`, or the backend was not restarted. The log says "is not offered" |
| Microsoft: the redirect URI does not match | One of the two addresses is missing at Microsoft, or was added for another platform than Web |
| Microsoft: approval required | The organisation decides which apps its people may use. Its administrator has to allow PAI; PAI cannot get around that |
| Microsoft: this account does not exist here | A work account at a service for personal ones, or the other way round |
| Everybody has to connect again and it still fails | The client secret has ended. Make a new one and put it in `.env` |

## What PAI can do there

| Service | Without asking | After asking you | Asks every time | Cannot |
|---|---|---|---|---|
| Outlook | Find and read mail and events | Write a draft, add an event for you alone | Send, answer or forward a mail, move one to Deleted Items, invite people, change, answer or delete an event | Delete a mail for good, read inside attachments, make an event that repeats, change the guests of an event |
| OneDrive | Find files, read Word, Excel, PDF and text files | Add a text file (txt, md, csv, json) | Share a file with one person, move one to the recycle bin | Change or replace a file, make Word or Excel files, see files others shared with you, make a link for everybody |
| Teams | Read your chats, list your teams and channels | | Write into a chat or a channel | Read what is written in a channel, start a chat with somebody new |
