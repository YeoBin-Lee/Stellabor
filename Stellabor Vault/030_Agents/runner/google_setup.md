---
type: guide
tags: [Stellabor, schedule, Google, setup]
---
# Connecting Google Calendar and Gmail (once, about 10 minutes)

This is optional. It lets the Schedule tab show your calendar and inbox list, and send events you enter in Stellabor to Google Calendar. If you already linked Google on claude.ai, you can use **Sync now** in the Schedule tab instead and skip this guide.

## What Stellabor can access
| Permission | Scope | Used for |
|---|---|---|
| `calendar.events` | read events, and write events you create in Stellabor | Schedule tab, "Also add to Google Calendar" |
| `calendar.calendarlist.readonly` | read the list and colors of calendars | colors |
| `gmail.metadata` | **sender, subject, date and labels only**; the body cannot be read | inbox list |

Stellabor does not send mail, delete Google events or create invitations (`sendUpdates=none`). The token and cache stay on this PC and are not in git.

## 1. Create a Google Cloud project
1. Open https://console.cloud.google.com/ with your Google account.
2. Create a **new project**, for example `Stellabor`.
3. In **APIs & Services → Library**, enable **Google Calendar API** and **Gmail API**.

## 2. OAuth consent screen
1. Open **APIs & Services → OAuth consent screen** (or "Google Auth Platform").
2. Choose user type **External**, app name `Stellabor`, and enter your own email.
3. Add your own Google account under **Test users**. Left in testing, only you can use it. Google may ask for consent again every 7 days.

## 3. OAuth client (desktop app)
1. **APIs & Services → Credentials → Create credentials → OAuth client ID**.
2. Application type **Desktop app**, then create it.
3. Download its **JSON** file.
4. Rename it to **`.google_client.json`** and put it in `(your Stellabor vault)\030_Agents\runner\`.
   This file is a secret: do not send it to anyone.

## 4. Connect in Stellabor
1. Open the dashboard → **Schedule** → **Google connection**.
2. Choose your account on the consent screen. If you see "Google hasn't verified this app", choose **Advanced → Go to Stellabor**, check the permissions and continue.
3. When you see "Stellabor is connected to Google", close the window. It then syncs every 10 minutes.

## Disconnecting
- On this PC: **Disconnect on this PC** in the Schedule tab (removes the token and cache).
- At Google: https://myaccount.google.com/permissions → Stellabor → remove access.
