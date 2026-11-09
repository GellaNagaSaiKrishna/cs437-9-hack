# Cabshare inside InsIIT

[InsIIT](https://github.com/Metis-IITGandhinagar/insiit-ui-react-native) is the
IITGN campus app (Expo / React Native, with a Rust backend,
[insiit-backend-rust](https://github.com/Metis-IITGandhinagar/insiit-backend-rust)).
It already has a **Cabshare** tile that opens a "Coming soon" screen. This folder
replaces that screen with a working one backed by this service.

The InsIIT Rust backend does not change. The app talks to this service directly,
just as `index.html` does.

## How sign-in works

```
InsIIT app                                   this service (app/server.py)
──────────                                   ────────────────────────────
Google Sign-In (hostedDomain iitgn.ac.in)
GoogleSignin.signInSilently() → Google ID token
POST /signin {token}  ──────────────────────▶ Google tokeninfo: iss, aud ∈ our client IDs,
                                              email_verified, hd = iitgn.ac.in   (SPEC T1)
                      ◀────────────────────── {session, email, name, score}
GET/POST /requests…  Authorization: Bearer <session>
authService.logout → POST /signout ─────────▶ session ends                       (SPEC T15)
```

- The token is the **Google** ID token, not InsIIT's Firebase ID token. Firebase
  tokens carry no `hd` claim, so they can't tell an IITGN Workspace account from a
  personal Google account with an IITGN address (issue #14). This service refuses
  them.
- The token's `aud` is InsIIT's Google *web* client ID (`EXPO_PUBLIC_GOOGLE_WEB_CLIENT_ID`).
  This service accepts it only when that ID is listed in `INSIIT_GOOGLE_CLIENT_ID`.
- Guests (InsIIT's anonymous sign-in) see "Cabshare needs your IITGN Google account".
- The service keeps sessions in memory. After a redeploy the app gets a 401, signs
  in again silently and retries.

## Setup

1. **This service:** set `INSIIT_GOOGLE_CLIENT_ID` on the Azure web app
   `cabsharing` (Configuration → Application settings) to InsIIT's
   `EXPO_PUBLIC_GOOGLE_WEB_CLIENT_ID`. Separate several values with commas, for
   example a dev and a release Firebase project. Nothing else changes, and the web
   page keeps its own `GOOGLE_CLIENT_ID`.
2. **InsIIT app:** from a clone of `insiit-ui-react-native`:

   ```bash
   git apply path/to/cs437-9-hack/integrations/insiit/insiit-ui.patch
   ```

   Then set `EXPO_PUBLIC_CABSHARE_API_URL` in `.env` (for example
   `https://cabsharing.azurewebsites.net`) and restart with `npx expo start --clear`.

The patch was made against InsIIT `main` at `ef3d183` and type-checks with the
project's own `tsc --noEmit`. It:

| File | Change |
| --- | --- |
| `src/features/cabshare/services/cabshareService.ts` | **new**: API client, Google-token → session exchange, retry on 401 |
| `src/features/cabshare/screens/CabshareScreen.tsx` | replaces the "Coming soon" placeholder |
| `src/core/auth/authService.ts` | `logout` also calls `cabshareService.signOut()` |
| `src/core/config/checkEnv.ts`, `.env.example` | new required `EXPO_PUBLIC_CABSHARE_API_URL` |
| `src/features/home/screens/CabshareScreen.tsx` | deleted: an older, unreferenced mock-up |

The two new or replaced source files are also in `src/` here, so they can be
read on GitHub without opening the patch.

## What the screen does

Each part follows a SPEC statement:

- **Post a trip:** leaving campus or coming back, a destination from `/places`,
  one or more departure times (T2), and suitcases and handbags (T3).
- **Your trips:** only your own (T4). States are *Looking for a group*, *In a
  group* and *Cancelled*.
- **Accept this group** once grouped. Co-riders' names and masked contact handles
  appear only when everyone has accepted and departure is 15 minutes away (T9, T10).
- **Cancel:** free while waiting or more than 2 hours out. Within 2 hours it warns
  that credibility drops by 10 (T11). Hidden within 15 minutes of departure.
- No fare, price or "split the fare" text anywhere (T13). The old placeholder
  promised to "split the fare", and that text is gone.
