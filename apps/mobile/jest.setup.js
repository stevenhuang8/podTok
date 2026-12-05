/* global jest */
jest.mock('@react-native-async-storage/async-storage', () =>
  require('@react-native-async-storage/async-storage/jest'),
);
jest.mock(
  'react-native-safe-area-context',
  () => require('react-native-safe-area-context/jest/mock').default,
);
// Native module; tests set pick()'s result with jest.mocked(pick).
jest.mock('@react-native-documents/picker', () => ({
  pick: jest.fn(),
  types: { allFiles: '*/*' },
  errorCodes: { OPERATION_CANCELED: 'OPERATION_CANCELED' },
  isErrorWithCode: e => typeof e === 'object' && e !== null && 'code' in e,
}));
// Use React Native's FormData (file parts as {uri, name, type}), not Node's. RN doesn't
// export it from the package root, so this deep import is the only way to get it.
// eslint-disable-next-line @react-native/no-deep-imports
global.FormData = require('react-native/Libraries/Network/FormData').default;
// Native audio and file system. Component tests inject a fake player; these mocks only
// keep imports of the real engine and cache loadable.
jest.mock('react-native-track-player', () => ({
  __esModule: true,
  default: {
    setupPlayer: jest.fn(async () => undefined),
    updateOptions: jest.fn(async () => undefined),
    registerPlaybackService: jest.fn(),
    addEventListener: jest.fn(() => ({ remove: jest.fn() })),
    load: jest.fn(async () => undefined),
    play: jest.fn(async () => undefined),
    pause: jest.fn(async () => undefined),
    reset: jest.fn(async () => undefined),
    seekTo: jest.fn(async () => undefined),
    getProgress: jest.fn(async () => ({ position: 0, duration: 0, buffered: 0 })),
  },
  Capability: {},
  Event: {},
  AppKilledPlaybackBehavior: {},
}));
jest.mock('@dr.pogodin/react-native-fs', () => ({
  CachesDirectoryPath: '/caches',
  downloadFile: jest.fn(),
  exists: jest.fn(async () => false),
  mkdir: jest.fn(async () => undefined),
  moveFile: jest.fn(),
  readDir: jest.fn(async () => []),
  unlink: jest.fn(),
}));
