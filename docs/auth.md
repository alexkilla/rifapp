# Authentication

Rifapp signs people in through **Keycloak** (OpenID Connect). Keycloak is the shared login for the
platform: Rifapp is one client (`rifapp-web`) in the `rifapp` realm, and other apps can be added as
more clients in the same realm, so one sign-in works across all of them.

| Login method | Status | How |
|---|---|---|
| Google | **On** (default) | Keycloak identity provider `google`; users are sent straight to Google |
| Phone number + one-time code | Built, **off** | Custom Keycloak authenticator in `keycloak/phone-otp-authenticator` |

## How a WhatsApp link logs someone in

1. Someone taps `https://<app>/r/<raffle>` in a WhatsApp chat. The raffle page is public, and its
   Open Graph tags give the chat a link preview.
2. They tap **Comprar boleta** → `/r/<raffle>/buy`. Not signed in, so the app redirects to
   `/login?next=/r/<raffle>/buy`, saves `next` in its session cookie and starts the OIDC
   authorization-code flow (with PKCE) against Keycloak.
3. Keycloak's browser flow (`phone browser` in the realm file) runs, in order:
   - **Cookie**: already signed in to Keycloak (any platform app) → done, no screen at all.
   - **Identity provider redirector** → straight to Google's account picker.
   - **Phone number OTP** (disabled by default).
4. Google → Keycloak → `/auth/callback` on the app, which stores the user and redirects to `next`.
   `next` must be a local path, so the login can't be abused as an open redirect.

Sessions last 14 days idle / 30 days max (Keycloak) and 30 days (app cookie), so people who come
back from WhatsApp usually don't see a login at all.

### In-app browsers

Google refuses sign-in inside embedded web views (`disallowed_useragent`). WhatsApp on Android
opens links in a Chrome Custom Tab, which Google allows. Test on iPhone too: if WhatsApp opens the
link inside its own viewer there, Google may refuse, and the user has to open the link in Safari.
That case is the main reason to keep phone login available.

## Run it locally

```bash
cp .env.example .env          # add your Google client ID and secret (below)
docker compose up --build
```

- App: http://localhost:8000
- Keycloak admin console: http://localhost:8080 (admin / admin)

### Google OAuth client

In Google Cloud console → APIs & Services → Credentials → **Create OAuth client ID** →
*Web application*, add this **Authorized redirect URI**:

```
http://localhost:8080/realms/rifapp/broker/google/endpoint
```

In production use your Keycloak's public URL instead of `http://localhost:8080`. Put the client ID
and secret in `.env` as `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`.

## Turning phone login on

Phone login asks for a number, sends a 6-digit code, and signs the user in. A new number gets a new
account (username = the number in E.164, attribute `phone_number`, token claims `phone_number` and
`phone_number_verified`). Codes expire after 5 minutes, 5 wrong codes force a new code, and resends
have a 30-second cooldown. All of this is configurable on the authenticator's config in the admin
console. Pages are in English and Spanish.

To turn it on, set these before the realm is first imported (or change them in the admin console under
Authentication → `phone browser`):

```
PHONE_LOGIN=ALTERNATIVE          # show the phone login page
GOOGLE_AUTO_REDIRECT=DISABLED    # don't jump straight to Google; the page shows "Continue with Google"
PHONE_OTP_DEFAULT_COUNTRY_CODE=  # optional, e.g. 57, so people can type numbers without +
```

**No SMS or WhatsApp provider is connected yet.** The only sender is `PHONE_OTP_SENDER=log`, which
writes codes to the Keycloak log (`docker compose logs -f keycloak | grep phone-otp`). It is for
development only. To send real codes, implement `OtpSender` (e.g. Twilio, or Meta's WhatsApp Cloud
API with an authentication template) and register it in `OtpSenders`.

## Realm import and changes

`keycloak/realm/rifapp-realm.json` is imported when Keycloak starts with an empty database. Values
like `${GOOGLE_CLIENT_ID}` come from the Keycloak container's environment. Existing realms are not
overwritten, so after the first start make changes in the admin console (or reset the
`keycloak-db` volume in development).

## Adding another app to the platform

Create a new OpenID Connect client in the `rifapp` realm (Clients → Create client) with its own
redirect URIs, and point the app at `https://<keycloak>/realms/rifapp`. Users signed in to one app
are signed in to the others.

## Production checklist

- Run Keycloak with `start` (not `start-dev`), HTTPS, and a real `KC_HOSTNAME`.
- Change `RIFAPP_CLIENT_SECRET` / `OIDC_CLIENT_SECRET`, `SESSION_SECRET` and the admin password.
- Set `RIFAPP_URL` / `APP_URL` to the public app URL (the client's redirect and logout URLs are built from it).
- Add the production redirect URI to the Google OAuth client.
- If phone login is turned on: a real `OtpSender`, never `log`.

## Login stats

The site admin page (`/admin`, for `ADMIN_EMAILS`) counts signups and logins from the app's own
database, so that history is kept for good. Failed logins only exist in Keycloak's event log, which
the realm keeps for 7 days. To show them too, give the app a client that may read events. Each
visit to `/admin` copies the last 7 days of counts into the app's database, so the history stays
complete as long as someone opens `/admin` at least once a week.

1. Keycloak admin console → realm **rifapp** → Clients → **Create client**: client ID `rifapp-stats`,
   *Client authentication* on, only *Service accounts roles* ticked.
2. That client → **Service accounts roles** → Assign role → filter by clients → `realm-management`
   → **view-events**.
3. **Credentials** tab → copy the secret. Put `KEYCLOAK_STATS_CLIENT_ID=rifapp-stats` and
   `KEYCLOAK_STATS_CLIENT_SECRET=<secret>` in `.env` and restart `web`.
