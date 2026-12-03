# apps/mobile

The pod_tok phone app: React Native 0.88 (TypeScript, New Architecture), bare CLI project.
Native CarPlay (Swift) and Android Auto (Kotlin) modules will live in `ios/` and `android/`.

## Layout

| Path | What |
| --- | --- |
| `App.tsx` | Providers (safe area, auth, navigation) |
| `src/config.ts` | API base URL (dev: `localhost:8000` on iOS simulator, `10.0.2.2:8000` on Android emulator) |
| `src/api/` | axios client (adds the JWT, signs out on 401) and typed API calls |
| `src/auth/` | `AuthProvider` / `useAuth`; token and last-known user persisted in AsyncStorage |
| `src/navigation/` | Auth stack → onboarding stack → main tabs (Feed, Library, Settings) |
| `src/screens/` | Screens by area (`auth`, `onboarding`, `main`) |
| `src/theme.ts`, `src/components/ui.tsx` | Dark high-contrast theme, 56 pt minimum touch targets, shared UI |
| `__tests__/`, `test-utils/` | Jest + Testing Library; `fakeApi` replaces only the HTTP transport |

## Develop

```bash
npm install
npm run check        # typecheck + lint + tests (what CI runs)
npm start            # Metro bundler
```

Run the API on the host first (`make api` in the repo root).

### iOS (needs Xcode + CocoaPods)

```bash
bundle install                    # once
cd ios && bundle exec pod install && cd ..
npm run ios
```

### Android (needs Android Studio / SDK, JDK 17)

```bash
npm run android
```

On a physical device, set `DEV_API_URL_OVERRIDE` in `src/config.ts` to your machine's LAN
address.

## Identifiers

- iOS bundle ID and Android application ID: `com.podtok.app`. These are placeholders until
  the app is registered. Apple sign-in needs the real bundle ID in the API's
  `APPLE_CLIENT_IDS`.
- Background audio: iOS has `UIBackgroundModes: audio`. On Android, react-native-track-player
  brings in its media-playback foreground service and permissions.
